"""Embedding provider.

The rule this module exists to enforce: **a vector is never silently faked.**

The previous implementation caught every exception and returned locally hashed
vectors. A bad key, a wrong region or a transient 503 therefore wrote garbage
vectors into the same column as real ones, with no error and no way to tell them
apart afterwards. Retrieval quality collapsed invisibly.

Now:

* No API key configured -> deterministic offline embeddings, explicitly flagged
  ``degraded`` and tagged with the model name ``OFFLINE_MODEL``.
* API key configured -> real calls with bounded retries. Persistent failure
  raises `EmbeddingError`. It never falls back (unless `strict_embeddings` is
  explicitly disabled outside production).
* Every vector carries the model that produced it, so `retrieval` can refuse to
  compare vectors from different models.
"""

import base64
import hashlib
import math
import random
import re
import time
from dataclasses import dataclass
from pathlib import Path

import httpx
import numpy as np

from app.config import settings
from app.core.logging import get_logger

log = get_logger(__name__)

OFFLINE_MODEL = "offline-hash-v1"

# Content elements per request. The API caps this at 20.
_MAX_BATCH = 20
_MAX_TEXT_CHARS = 8000
_RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}

_WORD_RE = re.compile(r"[a-z0-9]+")


class EmbeddingError(RuntimeError):
    """Raised when a configured embedding provider could not produce vectors."""


@dataclass(frozen=True)
class EmbeddingResult:
    vectors: list[list[float]]
    model: str
    dim: int
    degraded: bool

    def __len__(self) -> int:
        return len(self.vectors)


# ── offline deterministic embeddings ────────────────────────────────────────


def _features(text: str) -> list[str]:
    """Word unigrams, bigrams and 4-char shingles.

    Bigrams capture a little word order and character shingles give partial
    robustness to morphology and typos, which makes offline cosine scores
    meaningful for local development and for the eval harness rather than noise.
    """
    words = _WORD_RE.findall((text or "").lower())
    feats: list[str] = list(words)
    feats.extend(f"{a}_{b}" for a, b in zip(words, words[1:], strict=False))
    joined = " ".join(words)
    feats.extend(joined[i : i + 4] for i in range(0, max(0, len(joined) - 3)))
    return feats or ["\x00empty"]


def offline_embed(text: str, dim: int | None = None) -> list[float]:
    """Signed hashing trick with sublinear term weighting, L2 normalised.

    Deterministic across processes and platforms: it depends only on blake2b,
    never on Python's salted `hash()`.
    """
    dim = dim or settings.embedding_dim
    counts: dict[int, float] = {}
    signs: dict[int, float] = {}
    for feat in _features(text):
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        value = int.from_bytes(digest, "big")
        index = value % dim
        counts[index] = counts.get(index, 0.0) + 1.0
        signs.setdefault(index, 1.0 if (value >> 63) & 1 else -1.0)

    vec = np.zeros(dim, dtype=np.float64)
    for index, count in counts.items():
        vec[index] = signs[index] * (1.0 + math.log(count))

    norm = float(np.linalg.norm(vec))
    if norm > 0:
        vec /= norm
    return vec.tolist()


def _offline_result(count: int, texts: list[str]) -> EmbeddingResult:
    return EmbeddingResult(
        vectors=[offline_embed(t) for t in texts[:count]],
        model=OFFLINE_MODEL,
        dim=settings.embedding_dim,
        degraded=True,
    )


# ── DashScope multimodal embeddings ─────────────────────────────────────────


def _endpoint() -> str:
    return (
        f"{settings.resolved_dashscope_base_url}"
        "/services/embeddings/multimodal-embedding/multimodal-embedding"
    )


def _post_with_retry(payload: dict) -> dict:
    """POST with exponential backoff and jitter. Raises EmbeddingError on give-up."""
    headers = {
        "Authorization": f"Bearer {settings.dashscope_api_key}",
        "Content-Type": "application/json",
    }
    last_error = "unknown error"
    attempts = max(1, settings.dashscope_max_retries)

    for attempt in range(attempts):
        try:
            with httpx.Client(timeout=settings.dashscope_timeout_seconds) as client:
                response = client.post(_endpoint(), json=payload, headers=headers)
        except httpx.RequestError as exc:
            last_error = f"transport error: {exc}"
        else:
            if response.status_code < 400:
                try:
                    return response.json()
                except ValueError as exc:
                    last_error = f"invalid JSON response: {exc}"
                    break  # A malformed 200 will not fix itself on retry.
            else:
                last_error = f"HTTP {response.status_code}: {response.text[:400]}"
                # 4xx other than throttling are configuration errors, not blips.
                if response.status_code not in _RETRYABLE_STATUS:
                    break

        if attempt < attempts - 1:
            backoff = (2**attempt) * 0.5 + random.uniform(0, 0.25)
            log.warning(
                "embedding call failed, retrying",
                extra={"attempt": attempt + 1, "backoff_s": round(backoff, 2), "error": last_error},
            )
            time.sleep(backoff)

    raise EmbeddingError(f"DashScope embedding failed after {attempts} attempt(s): {last_error}")


def _parse_embeddings(data: dict, expected: int) -> list[list[float]]:
    output = data.get("output") or {}
    raw = output.get("embeddings")
    if not isinstance(raw, list) or not raw:
        code = data.get("code") or data.get("message") or "no embeddings in response"
        raise EmbeddingError(f"DashScope embedding response rejected: {code}")

    # The API documents an `index` per element but does not promise ordering.
    ordered = sorted(raw, key=lambda e: int(e.get("index", 0)))
    vectors = [e.get("embedding") for e in ordered]
    if any(not isinstance(v, list) or not v for v in vectors):
        raise EmbeddingError("DashScope returned a malformed embedding vector")
    if len(vectors) != expected:
        raise EmbeddingError(
            f"DashScope returned {len(vectors)} vectors for {expected} inputs"
        )

    dim = len(vectors[0])
    if dim != settings.embedding_dim:
        # Fatal: the pgvector column is fixed-width, so writing this would fail
        # on insert anyway — better to say exactly why.
        raise EmbeddingError(
            f"{settings.embedding_model} returned {dim}-d vectors but EMBEDDING_DIM "
            f"is {settings.embedding_dim}"
        )
    return [[float(x) for x in v] for v in vectors]


def _embed_contents(contents: list[dict], describe: list[str]) -> EmbeddingResult:
    """Embed a batch of DashScope content elements (`{"text":...}`/`{"image":...}`)."""
    if not contents:
        return EmbeddingResult([], settings.embedding_model, settings.embedding_dim, False)

    if not settings.embeddings_configured:
        # Documented offline mode, not a failure. Logged once per call at debug.
        log.debug("embedding offline: DASHSCOPE_API_KEY not set", extra={"count": len(contents)})
        return _offline_result(len(contents), describe)

    try:
        vectors: list[list[float]] = []
        batch_size = min(settings.embedding_batch_size, _MAX_BATCH)
        for start in range(0, len(contents), batch_size):
            window = contents[start : start + batch_size]
            data = _post_with_retry(
                {"model": settings.embedding_model, "input": {"contents": window}}
            )
            vectors.extend(_parse_embeddings(data, len(window)))
        return EmbeddingResult(vectors, settings.embedding_model, settings.embedding_dim, False)
    except EmbeddingError:
        if settings.strict_embeddings:
            # Loud on purpose. A silent degrade here is what corrupted the index.
            log.exception("embedding provider failed", extra={"count": len(contents)})
            raise
        log.error(
            "embedding provider failed; STRICT_EMBEDDINGS is off so falling back "
            "to offline vectors. These are tagged degraded and are not comparable "
            "to provider vectors.",
            extra={"count": len(contents)},
        )
        return _offline_result(len(contents), describe)


# ── public API ──────────────────────────────────────────────────────────────


def embed_texts(texts: list[str]) -> EmbeddingResult:
    if not texts:
        return EmbeddingResult([], current_model(), settings.embedding_dim, not_configured())
    clean = [(t or "")[:_MAX_TEXT_CHARS] for t in texts]
    return _embed_contents([{"text": t} for t in clean], clean)


def embed_query(text: str, image_path: str | None = None) -> EmbeddingResult:
    contents: list[dict] = []
    describe: list[str] = []
    if text:
        contents.append({"text": text[:_MAX_TEXT_CHARS]})
        describe.append(text[:_MAX_TEXT_CHARS])
    if image_path:
        contents.append({"image": image_data_uri(image_path)})
        describe.append(f"[image:{Path(image_path).name}]")
    if not contents:
        raise EmbeddingError("cannot embed an empty query")

    result = _embed_contents(contents, describe)
    if len(result.vectors) > 1:
        # Text+image: mean-pool then renormalise so the fused query vector stays
        # on the unit sphere and remains comparable under cosine distance.
        pooled = np.mean(np.array(result.vectors, dtype=np.float64), axis=0)
        norm = float(np.linalg.norm(pooled))
        if norm > 0:
            pooled /= norm
        return EmbeddingResult([pooled.tolist()], result.model, result.dim, result.degraded)
    return result


def embed_image(path: str) -> EmbeddingResult:
    return _embed_contents([{"image": image_data_uri(path)}], [f"[image:{Path(path).name}]"])


def current_model() -> str:
    """The model name that will be stamped onto vectors produced right now."""
    return settings.embedding_model if settings.embeddings_configured else OFFLINE_MODEL


def not_configured() -> bool:
    return not settings.embeddings_configured


def image_data_uri(path: str) -> str:
    """Read an already-validated local/GCS path into a base64 data URI.

    Callers must pass a path that came from a document row owned by the current
    user. `app.services.storage.read_bytes` re-checks containment; this function
    does not accept arbitrary user input.
    """
    from app.services.storage import read_bytes, resolve_path

    local = resolve_path(path)
    raw = read_bytes(local)
    suffix = Path(local).suffix.lower().lstrip(".") or "png"
    if suffix == "jpg":
        suffix = "jpeg"
    return f"data:image/{suffix};base64,{base64.b64encode(raw).decode('ascii')}"
