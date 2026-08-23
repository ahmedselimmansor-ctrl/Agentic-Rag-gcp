"""RAG evaluation runner.

    python -m harness.runner                          # offline, gates on thresholds
    python -m harness.runner --compare-baseline       # also gates on regression
    python -m harness.runner --update-baseline        # record current as the new baseline
    python -m harness.runner --live http://localhost:8000 --token <jwt>

Exit codes: 0 pass, 1 gate failure, 2 could not run.

Retrieval and generation are gated **independently**. A change to chunking can
lift answer quality while quietly destroying recall, and a single blended score
hides exactly that.
"""

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from harness.metrics import (
    answer_relevance,
    context_precision,
    context_recall,
    faithfulness,
    hit_rate,
    mrr,
    ndcg_at_k,
    precision_at_k,
    recall_at_k,
    refusal_correctness,
    summarize,
)
from harness.pipeline import build_index, retrieve

ROOT = Path(__file__).resolve().parent
CORPUS = ROOT / "datasets" / "corpus.jsonl"
DATASET = ROOT / "datasets" / "rag_eval.jsonl"
TRACES = ROOT / "traces"
BASELINE = ROOT / "baselines" / "offline.json"

# Mean rerank score below which retrieval counts as "nothing relevant".
# Mirrors settings.retrieval_grade_threshold in the application.
GRADE_THRESHOLD = 0.15

# Absolute floors. Set from a measured baseline, not aspiration: a gate nobody
# can pass gets disabled, and a gate that never fires is decoration.
RETRIEVAL_GATES = {
    "recall@5": 0.80,
    "mrr": 0.70,
    "ndcg@5": 0.70,
    "hit_rate": 0.85,
}
GENERATION_GATES = {
    "faithfulness": 0.60,
    "refusal_correctness": 0.90,
}
# A metric may drop by at most this much versus the stored baseline.
REGRESSION_TOLERANCE = 0.03


def load_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def score_row(
    row: dict,
    retrieved_ids: list[str],
    contexts: list[str],
    answer: str,
    latency_ms: float,
    k: int,
    refused: bool | None = None,
) -> dict:
    relevant = set(row.get("relevant_doc_ids") or [])
    expected = row.get("expected") or ""
    unanswerable = bool(row.get("unanswerable"))

    record = {
        "id": row["id"],
        "category": row.get("category", "direct"),
        "query": row["query"],
        "unanswerable": unanswerable,
        "latency_ms": round(latency_ms, 3),
        "retrieved": retrieved_ids[:k],
        "refusal_correctness": refusal_correctness(answer, unanswerable, refused),
    }

    # Retrieval metrics are undefined without gold labels; scoring an
    # unanswerable question as recall 0.0 would drag the mean down for
    # behaviour that is actually correct.
    if relevant:
        record.update(
            {
                f"recall@{k}": recall_at_k(relevant, retrieved_ids, k),
                f"precision@{k}": precision_at_k(relevant, retrieved_ids, k),
                "mrr": mrr(relevant, retrieved_ids),
                f"ndcg@{k}": ndcg_at_k(relevant, retrieved_ids, k),
                "hit_rate": hit_rate(relevant, retrieved_ids),
            }
        )
    if expected:
        record.update(
            {
                "context_precision": context_precision(expected, contexts),
                "context_recall": context_recall(expected, contexts),
                "faithfulness": faithfulness(answer, contexts),
                "answer_relevance": answer_relevance(answer, expected),
            }
        )
    return record


REFUSAL_TEXT = "There is no supporting context for this question."


def synthesize_answer(contexts: list[str]) -> tuple[str, bool]:
    """Stand-in for generation so retrieval can be graded without a model.

    Returns (answer, refused). A grounded model given no usable context should
    decline, so that is what the stand-in does.
    """
    if not contexts:
        return REFUSAL_TEXT, True
    return " ".join(contexts[:2]), False


def run_offline(k: int, top_n: int) -> list[dict]:
    corpus = load_jsonl(CORPUS)
    dataset = load_jsonl(DATASET)
    if not corpus or not dataset:
        return []

    index = build_index(corpus)
    print(f"indexed {len(index)} chunks from {len(corpus)} documents", file=sys.stderr)

    report = []
    for row in dataset:
        result = retrieve(index, row["query"], top_k=20, top_n=top_n)
        # Mirror the application's CRAG grader: an all-weak result set counts as
        # "nothing relevant found", which is what should trigger a refusal.
        best = max((p.get("rerank_score", 0.0) for p in result.passages), default=0.0)
        usable = result.contexts if best >= GRADE_THRESHOLD else []
        answer, refused = synthesize_answer(usable)
        report.append(
            score_row(row, result.doc_ids, usable, answer, result.latency_ms, k, refused=refused)
        )
    return report


def _post(url: str, payload: dict, token: str, timeout: int = 60) -> dict:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode(), headers=headers, method="POST"
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode())


def run_live(base: str, token: str, k: int, top_n: int) -> list[dict]:
    """Score a running deployment through /api/search.

    Gold labels are matched by filename, so upload the corpus with each
    document's `doc_id` as the filename before running this.
    """
    dataset = load_jsonl(DATASET)
    url = f"{base.rstrip('/')}/api/search"
    report = []

    for row in dataset:
        started = time.perf_counter()
        try:
            data = _post(url, {"query": row["query"], "top_k": top_n}, token)
            passages = data.get("passages") or []
            contexts = [p.get("content", "") for p in passages]
            retrieved_ids = []
            for passage in passages:
                stem = Path(passage.get("filename") or "").stem
                if stem and stem not in retrieved_ids:
                    retrieved_ids.append(stem)
            answer, _ = synthesize_answer(contexts)
            # Live answers are real generated text, so refusal is inferred from
            # the wording rather than known up front.
            record = score_row(
                row, retrieved_ids, contexts, answer, (time.perf_counter() - started) * 1000, k
            )
            record["live_passages"] = len(passages)
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            record = {
                "id": row["id"],
                "query": row["query"],
                "error": str(exc)[:300],
                "latency_ms": int((time.perf_counter() - started) * 1000),
            }
        report.append(record)
    return report


def check_gates(summary: dict, gates: dict, label: str) -> list[str]:
    failures = []
    for metric, floor in gates.items():
        if metric not in summary:
            continue
        value = summary[metric]
        if value < floor:
            failures.append(f"{label} {metric} {value:.3f} < floor {floor:.3f}")
    return failures


def check_regression(summary: dict, baseline: dict, tolerance: float) -> list[str]:
    failures = []
    for metric, previous in baseline.items():
        if not isinstance(previous, (int, float)) or metric not in summary:
            continue
        if metric in {"n", "scored", "errors"} or metric.startswith("latency"):
            continue
        current = summary[metric]
        if current < previous - tolerance:
            failures.append(
                f"regression: {metric} {current:.3f} vs baseline {previous:.3f} "
                f"(tolerance {tolerance:.3f})"
            )
    return failures


def print_report(report: list[dict], summary: dict) -> None:
    by_category: dict[str, list[dict]] = {}
    for row in report:
        by_category.setdefault(row.get("category", "direct"), []).append(row)

    print("\n── per-question ──")
    for row in report:
        if row.get("error"):
            print(f"  {row['id']:5} ERROR  {row['error']}")
            continue
        metrics = " ".join(
            f"{key.split('@')[0]}={row[key]:.2f}"
            for key in ("recall@5", "mrr", "faithfulness", "refusal_correctness")
            if key in row
        )
        flag = " " if _row_ok(row) else "!"
        print(f" {flag}{row['id']:5} {row.get('category', ''):12} {metrics}  {row['query'][:52]}")

    print("\n── by category ──")
    for category, rows in sorted(by_category.items()):
        category_summary = summarize(rows, 5)
        parts = [
            f"{key}={category_summary[key]:.3f}"
            for key in ("recall@5", "faithfulness", "refusal_correctness")
            if key in category_summary
        ]
        print(f"  {category:12} n={len(rows):2}  " + " ".join(parts))

    print("\n── summary ──")
    for key, value in summary.items():
        print(f"  {key:22} {value}")


def _row_ok(row: dict) -> bool:
    if "recall@5" in row and row["recall@5"] < 0.5:
        return False
    return row.get("refusal_correctness", 1.0) >= 1.0


def main() -> int:
    parser = argparse.ArgumentParser(description="Luna RAG evaluation harness")
    parser.add_argument("--live", default="", help="API base URL, e.g. http://localhost:8000")
    parser.add_argument("--token", default="", help="bearer token for --live")
    parser.add_argument("--k", type=int, default=5, help="cutoff for @k metrics")
    parser.add_argument("--top-n", type=int, default=6, help="passages kept after rerank")
    parser.add_argument("--compare-baseline", action="store_true", help="fail on regression")
    parser.add_argument("--update-baseline", action="store_true", help="store this run as baseline")
    parser.add_argument("--no-gates", action="store_true", help="report only, never fail")
    parser.add_argument("--json", action="store_true", help="emit only the JSON summary")
    args = parser.parse_args()

    report = (
        run_live(args.live, args.token, args.k, args.top_n)
        if args.live
        else run_offline(args.k, args.top_n)
    )
    if not report:
        print("no eval rows — is harness/datasets populated?", file=sys.stderr)
        return 2

    summary = summarize(report, args.k)

    TRACES.mkdir(parents=True, exist_ok=True)
    (TRACES / "last_eval.json").write_text(
        json.dumps({"summary": summary, "rows": report}, indent=2), encoding="utf-8"
    )

    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print_report(report, summary)

    if args.update_baseline:
        BASELINE.parent.mkdir(parents=True, exist_ok=True)
        BASELINE.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        print(f"\nbaseline updated: {BASELINE}")
        return 0

    if args.no_gates:
        return 0

    failures = check_gates(summary, RETRIEVAL_GATES, "retrieval")
    failures += check_gates(summary, GENERATION_GATES, "generation")

    if args.compare_baseline:
        if BASELINE.exists():
            baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
            failures += check_regression(summary, baseline, REGRESSION_TOLERANCE)
        else:
            print(
                f"\nno baseline at {BASELINE}; run --update-baseline to create one",
                file=sys.stderr,
            )

    if summary.get("errors"):
        failures.append(f"{summary['errors']} question(s) errored")

    if failures:
        print("\nFAILED", file=sys.stderr)
        for failure in failures:
            print(f"  - {failure}", file=sys.stderr)
        return 1

    print("\nPASSED — all gates met")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
