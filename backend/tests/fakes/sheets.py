"""Synthetic drawing sheets — PNG bytes, generated, never checked in.

The pipeline, the ingest path and the storage layer all move *sheet images*
around, and most of what they do to one (hash it, store it, decode it, crop it,
downscale it, base64 it for the models) needs a real, decodable PNG rather than
a placeholder. Committing a folder of scans instead would mean shipping client
drawings inside the repository, so the sheets are drawn here.

Determinism comes for free: Pillow writes no timestamp chunk, the geometry is
computed from the requested size, and the only font used is Pillow's bundled
default — a system font would render differently on the CI image than on a
developer laptop and change every byte of the file.
"""
from __future__ import annotations

from io import BytesIO

from PIL import Image, ImageDraw, ImageFont

# The default canvas is a scaled-down A0-ish landscape sheet: big enough that
# the title block, the neighbour bands and the text regions are all distinct
# areas, small enough that a test suite can generate hundreds of them.
_DEFAULT_WIDTH = 1600
_DEFAULT_HEIGHT = 1131

# Matches tests.fakes.models.DEFAULT_BOXES["title_block"] — the drawn block and
# the canned detection have to describe the same rectangle, or a test that
# crops the "title block" gets empty paper.
_TITLE_BLOCK = (0.700, 0.780, 0.985, 0.970)

_INK = (17, 17, 17)
_PAPER = (255, 255, 255)
_FAINT = (120, 120, 120)


def _font() -> ImageFont.ImageFont:
    # load_default() ships inside Pillow, so it renders identically wherever the
    # suite runs. It is a small bitmap font; the text is unreadable to a human
    # at sheet scale, which is fine — nothing here is meant to be OCR'd for
    # real, only to make the sheet look and behave like an image of a drawing.
    return ImageFont.load_default()


def synthetic_sheet(number: str = "34-04-01-M-U4-501", *,
                    width: int = _DEFAULT_WIDTH,
                    height: int = _DEFAULT_HEIGHT) -> bytes:
    """PNG bytes of a synthetic drawing sheet with a title block. Deterministic.

    The layout mirrors a real sheet closely enough for the geometry-driven parts
    of the pipeline to behave: a border, drawing content in the upper-left, and
    a title block in the bottom-right corner where `detect_rotation()` expects
    to find one.
    """
    image = Image.new("RGB", (int(width), int(height)), _PAPER)
    draw = ImageDraw.Draw(image)
    font = _font()

    w, h = image.size
    margin = max(4, int(min(w, h) * 0.02))

    # ---- sheet border ----
    draw.rectangle([margin, margin, w - margin - 1, h - margin - 1],
                   outline=_INK, width=max(1, int(min(w, h) * 0.004)))

    # ---- "drawing content": deterministic geometry, not noise ----
    # Something has to occupy the body of the sheet, otherwise a downscale or a
    # crop of the upper-left region produces a uniform white block that no
    # image-diffing assertion can tell from any other sheet.
    body_w = int(w * 0.55)
    body_h = int(h * 0.55)
    step = max(8, body_w // 24)
    for i, x in enumerate(range(margin * 2, body_w, step)):
        draw.line([(x, margin * 2), (margin * 2 + body_h - (x - margin * 2), body_h)],
                  fill=_FAINT if i % 2 else _INK, width=1)
    draw.rectangle([int(w * 0.48), int(h * 0.10), int(w * 0.94), int(h * 0.45)],
                   outline=_INK, width=2)
    # ASCII only, everywhere text is DRAWN: Pillow's bundled font has no Persian
    # glyphs and does no bidi shaping, so Persian would render as empty boxes
    # and make the sheet look broken for no benefit. The Persian belongs in the
    # OCR fakes, which return text rather than draw it.
    draw.text((int(w * 0.49), int(h * 0.11)), "GENERAL NOTES", fill=_INK, font=font)

    # ---- title block ----
    x1, y1, x2, y2 = (int(v * s) for v, s in
                      zip(_TITLE_BLOCK, (w, h, w, h)))
    draw.rectangle([x1, y1, x2 - 1, y2 - 1], outline=_INK, width=3, fill=_PAPER)

    rows = 5
    row_h = (y2 - y1) // rows
    for r in range(1, rows):
        draw.line([(x1, y1 + r * row_h), (x2 - 1, y1 + r * row_h)],
                  fill=_INK, width=1)

    lines = [
        "MOBARAKEH STEEL COMPANY",
        f"DWG. NO.: {number}",
        "REV: A2   SIZE: A1   SCALE: 1:50",
        "COOLING WATER PIPING LAYOUT, UNIT 4",
        "CONTRACTOR: italianpiantic",
    ]
    pad = max(2, row_h // 6)
    for r, line in enumerate(lines):
        draw.text((x1 + pad * 2, y1 + r * row_h + pad), line, fill=_INK, font=font)

    # ---- item-number strip, just OUTSIDE the block ----
    # The pipeline crops geometric "neighbour bands" above and left of the title
    # block precisely because item numbers are printed there. An empty band
    # would exercise the cropping but never the reason it exists.
    draw.text((x1 + pad * 2, max(0, y1 - row_h)), "ITEM NO: 02.M.02",
              fill=_INK, font=font)

    return _to_png(image)


def blank_png(width: int = 8, height: int = 8) -> bytes:
    """A minimal valid PNG. For paths that only need *a* decodable image —
    duplicate detection, upload plumbing, storage round-trips — where drawing a
    full sheet would be hundreds of times slower for no gain."""
    return _to_png(Image.new("RGB", (int(width), int(height)), _PAPER))


def _to_png(image: Image.Image) -> bytes:
    buffer = BytesIO()
    # Explicit compress_level: Pillow's default has changed between releases,
    # and byte-identical output across environments is the point of this module.
    image.save(buffer, format="PNG", compress_level=6)
    return buffer.getvalue()
