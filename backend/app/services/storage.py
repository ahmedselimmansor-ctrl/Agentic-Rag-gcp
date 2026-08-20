import tempfile
from pathlib import Path

from app.config import settings
from app.core.ids import new_id


def safe_name(filename: str) -> str:
    name = Path(filename or "upload.bin").name.replace("\x00", "")
    return name[:180] or "upload.bin"


def save_upload(filename: str, data: bytes) -> str:
    name = safe_name(filename)
    if settings.gcs_bucket:
        return _save_gcs(name, data)
    dest_dir = Path(settings.upload_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    path = dest_dir / f"{new_id()}_{name}"
    path.write_bytes(data)
    return str(path)


def resolve_path(path: str) -> str:
    if not path.startswith("gs://"):
        return path
    data = read_bytes(path)
    dest = Path(tempfile.gettempdir()) / Path(path).name
    dest.write_bytes(data)
    return str(dest)


def read_bytes(path: str) -> bytes:
    if path.startswith("gs://"):
        from google.cloud import storage

        rest = path[5:]
        bucket_name, blob_name = rest.split("/", 1)
        client = storage.Client(project=settings.gcp_project or None)
        return client.bucket(bucket_name).blob(blob_name).download_as_bytes()
    return Path(path).read_bytes()


def _save_gcs(filename: str, data: bytes) -> str:
    from google.cloud import storage

    client = storage.Client(project=settings.gcp_project or None)
    bucket = client.bucket(settings.gcs_bucket)
    blob_name = f"uploads/{new_id()}_{safe_name(filename)}"
    bucket.blob(blob_name).upload_from_string(data)
    return f"gs://{settings.gcs_bucket}/{blob_name}"
