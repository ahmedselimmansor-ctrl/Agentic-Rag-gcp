# Luna knowledge seed

Retrieval-augmented generation retrieves relevant passages then conditions the LLM on that context.

pgvector stores embeddings in PostgreSQL and ranks neighbors by cosine or L2 distance.

A cross-encoder reranker such as qwen3-rerank scores query-passage pairs more precisely than bi-encoders.

Long-term memory stores durable user facts as embeddings; short-term memory is the recent chat window.

Dense retrieval uses embedding similarity. Sparse retrieval uses keyword overlap. Reciprocal rank fusion merges both lists before reranking.
