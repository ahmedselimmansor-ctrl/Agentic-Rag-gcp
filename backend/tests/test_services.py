"""Unit tests for the retrieval and generation services."""

import math

import pytest

from app.core.tokens import count_tokens, truncate_to_tokens
from app.core.vectors import as_pgvector
from app.services.chunking import chunk_pages, chunk_text
from app.services.embeddings import (
    OFFLINE_MODEL,
    EmbeddingError,
    embed_query,
    embed_texts,
    offline_embed,
)
from app.services.hybrid import rrf_fuse
from app.services.rerank import rerank


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


# ── offline embeddings ──────────────────────────────────────────────────────


def test_offline_embed_is_deterministic():
    assert offline_embed("pgvector cosine search") == offline_embed("pgvector cosine search")


def test_offline_embed_is_unit_length():
    vector = offline_embed("retrieval augmented generation")
    assert math.isclose(math.sqrt(sum(x * x for x in vector)), 1.0, rel_tol=1e-9)


def test_offline_embed_has_configured_dimension():
    from app.config import settings

    assert len(offline_embed("anything")) == settings.embedding_dim


def test_offline_embed_ranks_related_text_higher():
    """The fallback must produce meaningful similarity, not noise —
    the old md5-per-token version scored unrelated text just as highly."""
    query = offline_embed("how does pgvector similarity search work")
    related = offline_embed("pgvector stores embeddings and ranks neighbours by cosine distance")
    unrelated = offline_embed("the mitochondrion is the powerhouse of the cell")
    assert cosine(query, related) > cosine(query, unrelated)


def test_offline_embed_handles_empty_input():
    assert len(offline_embed("")) > 0


def test_embed_texts_reports_degraded_without_a_key():
    result = embed_texts(["hello world"])
    assert result.degraded is True
    assert result.model == OFFLINE_MODEL
    assert len(result.vectors) == 1


def test_embed_texts_batches_correctly():
    result = embed_texts([f"document number {i}" for i in range(37)])
    assert len(result.vectors) == 37


def test_embed_empty_query_raises():
    with pytest.raises(EmbeddingError):
        embed_query("")


def test_strict_mode_raises_instead_of_faking(monkeypatch):
    """A configured-but-failing provider must never silently return hash vectors."""
    monkeypatch.setattr("app.services.embeddings.settings.dashscope_api_key", "sk-test")
    monkeypatch.setattr("app.services.embeddings.settings.strict_embeddings", True)
    monkeypatch.setattr("app.services.embeddings.settings.dashscope_max_retries", 1)

    def explode(_payload):
        raise EmbeddingError("simulated provider outage")

    monkeypatch.setattr("app.services.embeddings._post_with_retry", explode)
    with pytest.raises(EmbeddingError):
        embed_texts(["this must not become a hash vector"])


def test_non_strict_mode_degrades_loudly(monkeypatch):
    monkeypatch.setattr("app.services.embeddings.settings.dashscope_api_key", "sk-test")
    monkeypatch.setattr("app.services.embeddings.settings.strict_embeddings", False)

    def explode(_payload):
        raise EmbeddingError("simulated provider outage")

    monkeypatch.setattr("app.services.embeddings._post_with_retry", explode)
    result = embed_texts(["fallback please"])
    assert result.degraded is True
    assert result.model == OFFLINE_MODEL


def test_dimension_mismatch_from_provider_is_fatal(monkeypatch):
    from app.services.embeddings import _parse_embeddings

    monkeypatch.setattr("app.services.embeddings.settings.embedding_dim", 768)
    payload = {"output": {"embeddings": [{"index": 0, "embedding": [0.1] * 512}]}}
    with pytest.raises(EmbeddingError, match="512-d"):
        _parse_embeddings(payload, expected=1)


def test_provider_response_is_reordered_by_index(monkeypatch):
    from app.services.embeddings import _parse_embeddings

    monkeypatch.setattr("app.services.embeddings.settings.embedding_dim", 2)
    payload = {
        "output": {
            "embeddings": [
                {"index": 1, "embedding": [9.0, 9.0]},
                {"index": 0, "embedding": [1.0, 1.0]},
            ]
        }
    }
    assert _parse_embeddings(payload, expected=2)[0] == [1.0, 1.0]


# ── rerank ──────────────────────────────────────────────────────────────────


def test_rerank_fallback_is_relevance_ordered():
    """The old fallback returned input order dressed up as scores."""
    documents = [
        "completely unrelated text about gardening",
        "pgvector ranks neighbours by cosine distance",
        "a short note",
    ]
    result = rerank("pgvector cosine distance", documents)
    assert result.degraded is True
    assert result.ranking[0][0] == 1


def test_rerank_empty_documents():
    assert rerank("anything", []).ranking == []


def test_rerank_respects_api_document_cap(monkeypatch):
    monkeypatch.setattr("app.services.rerank.settings.rerank_max_documents", 5)
    result = rerank("query", [f"document {i}" for i in range(50)], top_n=50)
    assert all(index < 5 for index, _ in result.ranking)


def test_rerank_ignores_out_of_range_indices():
    from app.services.rerank import _parse

    payload = {"output": {"results": [{"index": 99, "relevance_score": 1.0}, {"index": 0, "relevance_score": 0.5}]}}
    assert _parse(payload, document_count=2) == [(0, 0.5)]


# ── RRF ─────────────────────────────────────────────────────────────────────


def test_rrf_empty():
    assert rrf_fuse([]) == []


def test_rrf_rewards_appearing_in_both_rankings():
    dense = [{"id": "a", "source": "dense"}, {"id": "b", "source": "dense"}]
    sparse = [{"id": "b", "source": "keyword"}, {"id": "c", "source": "keyword"}]
    fused = rrf_fuse([dense, sparse])
    assert fused[0]["id"] == "b"
    assert fused[0]["matched_by"] == ["dense", "keyword"]


def test_rrf_does_not_collide_on_position():
    """Items without ids used to collide on their rank index and overwrite
    each other; distinct content must stay distinct."""
    fused = rrf_fuse([[{"content": "first"}], [{"content": "second"}]])
    assert len(fused) == 2


def test_rrf_rejects_mismatched_weights():
    with pytest.raises(ValueError, match="same length"):
        rrf_fuse([[{"id": "a"}]], weights=[1.0, 2.0])


# ── chunking ────────────────────────────────────────────────────────────────


def test_short_text_is_one_chunk():
    assert chunk_text("a short sentence") == ["a short sentence"]


def test_empty_text_produces_no_chunks():
    assert chunk_text("") == []
    assert chunk_text("   ") == []


def test_long_text_is_split_and_covers_content():
    text = " ".join(f"sentence number {i} about retrieval." for i in range(600))
    chunks = chunk_text(text, max_tokens=100, overlap_tokens=10)
    assert len(chunks) > 1
    assert all(chunk.strip() for chunk in chunks)
    # Nothing is lost at the seams.
    assert "sentence number 0" in chunks[0]
    assert "sentence number 599" in chunks[-1]


def test_chunking_always_terminates_with_large_overlap():
    """overlap >= size would never advance the cursor."""
    text = " ".join(f"word{i}" for i in range(2000))
    chunks = chunk_text(text, max_tokens=50, overlap_tokens=500)
    assert 1 < len(chunks) < 1000


def test_chunk_pages_preserves_image_metadata():
    pieces = chunk_pages(
        [
            {"type": "image", "path": "/uploads/x.png", "text": "[image:x.png]", "page": 1},
            {"type": "text", "text": "some prose about vectors", "page": 2},
        ]
    )
    assert pieces[0]["metadata"]["type"] == "image"
    assert pieces[0]["metadata"]["path"] == "/uploads/x.png"
    assert pieces[1]["metadata"]["page"] == 2
    assert [p["chunk_index"] for p in pieces] == [0, 1]


# ── tokens & vectors ────────────────────────────────────────────────────────


def test_count_tokens():
    assert count_tokens("") == 0
    assert count_tokens("hello world") > 0


def test_truncate_to_tokens():
    long_text = "word " * 1000
    assert count_tokens(truncate_to_tokens(long_text, 10)) <= 12
    assert truncate_to_tokens("short", 100) == "short"


def test_pgvector_literal():
    literal = as_pgvector([0.1, -0.2, 1])
    assert literal.startswith("[") and literal.endswith("]")
    assert "0.10000000" in literal


@pytest.mark.parametrize("bad", [[float("nan")], [float("inf")], [1.0, float("-inf")]])
def test_pgvector_rejects_non_finite(bad):
    """A NaN in the column makes every distance against that row NaN."""
    with pytest.raises(ValueError, match="NaN or infinity"):
        as_pgvector(bad)


def test_pgvector_rejects_empty():
    with pytest.raises(ValueError):
        as_pgvector([])
