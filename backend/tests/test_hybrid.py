from app.services.embeddings import local_embed
from app.services.hybrid import rrf_fuse
from app.services.memory import extract_facts
from app.services.chunking import chunk_pages


def test_rrf_prefers_consensus():
    a = [{"id": "x", "content": "a"}, {"id": "y", "content": "b"}]
    b = [{"id": "y", "content": "b"}, {"id": "x", "content": "a"}]
    fused = rrf_fuse([a, b])
    assert {r["id"] for r in fused} == {"x", "y"}
    assert "rrf_score" in fused[0]


def test_extract_facts():
    facts = extract_facts("My name is Ahmed. I prefer dark mode.", "ok")
    assert any("Ahmed" in f or "prefer" in f.lower() for f in facts)


def test_chunk_pages_image():
    out = chunk_pages([{"type": "image", "text": "[image:a.png]", "path": "/tmp/a.png"}])
    assert out[0]["metadata"]["type"] == "image"


def test_local_embed_similar_text():
    a = local_embed("retrieval augmented generation context")
    b = local_embed("retrieval augmented generation passages")
    c = local_embed("unrelated cooking recipe pasta")
    sim_ab = sum(x * y for x, y in zip(a, b))
    sim_ac = sum(x * y for x, y in zip(a, c))
    assert sim_ab > sim_ac
