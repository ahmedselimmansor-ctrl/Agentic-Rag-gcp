from harness.metrics import tokens

FIXTURES = {
    "rag-overview": "Retrieval-augmented generation retrieves relevant passages then conditions the LLM on that context.",
    "pgvector-cosine": "pgvector stores embeddings in PostgreSQL and ranks neighbors by cosine or L2 distance.",
    "rerank-qwen": "Rerank after dense retrieval: a cross-encoder reranker such as qwen3-rerank scores query-passage pairs more precisely than bi-encoders.",
    "memory-ltm": "Long-term memory stores durable user facts as embeddings; short-term memory is the recent chat window.",
}


def score_query(query: str, text: str) -> float:
    q = tokens(query)
    d = tokens(text)
    if not q or not d:
        return 0.0
    dset = set(d)
    return sum(1 for t in q if t in dset) / len(q)


def retrieve(query: str) -> list[str]:
    ranked = sorted(FIXTURES.items(), key=lambda kv: score_query(query, kv[1]), reverse=True)
    return [kid for kid, _ in ranked]


def match_gold(passages: list[str], relevant_ids: list[str]) -> list[str]:
    found = []
    blobs = [set(tokens(p)) for p in passages]
    for rid in relevant_ids:
        gold = set(tokens(FIXTURES.get(rid, rid)))
        if any(len(gold.intersection(b)) >= 3 for b in blobs):
            found.append(rid)
    return found
