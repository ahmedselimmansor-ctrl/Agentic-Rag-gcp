"""Tests for the evaluation harness itself.

A harness that silently scores nothing, or scores the wrong thing, is worse than
no harness: it turns a green build into a false assurance. These tests pin the
metric definitions and prove the gates actually fire.
"""

import pytest

from harness.metrics import (
    answer_relevance,
    context_precision,
    context_recall,
    faithfulness,
    hit_rate,
    mrr,
    ndcg_at_k,
    percentile,
    precision_at_k,
    recall_at_k,
    refusal_correctness,
    summarize,
    tokens,
)
from harness.pipeline import build_index, retrieve
from harness.runner import (
    CORPUS,
    DATASET,
    check_gates,
    check_regression,
    load_jsonl,
    run_offline,
)

CORPUS_ROWS = load_jsonl(CORPUS)
DATASET_ROWS = load_jsonl(DATASET)


# ── metric definitions ──────────────────────────────────────────────────────


def test_tokens_drop_stopwords_and_short_words():
    result = tokens("What is the retrieval pipeline")
    assert "the" not in result and "is" not in result
    assert "retrieval" in result and "pipeline" in result


def test_recall_and_precision():
    assert recall_at_k({"a", "b"}, ["a", "x", "y"], 3) == 0.5
    assert recall_at_k({"a"}, ["a"], 3) == 1.0
    assert precision_at_k({"a"}, ["a", "x"], 2) == 0.5


def test_mrr_rewards_earlier_hits():
    assert mrr({"a"}, ["a", "b"]) == 1.0
    assert mrr({"a"}, ["b", "a"]) == 0.5
    assert mrr({"a"}, ["b", "c"]) == 0.0


def test_ndcg_is_one_for_perfect_ordering():
    assert ndcg_at_k({"a", "b"}, ["a", "b", "c"], 3) == pytest.approx(1.0)
    assert ndcg_at_k({"a"}, ["b", "c", "a"], 3) < 1.0


def test_metrics_are_zero_without_gold_labels():
    assert recall_at_k(set(), ["a"], 3) == 0.0
    assert precision_at_k({"a"}, [], 3) == 0.0
    assert mrr(set(), ["a"]) == 0.0
    assert ndcg_at_k(set(), ["a"], 3) == 0.0
    assert hit_rate(set(), ["a"]) == 0.0


def test_faithfulness_detects_ungrounded_claims():
    contexts = ["pgvector stores embeddings and ranks by cosine distance"]
    assert faithfulness("pgvector ranks by cosine distance", contexts) == 1.0
    assert faithfulness("the revenue tripled in Malta last quarter", contexts) < 0.3
    assert faithfulness("", contexts) == 0.0


def test_context_precision_rewards_useful_passages_first():
    expected = "pgvector ranks neighbours by cosine distance"
    good_first = context_precision(expected, ["pgvector ranks neighbours by cosine distance", "unrelated"])
    good_last = context_precision(expected, ["unrelated", "pgvector ranks neighbours by cosine distance"])
    assert good_first > good_last


def test_context_recall_measures_coverage():
    assert context_recall("cosine distance", ["ranked by cosine distance"]) == 1.0
    assert context_recall("cosine distance", ["something else entirely"]) == 0.0


def test_answer_relevance_is_f1():
    assert answer_relevance("cosine distance ranking", "cosine distance ranking") == pytest.approx(1.0)
    assert answer_relevance("completely different words", "cosine distance ranking") == 0.0


def test_refusal_correctness_uses_explicit_signal():
    # Explicit `refused` wins over marker matching, because retrieved prose
    # legitimately contains phrases like "cannot tell when retrieval failed".
    assert refusal_correctness("cannot tell when retrieval failed", False, refused=False) == 1.0
    assert refusal_correctness("anything", True, refused=True) == 1.0
    assert refusal_correctness("anything", True, refused=False) == 0.0


def test_refusal_correctness_falls_back_to_markers():
    assert refusal_correctness("I cannot answer that from the context", True) == 1.0
    assert refusal_correctness("The answer is 42.", True) == 0.0


def test_percentile_uses_nearest_rank():
    assert percentile([], 50) == 0.0
    assert percentile([5.0], 95) == 5.0
    assert percentile([1.0, 2.0, 3.0, 4.0], 50) == 2.0


def test_summarize_excludes_errored_rows_from_means():
    rows = [{"mrr": 1.0, "latency_ms": 5}, {"error": "boom", "latency_ms": 9}]
    summary = summarize(rows, 5)
    assert summary["mrr"] == 1.0
    assert summary["n"] == 2 and summary["scored"] == 1 and summary["errors"] == 1


# ── datasets ────────────────────────────────────────────────────────────────


def test_datasets_exist():
    assert len(CORPUS_ROWS) >= 10
    assert len(DATASET_ROWS) >= 15


def test_dataset_covers_the_hard_categories():
    """Ordinary questions alone give a falsely reassuring score."""
    categories = {row.get("category") for row in DATASET_ROWS}
    assert {"direct", "multi-hop", "adversarial", "unanswerable"} <= categories


def test_gold_labels_reference_real_documents():
    doc_ids = {row["doc_id"] for row in CORPUS_ROWS}
    for row in DATASET_ROWS:
        for gold in row.get("relevant_doc_ids") or []:
            assert gold in doc_ids, f"{row['id']} references unknown document {gold}"


def test_question_ids_are_unique():
    ids = [row["id"] for row in DATASET_ROWS]
    assert len(ids) == len(set(ids))


def test_unanswerable_rows_have_no_gold_labels():
    for row in DATASET_ROWS:
        if row.get("unanswerable"):
            assert not row.get("relevant_doc_ids")


# ── pipeline ────────────────────────────────────────────────────────────────


def test_index_is_built_from_the_real_chunker():
    index = build_index(CORPUS_ROWS)
    assert len(index) >= len(CORPUS_ROWS)
    assert index.vectors is not None
    assert index.vectors.shape[0] == len(index)


def test_retrieval_finds_the_gold_document():
    index = build_index(CORPUS_ROWS)
    result = retrieve(index, "Which distance operators does pgvector support?")
    assert result.doc_ids[0] == "pgvector-cosine"


def test_retrieval_returns_nothing_useful_for_out_of_corpus_queries():
    index = build_index(CORPUS_ROWS)
    result = retrieve(index, "quarterly revenue of Acme Corporation in 2027")
    best = max((p.get("rerank_score", 0.0) for p in result.passages), default=0.0)
    # Must fall below the grading threshold so the agent refuses instead of
    # answering from irrelevant passages.
    assert best < 0.15


def test_empty_index_is_safe():
    assert retrieve(build_index([]), "anything").passages == []


# ── gates ───────────────────────────────────────────────────────────────────


def test_offline_run_meets_its_own_gates():
    from harness.runner import GENERATION_GATES, RETRIEVAL_GATES

    summary = summarize(run_offline(k=5, top_n=6), 5)
    failures = check_gates(summary, RETRIEVAL_GATES, "retrieval")
    failures += check_gates(summary, GENERATION_GATES, "generation")
    assert not failures, failures


def test_gates_fire_on_bad_numbers():
    failures = check_gates({"recall@5": 0.1}, {"recall@5": 0.8}, "retrieval")
    assert len(failures) == 1 and "recall@5" in failures[0]


def test_gates_ignore_absent_metrics():
    assert check_gates({}, {"recall@5": 0.8}, "retrieval") == []


def test_regression_check_catches_a_drop():
    failures = check_regression({"mrr": 0.5}, {"mrr": 0.9}, tolerance=0.03)
    assert len(failures) == 1 and "regression" in failures[0]


def test_regression_check_tolerates_noise():
    assert check_regression({"mrr": 0.89}, {"mrr": 0.90}, tolerance=0.03) == []


def test_regression_check_ignores_latency_and_counts():
    """Latency is machine-dependent; gating on it makes CI flaky."""
    assert check_regression(
        {"latency_p95": 900.0, "n": 4}, {"latency_p95": 10.0, "n": 18}, tolerance=0.03
    ) == []


def test_baseline_is_present_and_current():
    """A stale or missing baseline silently disables the regression gate."""
    from harness.runner import BASELINE

    import json

    assert BASELINE.exists(), "run: python -m harness.runner --update-baseline"
    stored = json.loads(BASELINE.read_text())
    assert stored["n"] == len(DATASET_ROWS), "baseline was recorded against a different dataset"
