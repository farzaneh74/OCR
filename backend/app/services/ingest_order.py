"""The order an Excel list is handed to the pipeline in.

The pipeline queue is first-in, first-out, so the order files are queued in is
the order they are read. A list is usually sorted by folder and then by name -
all the PDFs, then all the TIFFs - which scatters the versions of one drawing
across the whole run: in a 30,000-row list the PDF of a sheet and its TIFF
copies are commonly 10,000 rows apart. «اسناد بازنگری نهایی» shows a drawing
with every revision it has, so a drawing is complete there only once its last
version has been read - near the end of the import, for almost every drawing.

`group_versions` reorders the list so every file of one drawing is queued back
to back, and inside a drawing every version of one sheet. A drawing then
completes a few minutes after its first file is reached, not hours later.

What it never does:

  * drop or add an entry - the result is a permutation of the input;
  * reorder drawings among themselves - drawings keep the order the list
    first names them in, so a list sorted by urgency is still read most urgent
    first;
  * reorder versions of one sheet among themselves - they keep list order;
  * decide anything about filing. The drawing number is read from the FILE
    NAME here only to decide what to queue next to what. Where a sheet is filed
    is still decided by its title block (`app/services/documents.py`). A name
    that carries no standard number keeps its own place in the list.
"""
from __future__ import annotations

import re
from pathlib import PurePosixPath, PureWindowsPath

from app.pipeline.core import drawing_number_in_filename

# "FSS340525KPE833001 - Copy (4).tif" -> the sheet is the digits that follow the
# drawing number, after an optional "SH" ("340510E1G046-Sh87.pdf").
_SHEET_RE = re.compile(r"^(?:SH)?(\d{1,4})")

# Extensions stripped from a name before reading it, so "X.TIF.tif" reads as X.
_EXTENSIONS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp", ".pdf"}


def _name(entry: str) -> str:
    """The file name of an entry written either way round."""
    return PureWindowsPath(PurePosixPath(entry).name).name


def version_key(entry: str) -> tuple[str, str] | None:
    """(drawing number, sheet) a file name spells, or None when it spells none.

    The sheet is "" when the name carries none after the number."""
    name = _name(entry)
    core = drawing_number_in_filename(name)
    if not core:
        return None
    stem = name
    while (suffix := PurePosixPath(stem).suffix) and suffix.lower() in _EXTENSIONS:
        stem = stem[: -len(suffix)]
    flat = re.sub(r"[^A-Z0-9]", "", stem.upper())
    at = flat.find(core)
    rest = flat[at + len(core):] if at >= 0 else ""
    match = _SHEET_RE.match(rest)
    return core, (match.group(1).lstrip("0") or "0") if match else ""


def _sheet_order(sheet: str) -> tuple[int, int]:
    # No sheet first, then sheets in numeric order: "2" before "10".
    return (0, 0) if not sheet else (1, int(sheet))


def group_versions(entries: list[str]) -> list[str]:
    """`entries` reordered so each drawing's files are consecutive.

    Drawings come in the order the list first names them; inside a drawing,
    sheets in numeric order, and the versions of one sheet in list order.
    """
    groups: dict[object, list[tuple[tuple[int, int], int, str]]] = {}
    for index, entry in enumerate(entries):
        key = version_key(entry)
        # A name with no standard number is its own group, at its own place.
        group = key[0] if key else ("unnumbered", index)
        sheet = _sheet_order(key[1]) if key else (0, 0)
        groups.setdefault(group, []).append((sheet, index, entry))
    ordered: list[str] = []
    for members in groups.values():          # insertion order = first appearance
        ordered.extend(entry for _, _, entry in sorted(members))
    return ordered
