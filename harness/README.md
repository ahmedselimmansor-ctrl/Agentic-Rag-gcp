# Evaluation harness

A RAG pipeline degrades quietly. Change the chunk size, swap an embedding model,
adjust a fusion weight, and nothing throws — retrieval just gets worse, and you
find out from users. This harness exists so that regression shows up as a red
build instead.

```bash
make harness                                   # gate against thresholds + baseline
python -m harness.runner                       # thresholds only
python -m harness.runner --update-baseline     # accept current scores as the new bar
python -m harness.runner --live http://localhost:8000 --token "$JWT"
```

Exit codes: `0` pass, `1` a gate failed, `2` could not run.

## It evaluates the real pipeline

The previous version scored a four-row fixture dictionary with a keyword matcher
that shared no code with the application. It reported `recall@3 = 1.0` whatever
the product did — a green build that guaranteed nothing.

This version imports the application's own modules:

| Stage     | Production                       | Harness                         |
| --------- | -------------------------------- | ------------------------------- |
| chunking  | `app.services.chunking`          | **same code**                   |
| embedding | DashScope, or offline fallback   | `offline_embed` (deterministic) |
| dense     | pgvector `<=>` over an HNSW index | exact NumPy cosine              |
| keyword   | Postgres `ts_rank_cd` + GIN      | BM25                            |
| fusion    | `app.services.hybrid.rrf_fuse`   | **same code**                   |
| rerank    | `qwen3-rerank`, or lexical       | `rerank` lexical fallback       |

Only the two Postgres operators are substituted, and each is replaced by an
*exact* equivalent. HNSW approximates exact cosine, so offline recall is an
upper bound on production recall: if a change breaks retrieval here, it is
broken in production too.

Everything is deterministic and offline. No API keys, no database, no network.

## What it measures

Retrieval and generation are scored and gated **separately**. A chunking change
can lift answer quality while quietly destroying recall; one blended number
hides exactly that.

**Retrieval** — did we find the right evidence?
`recall@k`, `precision@k`, `MRR`, `nDCG@k`, `hit_rate`, `context_precision`,
`context_recall`.

**Generation** — did we use it honestly?
`faithfulness` (are the answer's claims grounded in the retrieved context?),
`answer_relevance` (F1 against the reference), `refusal_correctness`.

`refusal_correctness` is the one worth staring at. It scores whether the system
declines *exactly* the questions it should. Answering an unanswerable question
is the most damaging RAG failure mode, and it is invisible to recall and
precision because there is nothing to recall.

> These are deterministic lexical proxies. An LLM-as-judge pass is strictly
> better for faithfulness, but it cannot run offline, costs money per commit and
> is non-deterministic — a bad fit for a CI gate. Use these to catch
> regressions; use human review on a release candidate.

## The dataset

`datasets/corpus.jsonl` — ten documents of real prose, chunked by the production
chunker at eval time.

`datasets/rag_eval.jsonl` — eighteen labelled questions in four categories,
because scoring only easy questions produces a falsely reassuring number:

| Category       | n  | What it catches                                        |
| -------------- | -- | ------------------------------------------------------ |
| `direct`       | 10 | Ordinary single-document lookups                        |
| `multi-hop`    | 3  | Answers spanning two documents                          |
| `adversarial`  | 3  | Keyword fragments, symbols (`<=>`), rambling phrasing    |
| `unanswerable` | 2  | Not in the corpus — the system must refuse              |

Gold labels are document ids, so the metrics survive a chunking change. Adding
a question means one line in the JSONL, and `test_harness.py` enforces that
every gold id resolves to a real document.

## Gates

```python
RETRIEVAL_GATES  = {"recall@5": 0.80, "mrr": 0.70, "ndcg@5": 0.70, "hit_rate": 0.85}
GENERATION_GATES = {"faithfulness": 0.60, "refusal_correctness": 0.90}
REGRESSION_TOLERANCE = 0.03
```

Two independent checks:

1. **Absolute floors.** Set from measured behaviour, not aspiration — a gate
   nobody can pass gets disabled, and a gate that never fires is decoration.
2. **Regression against `baselines/offline.json`.** Any metric more than 0.03
   below the recorded baseline fails. Latency and row counts are excluded:
   latency is machine-dependent and gating on it makes CI flaky.

When a change genuinely improves things, re-record:

```bash
make baseline && git add harness/baselines/offline.json
```

Review that diff like any other. It is the record of what quality you agreed to.

## Live mode

`--live` scores a running deployment through `/api/search`, which exercises real
pgvector, the real HNSW index, the real GIN full-text index and the configured
embedding and rerank models.

```bash
JWT=$(curl -sX POST localhost:8000/api/auth/login \
  -H 'content-type: application/json' \
  -d '{"email":"you@example.com","password":"..."}' | jq -r .access_token)

python -m harness.runner --live http://localhost:8000 --token "$JWT"
```

Gold labels are matched on filename, so upload each corpus document named after
its `doc_id` (`pgvector-cosine.md`, `hnsw-index.md`, …) first.

Expect live scores to sit at or below the offline run: HNSW is approximate, and
the gap between the two is a direct read on what `hnsw.ef_search` is costing you
in recall.
