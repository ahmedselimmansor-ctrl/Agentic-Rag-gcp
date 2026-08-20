from app.core.vectors import as_pgvector
from app.main import app
from app.services.hybrid import rrf_fuse
from app.services.storage import safe_name


def test_routes_registered():
    paths = {r.path for r in app.routes}
    assert "/health" in paths
    assert "/ready" in paths
    assert "/api/chat/stream" in paths
    assert "/api/search" in paths
    assert "/api/traces" in paths


def test_rrf_empty():
    assert rrf_fuse([]) == []


def test_safe_name():
    assert "/" not in safe_name("../../etc/passwd")
    assert safe_name("a/b/c.pdf") == "c.pdf"


def test_pgvector_literal():
    lit = as_pgvector([0.1, -0.2, 1])
    assert lit.startswith("[") and lit.endswith("]")
    assert "0.10000000" in lit
