"""PDF first-page rasterisation.

A PDF upload is not something the pipeline can read: the detector and the OCR
model take an image, not a page description. So the moment a PDF reaches the
worker, its FIRST page is rendered to a PNG and that PNG is what `process_image`
sees — exactly as if the operator had uploaded a scan.

Why the first page only: a drawing PDF in this archive is one sheet per file,
and the sheet (with its title block) is the first page. A multi-page PDF is
treated as a single sheet whose first page carries the drawing; the rest is not
read, which is stated here rather than discovered later.

Why PyMuPDF (`fitz`): it is a self-contained wheel with no system dependency
(no poppler), which is what lets it be vendored into the air-gapped image. The
import is lazy so the API process — which imports this module's `looks_like_pdf`
on the ingest path but never renders — does not pay for the native library, and
a worker image missing the wheel fails loudly at render time rather than at
import.
"""
from __future__ import annotations

from pathlib import Path

# A PDF always begins with "%PDF-" (optionally after a few bytes of leading
# whitespace some tools prepend). The magic number is trusted over the file
# name: a sheet uploaded as ".pdf" that is really a TIFF is read as a TIFF, and
# a PDF saved under the wrong extension is still rendered.
_PDF_MAGIC = b"%PDF-"


class PdfRenderError(RuntimeError):
    """The PDF could not be rasterised — empty, encrypted, or corrupt."""


def looks_like_pdf(data: bytes | None, filename: str | None = None) -> bool:
    """Whether these bytes are a PDF.

    By content first (the magic number in the first 1 KiB, to allow for the
    leading whitespace some writers emit), and by extension only as a fallback
    for callers that have a name but not yet the bytes.
    """
    if data:
        head = data[:1024]
        return _PDF_MAGIC in head[:8] or head.lstrip()[:5] == _PDF_MAGIC
    if filename:
        return Path(filename).suffix.lower() == ".pdf"
    return False


def source_format(data: bytes | None, filename: str | None = None) -> str:
    """The stored `source_format` for a sheet: "pdf" or "image"."""
    return "pdf" if looks_like_pdf(data, filename) else "image"


def render_first_page_png(data: bytes, dpi: int = 300) -> bytes:
    """Rasterise the first page of a PDF to PNG bytes at `dpi`.

    Raises `PdfRenderError` for an empty, pageless, or unreadable PDF so the
    worker can set the sheet aside with a clear reason instead of failing on an
    image it never produced.
    """
    try:
        import fitz  # PyMuPDF; the module is named `fitz` even in recent releases
    except ImportError as exc:  # pragma: no cover - a build-time packaging fault
        raise PdfRenderError(
            "PyMuPDF (pymupdf) is not installed in this image; a PDF cannot be "
            "rendered. Rebuild the worker image with the dependency vendored."
        ) from exc

    if not data:
        raise PdfRenderError("the PDF is empty")

    try:
        document = fitz.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise PdfRenderError(f"could not open the PDF: {exc}") from exc

    try:
        if document.page_count == 0:
            raise PdfRenderError("the PDF has no pages")
        page = document.load_page(0)
        # 72 is the PDF's own unit; the matrix scales it to the requested dpi.
        zoom = max(1.0, dpi) / 72.0
        pixmap = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        return pixmap.tobytes("png")
    except PdfRenderError:
        raise
    except Exception as exc:
        raise PdfRenderError(f"could not render the first page: {exc}") from exc
    finally:
        document.close()
