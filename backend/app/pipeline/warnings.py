"""What the pipeline says about a sheet, and who it says it to.

A sheet's notes used to be one flat list of English strings, shown to everyone
and counted into the "needs review" badge. Two very different things were in
that list:

  * the pipeline talking about itself — an OCR call that fell back to the VLM, a
    band that failed, a structuring pass that timed out. True, worth keeping,
    and meaningless to an operator: there is nothing on the sheet to check.
  * the sheet's CONTENT being questionable — a value the final model changed,
    or a value that still fails a rule the archive enforces. An operator can
    look at the scan and settle these.

The line between them is drawn narrowly on purpose. A WARNING is exactly one of:

  1. a change made to the sheet's CONTENT after extraction - by the final
     correction pass (stage 6c), or by a deterministic repair that rewrote a
     value into the shape the archive stores it in, or
  2. a rule-based check the final output still does not pass - including a
     secondary field that could not be read, which is a warning rather than a
     reason to reject the sheet: only the three key fields make a sheet dirty.

The one content change that is INFO is a spelling fix in the free text: a
notes block with "marks" spelled right is not something anybody signs off.

Clause 1 used to name only stage 6c, and the deterministic repairs were logged
and never shown. That was the wrong line: an operator cares that the stored
value differs from the one printed on the sheet, not which part of the pipeline
decided it should.

Everything else is INFO, shown to superadmins only. A warning stays open until
somebody reviews it; info is never reviewed, because there is nothing to decide.

A warning of the first kind carries `undo`: the operations that put the value
back the way it was before the change. That is what makes it rejectable - an
operator who looks at the scan and decides the model was wrong says so, and the
change is taken back. A rule-check warning changed nothing, so it has nothing
to undo and can only be confirmed or fixed by editing the sheet.

This module is pure: no database, no model calls. `core.py` builds warnings with
it and the API filters and counts them with it.
"""
from __future__ import annotations

import re
import uuid
from typing import Any, Iterable

INFO = "info"
WARNING = "warning"

# ── Document categories — the dashboard cards a warning puts a sheet in ────────
# Driven by warnings.xlsx (column «دسته بندی سند»), which is the authority for
# where each code belongs. A sheet's card is decided by its open warnings
# (NEEDS_REVIEW / HAS_WARNING) together with its pipeline status (set-aside and
# processing-error come from the status/reason, not from a warning).
#
#   NEEDS_REVIEW  نیازمند بررسی — a KEY field (drawing number, item number,
#                 description, revision) is in question, or the file name names a
#                 different drawing than the title block.
#   HAS_WARNING   هشداردارها — a non-key field (references, revision list, BOM)
#                 is in question.
#   LOG_ONLY      لاگ/حذف — never shown in the panel and never counted. The
#                 underlying repair still happens and is still written to the
#                 log; it just raises no user-facing warning.
NEEDS_REVIEW = "needs_review"
HAS_WARNING = "has_warning"
LOG_ONLY = "log"

OPEN = "open"
CONFIRMED = "confirmed"
CORRECTED = "corrected"
# The change the warning reports was taken back.
REJECTED = "rejected"
RESOLVED_STATUSES = (CONFIRMED, CORRECTED, REJECTED)


class WarningCode:
    # ── needs review: a key field could not be read ─────────────────────────
    # One to three of the four key fields (drawing number, item number,
    # description, revision) were not found on an otherwise-filed sheet. All
    # four missing sets the sheet aside instead (status, not a warning).
    KEY_FIELD_MISSING = "key_field_missing"

    # ── warning: the final correction pass changed something ────────────────
    REFINE_REFERENCES_CORRECTED = "refine_references_corrected"
    REFINE_ITEMS_ADDED = "refine_items_added"
    REFINE_BOM_CORRECTED = "refine_bom_corrected"
    REFINE_REVISION_LIST_CORRECTED = "refine_revision_list_corrected"
    # No longer written. The final pass used to fill an empty revision from the
    # revision table and an empty sheet number from the title line; the key
    # fields are now never filled from anywhere but the title block. Kept so the
    # warnings already stored on older sheets still render and can be reviewed.
    REFINE_REVISION_FILLED = "refine_revision_filled"
    REFINE_SHEET_NUMBER_FILLED = "refine_sheet_number_filled"

    # ── warning: a deterministic repair rewrote a value ─────────────────────
    ITEM_NUMBER_REPAIRED = "item_number_repaired"
    CONTRACTOR_CANONICALIZED = "contractor_canonicalized"

    # ── warning: a rule the final output still fails ────────────────────────
    TITLE_BLOCK_INVALID = "title_block_invalid"
    ITEM_NUMBER_OFF_FORMAT = "item_number_off_format"
    REFERENCE_INVALID = "reference_invalid"
    REVISION_LIST_CODE_INVALID = "revision_list_code_invalid"
    # A secondary title block field is printed but could not be read. Only the
    # three key fields make a sheet dirty; everything else is this.
    TITLE_BLOCK_FIELDS_ILLEGIBLE = "title_block_fields_illegible"
    # The detector found title blocks that do not overlap; the largest was read.
    CONFLICTING_TITLE_BLOCKS = "conflicting_title_blocks"
    # The original file name spells a drawing number the title block does not.
    FILENAME_MISMATCH = "filename_mismatch"
    # The sheet's own number does not follow the standard; it is filed in the
    # tree by its own groups, exactly as printed.
    DRAWING_NUMBER_OFF_STANDARD = "drawing_number_off_standard"
    # Another, different sheet already holds this revision of this drawing;
    # this one was filed as a document of its own beside it.
    REVISION_CONFLICT = "revision_conflict"

    # ── info: the pipeline describing its own run ───────────────────────────
    TITLE_BLOCK_VLM_FALLBACK = "title_block_vlm_fallback"
    TEXT_REGION_VLM_FALLBACK = "text_region_vlm_fallback"
    NEIGHBOUR_REGION_OCR_FAILED = "neighbour_region_ocr_failed"
    TEXT_REGION_OCR_FAILED = "text_region_ocr_failed"
    TEXT_STRUCTURING_FAILED = "text_structuring_failed"
    REFINE_FAILED = "refine_failed"
    TITLE_RECOVERED_FROM_BODY = "title_recovered_from_body"
    TITLE_MISSING = "title_missing"
    SELF_REFERENCE_REMOVED = "self_reference_removed"
    TITLE_BLOCK_OCR_FAILED = "title_block_ocr_failed"
    SIDEWAYS_TEXT_READ = "sideways_text_read"
    REFINE_TEXTS_CORRECTED = "refine_texts_corrected"
    # No longer written - see REFINE_REVISION_FILLED above.
    REVISION_FROM_REVISION_TABLE = "revision_from_revision_table"

    # A string from before this module existed that matches no known template.
    LEGACY = "legacy"


C = WarningCode

# The authority for where each code belongs, transcribed from warnings.xlsx
# (column «دسته بندی سند»). Everything NOT listed here is LOG_ONLY: the «حذف»
# and «لاگ» rows, every old info note, and any future code nobody has placed
# yet — all hidden from the panel until they are deliberately given a card.
#
# Note deliberately kept from the sheet: `item_number_off_format` is a question
# about the item number, a key field, yet the sheet files it under هشداردارها,
# not نیازمند بررسی. The sheet wins over the general "key field" rule.
CATEGORY: dict[str, str] = {
    # ── نیازمند بررسی — a key field is in question ───────────────────────────
    C.KEY_FIELD_MISSING: NEEDS_REVIEW,
    C.CONFLICTING_TITLE_BLOCKS: NEEDS_REVIEW,
    C.DRAWING_NUMBER_OFF_STANDARD: NEEDS_REVIEW,
    C.REVISION_CONFLICT: NEEDS_REVIEW,
    # A key field that did not come from the title block: a cover sheet's title,
    # read from the large lettering on its body. A person confirms it.
    C.TITLE_RECOVERED_FROM_BODY: NEEDS_REVIEW,
    C.REFINE_REVISION_FILLED: NEEDS_REVIEW,
    # The file name names a different drawing than the title block. The archive
    # is keyed by that number, so a disagreement about it is a key-field question
    # for a person to settle, not a quiet note.
    C.FILENAME_MISMATCH: NEEDS_REVIEW,

    # ── هشداردارها — a non-key field is in question ──────────────────────────
    C.REFINE_REFERENCES_CORRECTED: HAS_WARNING,
    C.REFINE_BOM_CORRECTED: HAS_WARNING,
    C.REFINE_REVISION_LIST_CORRECTED: HAS_WARNING,
    C.ITEM_NUMBER_OFF_FORMAT: HAS_WARNING,
    C.REFERENCE_INVALID: HAS_WARNING,
}


def category_of(code: str) -> str:
    """The card a code belongs to, per warnings.xlsx. Unlisted codes are hidden
    (LOG_ONLY): the «حذف»/«لاگ» rows, the old info notes, and anything new."""
    return CATEGORY.get(code, LOG_ONLY)


def severity_of(code: str) -> str:
    """Kept for everything that still reasons in two severities. A code that
    earns a card is a WARNING; a hidden one is INFO."""
    return INFO if category_of(code) == LOG_ONLY else WARNING


# ── Pipeline-status buckets — the two cards that are NOT about a warning ────────
# A sheet with no open warnings can still land on a card, through its status and
# dirty reason. These split what used to be one "rejected" pile into the two the
# panel now shows.
#
#   کنار گذاشته شده — the sheet could not be filed and a person must look.
#   خطا در پردازش   — the run itself failed; the scan is probably fine. Retry.
SET_ASIDE_REASONS = frozenset({
    "no_title_block",
    "title_block_unreadable",
    "no_drawing_number",
    "drawing_number_length",
    # PDF-specific: no engineering drawing on the first page («عدم وجود نقشه
    # مهندسی»), and a PDF that could not be rasterised at all.
    "pdf_no_drawing",
    "pdf_unreadable",
    # A file that is neither a PDF nor an image Pillow can decode.
    "file_unreadable",
    # legacy reasons still on sheets filed by older releases
    "title_block_ocr_failed",
    "conflicting_title_blocks",
})
PROCESSING_ERROR_REASONS = frozenset({
    "processing_error",
    "model_server_unavailable",
})


def make_warning(code: str, message: str, *, undo: list[dict] | None = None,
                 **params: Any) -> dict:
    """One note about a sheet. `message` is the English detail for the log and
    for superadmins; the panel renders its own text from `code` and `params`.
    `undo`, for a warning that reports a change, is how to take it back."""
    warning = {
        "id": uuid.uuid4().hex[:12],
        "code": code,
        "severity": severity_of(code),
        "message": message,
        "params": params,
        "status": OPEN,
    }
    if undo:
        warning["undo"] = undo
    return warning


def undo_set(target: str, key: str, before: Any, after: Any) -> dict:
    """Put `target[key]` back to `before` - but only while it still holds
    `after`, the value the change wrote. Once somebody has edited it since, a
    rejection would silently throw that edit away."""
    return {"op": "set", "target": target, "key": key, "before": before, "after": after}


# ─── Old warnings ────────────────────────────────────────────────────────────
# Every template core.py wrote before warnings had a code. Order matters where
# two share a prefix: the refine pass's revision fill and the rule-based one
# differ only in "taken from ... instead" versus "read from".
_LEGACY_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"^neighbour region .* OCR failed"), C.NEIGHBOUR_REGION_OCR_FAILED),
    (re.compile(r"^title block was read by the VLM fallback"), C.TITLE_BLOCK_VLM_FALLBACK),
    (re.compile(r"^text region #\d+ was read by the VLM fallback"), C.TEXT_REGION_VLM_FALLBACK),
    (re.compile(r"^text region #\d+ OCR failed"), C.TEXT_REGION_OCR_FAILED),
    (re.compile(r"^text structuring failed"), C.TEXT_STRUCTURING_FAILED),
    (re.compile(r"^title block still invalid"), C.TITLE_BLOCK_INVALID),
    (re.compile(r"^the title block carried no usable title .* and none could be read"),
     C.TITLE_MISSING),
    (re.compile(r"^the title block carried no usable title .* so the title was read"),
     C.TITLE_RECOVERED_FROM_BODY),
    (re.compile(r"^the sheet listed itself among its own references"), C.SELF_REFERENCE_REMOVED),
    (re.compile(r"^the revision box was empty, so the revision was taken from the revision table"),
     C.REVISION_FROM_REVISION_TABLE),
    (re.compile(r"^the revision box was empty, so the revision was read from the revision table"),
     C.REFINE_REVISION_FILLED),
    (re.compile(r"^item number\(s\) (recovered by the final pass )?in neither"),
     C.ITEM_NUMBER_OFF_FORMAT),
    (re.compile(r"^the extraction could not be refined"), C.REFINE_FAILED),
]


def classify_legacy(message: str) -> str:
    text = str(message or "").strip()
    for pattern, code in _LEGACY_PATTERNS:
        if pattern.search(text):
            return code
    return C.LEGACY


def _legacy_id(index: int, message: str) -> str:
    """Stable across reads, so an old warning can be reviewed by the id the
    panel was given even before the migration has rewritten the row."""
    return f"legacy{index}-{uuid.uuid5(uuid.NAMESPACE_OID, message).hex[:8]}"


def normalize_warnings(values: Iterable[Any] | None) -> list[dict]:
    """Coerce whatever is stored to the current shape.

    Accepts old plain strings as well as dicts, because a worker still running
    the previous release can write strings during a rolling deploy, and a
    database restored from before the migration holds nothing else.
    """
    out: list[dict] = []
    for index, value in enumerate(values or []):
        if isinstance(value, str):
            code = classify_legacy(value)
            out.append({
                "id": _legacy_id(index, value), "code": code,
                "severity": severity_of(code), "message": value,
                "params": {}, "status": OPEN,
            })
        elif isinstance(value, dict):
            warning = dict(value)
            code = str(warning.get("code") or C.LEGACY)
            warning["code"] = code
            # The registry is the authority, not the stored value: moving a code
            # between groups must take effect on sheets already in the archive.
            warning["severity"] = severity_of(code)
            warning.setdefault("id", _legacy_id(index, str(warning.get("message") or code)))
            warning.setdefault("message", "")
            warning["params"] = warning.get("params") or {}
            warning["status"] = warning.get("status") or OPEN
            out.append(warning)
    return out


def _open_user_warnings(values: Iterable[Any] | None) -> list[dict]:
    """Open warnings that earn a card — never the hidden (LOG_ONLY) ones."""
    return [w for w in normalize_warnings(values)
            if w["status"] == OPEN and category_of(w["code"]) != LOG_ONLY]


def open_count(values: Iterable[Any] | None) -> int:
    """The badge: how many open warnings a person still has to settle on this
    sheet. Hidden notes never count."""
    return len(_open_user_warnings(values))


def open_categories(values: Iterable[Any] | None) -> set[str]:
    """Which cards this sheet's open warnings put it on (needs_review and/or
    has_warning). Empty when nothing is open."""
    return {category_of(w["code"]) for w in _open_user_warnings(values)}


def attention_category(values: Iterable[Any] | None) -> str | None:
    """The one card the sheet counts under, needs-review winning over
    has-warning, or None when no warning is open. This is what the dashboard
    stores per revision so its card counts are a cheap GROUP BY rather than a
    scan of every sheet's warning list."""
    cats = open_categories(values)
    if NEEDS_REVIEW in cats:
        return NEEDS_REVIEW
    if HAS_WARNING in cats:
        return HAS_WARNING
    return None


def visible_warnings(values: Iterable[Any] | None, *, include_info: bool) -> list[dict]:
    """What the panel may show. `include_info` is kept for call sites that still
    pass it, but a hidden note is hidden from everyone now — the «لاگ»/«حذف»
    rows live in the system log, not the panel."""
    return [w for w in normalize_warnings(values)
            if category_of(w["code"]) != LOG_ONLY]
