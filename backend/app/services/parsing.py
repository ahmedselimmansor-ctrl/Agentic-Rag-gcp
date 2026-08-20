from pathlib import Path

from bs4 import BeautifulSoup
from pypdf import PdfReader


IMAGE_TYPES = {"image/png", "image/jpeg", "image/jpg", "image/webp", "image/gif", "image/bmp"}


def parse_file(path: str, mime_type: str) -> list[dict]:
    p = Path(path)
    if mime_type in IMAGE_TYPES or p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}:
        return [{"type": "image", "path": str(p), "text": f"[image:{p.name}]"}]
    if mime_type == "application/pdf" or p.suffix.lower() == ".pdf":
        return _parse_pdf(p)
    if p.suffix.lower() in {".docx"}:
        return _parse_docx(p)
    if p.suffix.lower() in {".html", ".htm"}:
        return [{"type": "text", "text": BeautifulSoup(p.read_text(errors="ignore"), "html.parser").get_text("\n"), "page": 1}]
    return [{"type": "text", "text": p.read_text(errors="ignore"), "page": 1}]


def _parse_pdf(path: Path) -> list[dict]:
    reader = PdfReader(str(path))
    pages = []
    for i, page in enumerate(reader.pages, start=1):
        text = (page.extract_text() or "").strip()
        if text:
            pages.append({"type": "text", "text": text, "page": i})
    return pages or [{"type": "text", "text": "", "page": 1}]


def _parse_docx(path: Path) -> list[dict]:
    from docx import Document as Docx

    doc = Docx(str(path))
    text = "\n".join(p.text for p in doc.paragraphs if p.text.strip())
    return [{"type": "text", "text": text, "page": 1}]
