import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from harness.metrics import (
    answer_overlap,
    average,
    faithfulness_heuristic,
    hit_rate,
    mrr,
    ndcg_at_k,
    percentile,
    precision_at_k,
    recall_at_k,
)
from harness.retrieve import FIXTURES, match_gold, retrieve

ROOT = Path(__file__).resolve().parent
DATASET = ROOT / "datasets" / "rag_eval.jsonl"
TRACES = ROOT / "traces"


def load_dataset() -> list[dict]:
    if not DATASET.exists():
        return []
    return [json.loads(line) for line in DATASET.read_text().splitlines() if line.strip()]


def score_row(row: dict, retrieved: list[str], passages: list[str], answer: str, latency_ms: int, k: int) -> dict:
    relevant = set(row.get("relevant_ids") or [])
    expected = row.get("expected") or ""
    return {
        "id": row["id"],
        "query": row["query"],
        f"recall@{k}": recall_at_k(relevant, retrieved, k),
        f"precision@{k}": precision_at_k(relevant, retrieved, k),
        "mrr": mrr(relevant, retrieved),
        f"ndcg@{k}": ndcg_at_k(relevant, retrieved, k),
        "hit_rate": hit_rate(relevant, retrieved),
        "faithfulness": faithfulness_heuristic(answer, passages),
        "answer_overlap": answer_overlap(answer, expected),
        "latency_ms": latency_ms,
        "retrieved": retrieved[:k],
    }


def run_offline(k: int) -> list[dict]:
    report = []
    for row in load_dataset():
        t0 = time.perf_counter()
        retrieved = retrieve(row["query"])
        passages = [FIXTURES[i] for i in retrieved if i in FIXTURES]
        answer = passages[0] if passages else ""
        rec = score_row(row, retrieved, passages, answer, int((time.perf_counter() - t0) * 1000), k)
        report.append(rec)
        print(rec)
    return report


def _post(url: str, payload: dict, timeout: int = 60) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return json.loads(res.read().decode())


def run_live(base: str, k: int) -> list[dict]:
    report = []
    search_url = f"{base.rstrip('/')}/api/search"
    for row in load_dataset():
        t0 = time.perf_counter()
        try:
            data = _post(search_url, {"query": row["query"], "top_k": k})
            passages = [p.get("content", "") for p in data.get("passages", [])]
            retrieved = match_gold(passages, row.get("relevant_ids") or [])
            answer = passages[0] if passages else ""
            rec = score_row(row, retrieved, passages, answer, int((time.perf_counter() - t0) * 1000), k)
            rec["live_passages"] = len(passages)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            rec = {"id": row["id"], "query": row["query"], "error": str(exc), "latency_ms": int((time.perf_counter() - t0) * 1000)}
        report.append(rec)
        print(rec)
    return report


def summarize(report: list[dict], k: int) -> dict:
    if not report:
        return {"n": 0}
    lat = [r["latency_ms"] for r in report if isinstance(r.get("latency_ms"), (int, float))]
    keys = [f"recall@{k}", f"precision@{k}", "mrr", f"ndcg@{k}", "hit_rate", "faithfulness", "answer_overlap"]
    avg = {key: average(report, key) for key in keys if any(key in r for r in report)}
    avg["latency_p50"] = percentile(lat, 50)
    avg["latency_p95"] = percentile(lat, 95)
    avg["n"] = len(report)
    avg["errors"] = sum(1 for r in report if r.get("error"))
    return avg


def main() -> int:
    parser = argparse.ArgumentParser(description="Luna RAG eval harness")
    parser.add_argument("--live", default="", help="API base URL, e.g. http://localhost:8000")
    parser.add_argument("--k", type=int, default=3)
    parser.add_argument("--min-recall", type=float, default=0.5)
    args = parser.parse_args()
    TRACES.mkdir(exist_ok=True)
    report = run_live(args.live, args.k) if args.live else run_offline(args.k)
    summary = summarize(report, args.k)
    (TRACES / "last_eval.json").write_text(json.dumps({"summary": summary, "rows": report}, indent=2))
    print("summary", summary)
    recall = summary.get(f"recall@{args.k}", 0.0)
    if summary.get("n", 0) == 0:
        print("no eval rows", file=sys.stderr)
        return 2
    if recall < args.min_recall:
        print(f"recall@{args.k} {recall:.3f} < {args.min_recall}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
