from app.services.chunking import chunk_text


def test_chunk_respects_size():
    text = "word " * 400
    chunks = chunk_text(text, size=80, overlap=10)
    assert len(chunks) > 1
    assert all(len(c) <= 90 for c in chunks)


def test_empty():
    assert chunk_text("") == []
