"""Upload storage with path containment.

Threat this module closes: `image_path` used to arrive from the request body and
flow into `Path(path).read_bytes()`. A client could send `/etc/passwd`, or a
`gs://` URL for any bucket the service account could reach, and the bytes were
base64-encoded and shipped to a third-party embedding API — a blind file read
with exfiltration.

Two defences, both required:

1. Routes never accept a path from a client. Paths only ever come from a
   `documents` row already checked for ownership (`app.api.deps.owned_document`).
2. Every read still re-validates containment here, so a future caller that
   forgets rule 1 fails closed rather than reading arbitrary files.
"""

import hashlib
import re
import tempfile
from pathlib import Path

from app.config import settings
from app.core.ids import new_id
from app.core.logging import get_logger

log = get_logger(__name__)

_GCS_PREFIX = "gs://"
_UNSAFE_CHARS = re.compile(r"[^A-Za-z0-9._ \-()]+")

# Uploads are restricted to formats the parser actually understands. Anything
# else was previously read as text with errors ignored, producing chunks of
# mojibake that polluted retrieval.
ALLOWED_MIME_TYPES = {
    "application/pdf": {".pdf"},
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": {".docx"},
    "text/plain": {".txt", ".text", ".log"},
    "text/markdown": {".md", ".markdown"},
    "text/csv": {".csv"},
    "text/html": {".html", ".htm"},
    "application/json": {".json"},
    "image/png": {".png"},
    "image/jpeg": {".jpg", ".jpeg"},
    "image/webp": {".webp"},
    "image/gif": {".gif"},
}

# Leading bytes used to confirm the declared type. A client-supplied Content-Type
# is a hint, not evidence.
_MAGIC = {
    ".pdf": [b"%PDF-"],
    ".docx": [b"PK\x03\x04"],
    ".png": [b"\x89PNG\r\n\x1a\n"],
    ".jpg": [b"\xff\xd8\xff"],
    ".jpeg": [b"\xff\xd8\xff"],
    ".gif": [b"GIF87a", b"GIF89a"],
    ".webp": [b"RIFF"],
}


class StorageError(RuntimeError):
    pass


class UnsafePathError(StorageError):
    """A path escaped the configured storage root."""


def safe_name(filename: str) -> str:
    """Strip directory components and anything not filename-safe."""
    name = Path(filename or "upload.bin").name
    name = name.replace("\x00", "").strip()
    name = _UNSAFE_CHARS.sub("_", name)
    name = name.lstrip(".") or "upload.bin"
    if len(name) > 180:
        stem, dot, suffix = name.rpartition(".")
        name = (stem[: 175 - len(suffix)] + dot + suffix) if dot else name[:180]
    return name


def upload_root() -> Path:
    root = Path(settings.upload_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def content_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def validate_upload(filename: str, mime_type: str, data: bytes) -> tuple[str, str]:
    """Validate size, extension, declared type and magic bytes.

    Returns the sanitised (name, mime_type). Raises StorageError on rejection.
    """
    if not data:
        raise StorageError("file is empty")
    if len(data) > settings.max_upload_bytes:
        limit_mb = settings.max_upload_bytes // (1024 * 1024)
        raise StorageError(f"file too large (max {limit_mb}MB)")

    name = safe_name(filename)
    suffix = Path(name).suffix.lower()
    declared = (mime_type or "").split(";")[0].strip().lower()

    allowed_suffixes = ALLOWED_MIME_TYPES.get(declared)
    if allowed_suffixes is None:
        # Fall back to the extension so a browser sending octet-stream still works.
        matches = [m for m, exts in ALLOWED_MIME_TYPES.items() if suffix in exts]
        if not matches:
            raise StorageError(
                f"unsupported file type '{declared or suffix or 'unknown'}'; "
                f"allowed: {', '.join(sorted({e for v in ALLOWED_MIME_TYPES.values() for e in v}))}"
            )
        declared = matches[0]
    elif suffix and suffix not in allowed_suffixes:
        raise StorageError(f"extension '{suffix}' does not match content type '{declared}'")

    for magic in _MAGIC.get(suffix, []):
        if data.startswith(magic):
            break
    else:
        if suffix in _MAGIC:
            raise StorageError(f"file content does not look like a valid {suffix} file")

    return name, declared


def save_upload(filename: str, data: bytes) -> str:
    name = safe_name(filename)
    if settings.gcs_bucket:
        return _save_gcs(name, data)
    # A generated id prefix guarantees uniqueness and means the stored path never
    # depends on attacker-influenced text for collision safety.
    path = upload_root() / f"{new_id()}_{name}"
    path.write_bytes(data)
    return str(path)


def assert_safe_path(path: str) -> str:
    """Raise unless `path` is inside the configured local root or GCS bucket."""
    if not path:
        raise UnsafePathError("empty storage path")

    if path.startswith(_GCS_PREFIX):
        remainder = path[len(_GCS_PREFIX) :]
        bucket, _, blob = remainder.partition("/")
        if not settings.gcs_bucket:
            raise UnsafePathError("GCS path supplied but GCS_BUCKET is not configured")
        if bucket != settings.gcs_bucket:
            raise UnsafePathError(f"path targets bucket '{bucket}', not the configured bucket")
        if not blob or ".." in blob.split("/"):
            raise UnsafePathError("invalid GCS object name")
        return path

    root = upload_root()
    try:
        resolved = Path(path).expanduser().resolve()
    except (OSError, RuntimeError) as exc:
        raise UnsafePathError(f"unresolvable path: {exc}") from exc
    # relative_to on resolved paths defeats both `..` traversal and symlinks that
    # point outside the root.
    if resolved != root and root not in resolved.parents:
        log.error("blocked read outside storage root", extra={"attempted": str(resolved)})
        raise UnsafePathError("path is outside the upload directory")
    return str(resolved)


def read_bytes(path: str) -> bytes:
    safe = assert_safe_path(path)
    if safe.startswith(_GCS_PREFIX):
        from google.cloud import storage

        bucket_name, blob_name = safe[len(_GCS_PREFIX) :].split("/", 1)
        client = storage.Client(project=settings.gcp_project or None)
        return client.bucket(bucket_name).blob(blob_name).download_as_bytes()
    return Path(safe).read_bytes()


def resolve_path(path: str) -> str:
    """Return a local filesystem path, materialising a GCS object if needed."""
    safe = assert_safe_path(path)
    if not safe.startswith(_GCS_PREFIX):
        return safe
    data = read_bytes(safe)
    # NamedTemporaryFile(delete=False) keeps the file readable after close; the
    # caller-visible lifetime is a single ingest/embed call.
    with tempfile.NamedTemporaryFile(
        delete=False, suffix=Path(safe).suffix, prefix="luna-"
    ) as handle:
        handle.write(data)
        return handle.name


def delete_stored(path: str) -> None:
    """Best-effort removal of the backing object when a document is deleted."""
    try:
        safe = assert_safe_path(path)
    except UnsafePathError:
        log.warning("refusing to delete unsafe stored path")
        return
    try:
        if safe.startswith(_GCS_PREFIX):
            from google.cloud import storage

            bucket_name, blob_name = safe[len(_GCS_PREFIX) :].split("/", 1)
            client = storage.Client(project=settings.gcp_project or None)
            client.bucket(bucket_name).blob(blob_name).delete()
        else:
            Path(safe).unlink(missing_ok=True)
    except Exception:
        # Orphaned bytes are a cleanup-job problem, not a reason to fail the request.
        log.warning("could not delete stored object", exc_info=True)


def _save_gcs(filename: str, data: bytes) -> str:
    from google.cloud import storage

    client = storage.Client(project=settings.gcp_project or None)
    blob_name = f"uploads/{new_id()}_{safe_name(filename)}"
    client.bucket(settings.gcs_bucket).blob(blob_name).upload_from_string(data)
    return f"{_GCS_PREFIX}{settings.gcs_bucket}/{blob_name}"
