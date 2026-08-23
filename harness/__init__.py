"""Luna RAG evaluation harness.

Runs the *application's own* retrieval code against a labelled corpus and gates
CI on the result. See `harness/README.md` for the methodology.
"""

import sys
from pathlib import Path

# The harness imports `app.*` directly so it exercises the real chunker,
# embedder, fusion and reranker rather than a reimplementation that can drift.
_BACKEND = Path(__file__).resolve().parent.parent / "backend"
if _BACKEND.is_dir() and str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))
