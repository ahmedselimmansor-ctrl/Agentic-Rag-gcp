import base64
import hashlib
from pathlib import Path

import httpx
import numpy as np

from app.config import settings


class EmbeddingError(RuntimeError):
    pass


def local_embed(text: str) -> list[float]:
    dim = settings.embedding_dim
    vec = np.zeros(dim, dtype=np.float64)
    for tok in (text or "empty").lower().split():
        h = int(hashlib.md5(tok.encode()).hexdigest(), 16)
        vec[h % dim] += 1.0 if (h // dim) % 2 == 0 else -1.0
    n = np.linalg.norm(vec)
    if n:
        vec = vec / n
    return vec.tolist()


def _image_data_uri(path: str) -> str:
    from app.services.storage import read_bytes, resolve_path

    local = resolve_path(path)
    raw = read_bytes(local)
    path = local
    ext = Path(path).suffix.lower().lstrip(".") or "png"
    if ext == "jpg":
        ext = "jpeg"
    b64 = base64.b64encode(raw).decode("ascii")
    return f"data:image/{ext};base64,{b64}"


def embed_contents(contents: list[dict]) -> list[list[float]]:
    if not contents:
        return []
    if not settings.dashscope_api_key:
        return [local_embed(str(c.get("text") or c.get("image") or "")) for c in contents]

    url = f"{settings.dashscope_base_url.rstrip('/')}/services/embeddings/multimodal-embedding/multimodal-embedding"
    payload = {"model": settings.embedding_model, "input": {"contents": contents}}
    headers = {
        "Authorization": f"Bearer {settings.dashscope_api_key}",
        "Content-Type": "application/json",
    }
    try:
        with httpx.Client(timeout=60) as client:
            res = client.post(url, json=payload, headers=headers)
            data = res.json()
        if res.status_code >= 400 or "output" not in data:
            raise EmbeddingError(data.get("message") or data.get("code") or str(data))
        embeddings = sorted(data["output"]["embeddings"], key=lambda e: e["index"])
        return [e["embedding"] for e in embeddings]
    except Exception:
        return [local_embed(str(c.get("text") or c.get("image") or "")) for c in contents]


def embed_texts(texts: list[str]) -> list[list[float]]:
    vectors: list[list[float]] = []
    batch = 8
    for i in range(0, len(texts), batch):
        contents = [{"text": t[:4000]} for t in texts[i : i + batch]]
        vectors.extend(embed_contents(contents))
    return vectors


def embed_query(text: str, image_path: str | None = None) -> list[float]:
    contents: list[dict] = []
    if text:
        contents.append({"text": text[:4000]})
    if image_path:
        contents.append({"image": _image_data_uri(image_path)})
    if not contents:
        raise EmbeddingError("empty query")
    return embed_contents(contents)[0]


def embed_image(path: str) -> list[float]:
    return embed_contents([{"image": _image_data_uri(path)}])[0]
