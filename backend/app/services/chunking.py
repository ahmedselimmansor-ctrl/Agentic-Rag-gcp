"""Token-aware chunking.

The previous implementation measured `chunk_size` in **characters** while
reporting `token_count` in **tokens**, so the configured value did not correspond
to what the model or the embedding API actually limits. Everything here is
tokens, with structural boundaries preferred over blind splits.
"""

import re

from app.config import settings
from app.core.tokens import count_tokens, decode_units, encode_units, units_for_tokens

# Ordered strongest-to-weakest. Splitting on a heading or paragraph keeps a chunk
# semantically whole, which matters far more for retrieval than exact size.
_SPLIT_PATTERNS = [
    re.compile(r"\n#{1,6}\s"),      # markdown headings
    re.compile(r"\n\s*\n"),         # paragraph breaks
    re.compile(r"(?<=[.!?])\s+"),   # sentence ends
    re.compile(r"\n"),              # any newline
]


def _split_points(text: str) -> list[int]:
    points: set[int] = set()
    for pattern in _SPLIT_PATTERNS:
        points.update(m.start() for m in pattern.finditer(text))
    return sorted(points)


def chunk_text(
    text: str, max_tokens: int | None = None, overlap_tokens: int | None = None
) -> list[str]:
    """Split into chunks of at most `max_tokens`, overlapping by `overlap_tokens`."""
    max_tokens = max_tokens or settings.chunk_tokens
    overlap_tokens = overlap_tokens if overlap_tokens is not None else settings.chunk_overlap_tokens
    # An overlap >= size would never advance the cursor.
    overlap_tokens = max(0, min(overlap_tokens, max_tokens // 2))

    text = (text or "").strip()
    if not text:
        return []

    units = encode_units(text)
    max_units = units_for_tokens(max_tokens)
    overlap_units = units_for_tokens(overlap_tokens) if overlap_tokens else 0
    if len(units) <= max_units:
        return [text]

    boundaries = _split_points(text)
    chunks: list[str] = []
    cursor = 0

    while cursor < len(units):
        end = min(len(units), cursor + max_units)
        # Character offsets, needed to line units up with the boundary positions.
        offset = len(decode_units(units[:cursor]))
        piece = decode_units(units[cursor:end])

        if end < len(units):
            # Pull the cut back to the last structural boundary in the second half
            # of the window, so chunks break between ideas, not mid-sentence.
            window_end = offset + len(piece)
            candidates = [b for b in boundaries if offset + len(piece) // 2 < b < window_end]
            if candidates:
                piece = text[offset : candidates[-1]]
                end = cursor + max(1, len(encode_units(piece)))

        cleaned = piece.strip()
        if cleaned:
            chunks.append(cleaned)
        if end >= len(units):
            break
        # max(cursor + 1, ...) guarantees forward progress even if a boundary
        # lands inside the overlap window.
        cursor = max(cursor + 1, end - overlap_units)

    return chunks


def chunk_pages(pages: list[dict]) -> list[dict]:
    """Turn parsed pages into chunk records, carrying page/type provenance."""
    out: list[dict] = []
    index = 0
    for page in pages:
        if page.get("type") == "image":
            label = page.get("text") or "[image]"
            out.append(
                {
                    "content": label,
                    "chunk_index": index,
                    "token_count": count_tokens(label),
                    "metadata": {
                        "type": "image",
                        "path": page.get("path"),
                        "page": page.get("page"),
                    },
                }
            )
            index += 1
            continue

        for piece in chunk_text(page.get("text") or ""):
            out.append(
                {
                    "content": piece,
                    "chunk_index": index,
                    "token_count": count_tokens(piece),
                    "metadata": {"type": "text", "page": page.get("page", 1)},
                }
            )
            index += 1
    return out
