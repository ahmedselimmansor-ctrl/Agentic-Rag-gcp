from app.config import settings
from app.core.tokens import count_tokens


def chunk_text(text: str, size: int | None = None, overlap: int | None = None) -> list[str]:
    size = size or settings.chunk_size
    overlap = overlap or settings.chunk_overlap
    text = (text or "").strip()
    if not text:
        return []
    if len(text) <= size:
        return [text]

    chunks: list[str] = []
    start = 0
    n = len(text)
    while start < n:
        end = min(n, start + size)
        if end < n:
            cut = text.rfind("\n", start + size // 2, end)
            if cut == -1:
                cut = text.rfind(" ", start + size // 2, end)
            if cut != -1:
                end = cut
        piece = text[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= n:
            break
        start = max(0, end - overlap)
    return chunks


def chunk_pages(pages: list[dict]) -> list[dict]:
    out: list[dict] = []
    idx = 0
    for page in pages:
        if page.get("type") == "image":
            out.append(
                {
                    "content": page.get("text") or "[image]",
                    "chunk_index": idx,
                    "token_count": count_tokens(page.get("text") or ""),
                    "metadata": {"type": "image", "path": page.get("path"), "page": page.get("page")},
                }
            )
            idx += 1
            continue
        for piece in chunk_text(page.get("text") or ""):
            out.append(
                {
                    "content": piece,
                    "chunk_index": idx,
                    "token_count": count_tokens(piece),
                    "metadata": {"type": "text", "page": page.get("page", 1)},
                }
            )
            idx += 1
    return out
