"""PDF text extraction with page markers, scanned-page detection and optional OCR."""
from __future__ import annotations

import io
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field

MIN_PAGE_CHARS = 40


@dataclass
class Extraction:
    text: str  # pages joined with [[PAGE n]] markers
    pages: list[str]
    page_count: int
    method: str
    unreadable_pages: list[int] = field(default_factory=list)
    is_scanned: bool = False
    ocr_pages: list[int] = field(default_factory=list)
    error: str | None = None


def _ocr_available() -> bool:
    try:
        import pytesseract  # noqa: F401
    except Exception:
        return False
    return shutil.which("tesseract") is not None


def _ocr_page(pdf_bytes: bytes, page_index: int) -> str:
    import os
    import pypdfium2 as pdfium
    import pytesseract
    doc = pdfium.PdfDocument(pdf_bytes)
    img = doc[page_index].render(scale=2.5).to_pil()
    return pytesseract.image_to_string(img, lang=os.getenv("OCR_LANG", "eng"))


def extract_pdf(pdf_bytes: bytes) -> Extraction:
    pages: list[str] = []
    method = "pdfplumber"
    error = None
    try:
        import pdfplumber
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            for p in pdf.pages:
                pages.append(p.extract_text() or "")
    except Exception as e:  # damaged PDFs: fall back to poppler
        error = f"pdfplumber: {e}"
        pages = []
        if shutil.which("pdftotext"):
            with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
                f.write(pdf_bytes)
                f.flush()
                try:
                    out = subprocess.run(["pdftotext", "-layout", f.name, "-"], capture_output=True, timeout=120)
                    pages = out.stdout.decode("utf-8", "replace").split("\f")
                    if pages and not pages[-1].strip():
                        pages = pages[:-1]
                    method = "pdftotext"
                except Exception as e2:
                    error += f"; pdftotext: {e2}"
    import os
    unreadable = [i + 1 for i, t in enumerate(pages) if len(t.strip()) < MIN_PAGE_CHARS]
    ocr_pages: list[int] = []
    ocr_limit = int(os.getenv("OCR_MAX_PAGES", "8"))
    if unreadable and _ocr_available() and os.getenv("OCR_ENABLED", "true").lower() != "false":
        for pno in unreadable[:ocr_limit]:
            try:
                txt = _ocr_page(pdf_bytes, pno - 1)
                if len(txt.strip()) >= MIN_PAGE_CHARS:
                    pages[pno - 1] = txt
                    unreadable.remove(pno)
                    ocr_pages.append(pno)
                    method = method + "+ocr" if "+ocr" not in method else method
            except Exception as e:
                error = (error or "") + f"; ocr p{pno}: {e}"
    no_text_layer = len(unreadable) + len(ocr_pages)
    is_scanned = bool(pages) and no_text_layer * 2 >= len(pages)
    text = "\n".join(f"[[PAGE {i + 1}]]\n{t.strip()}" for i, t in enumerate(pages))
    return Extraction(text=text, pages=pages, page_count=len(pages), method=method if pages else "failed",
                      unreadable_pages=unreadable, is_scanned=is_scanned, ocr_pages=ocr_pages, error=error)
