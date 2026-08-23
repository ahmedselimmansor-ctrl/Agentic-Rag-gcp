"""File parsing into page records.

Only the formats declared in `storage.ALLOWED_MIME_TYPES` reach here. The old
catch-all `read_text(errors="ignore")` branch is gone: silently indexing the
mojibake of a binary file poisons keyword search and wastes embedding spend.
"""

import csv
import io
import json
from pathlib import Path

from bs4 import BeautifulSoup
from pypdf import PdfReader

from app.core.logging import get_logger

log = get_logger(__name__)

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
TEXT_SUFFIXES = {".txt", ".text", ".log", ".md", ".markdown"}

# A single page of text that decodes to fewer than this many characters is
# treated as image-only, which is the usual signal that a PDF needs OCR.
_MIN_PAGE_CHARS = 8


class ParsingError(RuntimeError):
    pass


def parse_file(path: str, mime_type: str) -> list[dict]:
    p = Path(path)
    suffix = p.suffix.lower()
    declared = (mime_type or "").split(";")[0].strip().lower()

    if declared.startswith("image/") or suffix in IMAGE_SUFFIXES:
        return [{"type": "image", "path": str(p), "text": f"[image:{p.name}]", "page": 1}]
    if declared == "application/pdf" or suffix == ".pdf":
        return _parse_pdf(p)
    if suffix == ".docx":
        return _parse_docx(p)
    if suffix in {".html", ".htm"}:
        return _parse_html(p)
    if suffix == ".csv":
        return _parse_csv(p)
    if suffix == ".json":
        return _parse_json(p)
    if suffix in TEXT_SUFFIXES or declared.startswith("text/"):
        return _parse_text(p)
    raise ParsingError(f"no parser for '{declared or suffix or 'unknown'}'")


def _read_text(path: Path) -> str:
    raw = path.read_bytes()
    for encoding in ("utf-8", "utf-16", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ParsingError("could not decode file as text")


def _parse_text(path: Path) -> list[dict]:
    return [{"type": "text", "text": _read_text(path), "page": 1}]


def _parse_pdf(path: Path) -> list[dict]:
    try:
        reader = PdfReader(str(path))
    except Exception as exc:
        raise ParsingError(f"could not read PDF: {exc}") from exc

    if reader.is_encrypted:
        # An empty-password decrypt covers the common "owner password only" case.
        try:
            reader.decrypt("")
        except Exception as exc:
            raise ParsingError("PDF is password protected") from exc

    pages: list[dict] = []
    empty = 0
    for i, page in enumerate(reader.pages, start=1):
        try:
            text = (page.extract_text() or "").strip()
        except Exception:
            log.warning("failed to extract a PDF page", extra={"page": i})
            text = ""
        if len(text) < _MIN_PAGE_CHARS:
            empty += 1
            continue
        pages.append({"type": "text", "text": text, "page": i})

    if not pages:
        raise ParsingError(
            "no extractable text in PDF (it is probably scanned and needs OCR)"
        )
    if empty:
        log.info("PDF pages without extractable text", extra={"skipped": empty, "kept": len(pages)})
    return pages


def _parse_docx(path: Path) -> list[dict]:
    from docx import Document as Docx

    try:
        doc = Docx(str(path))
    except Exception as exc:
        raise ParsingError(f"could not read DOCX: {exc}") from exc

    parts = [p.text for p in doc.paragraphs if p.text.strip()]
    # Tables carry a lot of the meaning in business documents and were dropped.
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                parts.append(" | ".join(cells))
    text = "\n".join(parts).strip()
    if not text:
        raise ParsingError("DOCX contains no extractable text")
    return [{"type": "text", "text": text, "page": 1}]


def _parse_html(path: Path) -> list[dict]:
    soup = BeautifulSoup(_read_text(path), "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    text = soup.get_text("\n", strip=True)
    if not text:
        raise ParsingError("HTML contains no extractable text")
    return [{"type": "text", "text": text, "page": 1}]


def _parse_csv(path: Path) -> list[dict]:
    """Render rows as `header: value` lines so each row is independently meaningful
    once chunked — a bare comma-separated line loses its column names."""
    content = _read_text(path)
    reader = csv.reader(io.StringIO(content))
    try:
        rows = list(reader)
    except csv.Error as exc:
        raise ParsingError(f"malformed CSV: {exc}") from exc
    if not rows:
        raise ParsingError("CSV is empty")

    header = [h.strip() for h in rows[0]]
    lines = []
    for row in rows[1:]:
        pairs = [
            f"{header[i] if i < len(header) else f'col{i}'}: {value.strip()}"
            for i, value in enumerate(row)
            if value.strip()
        ]
        if pairs:
            lines.append("; ".join(pairs))
    return [{"type": "text", "text": "\n".join(lines) or content, "page": 1}]


def _parse_json(path: Path) -> list[dict]:
    content = _read_text(path)
    try:
        parsed = json.loads(content)
    except ValueError as exc:
        raise ParsingError(f"invalid JSON: {exc}") from exc
    return [{"type": "text", "text": json.dumps(parsed, indent=2, ensure_ascii=False), "page": 1}]
