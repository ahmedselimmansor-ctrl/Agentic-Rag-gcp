from harness.metrics import (
    answer_overlap,
    average,
    faithfulness_heuristic,
    hit_rate,
    mrr,
    ndcg_at_k,
    precision_at_k,
    recall_at_k,
    tokens,
)
from harness.retrieve import retrieve


def test_tokens_drop_stopwords():
    assert "the" not in tokens("What is the retrieval")
    assert "retrieval" in tokens("What is the retrieval")


def test_metrics_empty():
    assert recall_at_k(set(), ["a"], 3) == 0.0
    assert precision_at_k({"a"}, [], 3) == 0.0
    assert mrr(set(), ["a"]) == 0.0
    assert ndcg_at_k(set(), ["a"], 3) == 0.0
    assert hit_rate(set(), ["a"]) == 0.0
    assert faithfulness_heuristic("", ["x"]) == 0.0
    assert average([], "mrr") == 0.0


def test_offline_ranks_gold_first():
    got = retrieve("How does pgvector similarity search work?")
    assert got[0] == "pgvector-cosine"
    got = retrieve("What is retrieval augmented generation?")
    assert got[0] == "rag-overview"


def test_answer_overlap():
    assert answer_overlap("pgvector stores embeddings and ranks by cosine", "pgvector stores embeddings and ranks by cosine") == 1.0
