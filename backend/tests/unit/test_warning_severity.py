"""Which card a note about a sheet lands on, and who sees it.

The archive divides a sheet's notes by warnings.xlsx (column «دسته بندی سند»):

  NEEDS_REVIEW  نیازمند بررسی — a key field (drawing number, item number,
                description, revision) is in question, or the file name names a
                different drawing than the title block.
  HAS_WARNING   هشداردارها — a non-key field (references, revision list, BOM)
                is in question.
  LOG_ONLY      لاگ/حذف — the repair still happens and is still logged, but it
                raises no user-facing warning and counts toward no card.

The line matters in both directions. A pipeline detail that leaks into the
warnings puts every sheet with a flaky OCR call into a review queue, and the
queue stops meaning anything. A content change filed as hidden is a model
rewriting the archive with nobody asked to look.
"""
from __future__ import annotations

import pytest

from app.pipeline import warnings as w
from app.pipeline.warnings import WarningCode as C

pytestmark = pytest.mark.unit


# نیازمند بررسی — a key field is in question (or the file name disagrees).
NEEDS_REVIEW = {
    C.KEY_FIELD_MISSING, C.CONFLICTING_TITLE_BLOCKS, C.DRAWING_NUMBER_OFF_STANDARD,
    C.REVISION_CONFLICT, C.TITLE_RECOVERED_FROM_BODY, C.REFINE_REVISION_FILLED,
    C.FILENAME_MISMATCH,
}
# هشداردارها — a non-key field is in question.
HAS_WARNING = {
    C.REFINE_REFERENCES_CORRECTED, C.REFINE_BOM_CORRECTED,
    C.REFINE_REVISION_LIST_CORRECTED, C.ITEM_NUMBER_OFF_FORMAT,
    C.REFERENCE_INVALID,
}


def all_codes() -> set[str]:
    return {v for k, v in vars(C).items() if k.isupper()}


# ─── The split itself ────────────────────────────────────────────────────────

def test_the_two_cards_are_exactly_these_codes():
    """A guard, not a restatement: a code added later lands on a card or stays
    hidden, and this is where that decision gets looked at."""
    assert {c for c in all_codes() if w.category_of(c) == w.NEEDS_REVIEW} == NEEDS_REVIEW
    assert {c for c in all_codes() if w.category_of(c) == w.HAS_WARNING} == HAS_WARNING


@pytest.mark.parametrize("code", sorted(all_codes() - NEEDS_REVIEW - HAS_WARNING))
def test_everything_else_is_hidden(code):
    """The «حذف» and «لاگ» rows, every old info note, and any unplaced code."""
    assert w.category_of(code) == w.LOG_ONLY


def test_item_number_off_format_files_under_has_warning_despite_being_a_key_field():
    """The sheet wins over the general key-field rule: warnings.xlsx puts this
    one in هشداردارها, and the xlsx is the authority."""
    assert w.category_of(C.ITEM_NUMBER_OFF_FORMAT) == w.HAS_WARNING


# ─── Severity is derived from the card ─────────────────────────────────────────

@pytest.mark.parametrize("code", sorted(NEEDS_REVIEW | HAS_WARNING))
def test_a_carded_code_is_a_warning(code):
    assert w.severity_of(code) == w.WARNING


@pytest.mark.parametrize("code", [
    C.TITLE_BLOCK_VLM_FALLBACK, C.TEXT_REGION_VLM_FALLBACK,
    C.NEIGHBOUR_REGION_OCR_FAILED, C.TEXT_REGION_OCR_FAILED,
    C.TEXT_STRUCTURING_FAILED, C.REFINE_FAILED, C.TITLE_BLOCK_OCR_FAILED,
    C.SIDEWAYS_TEXT_READ, C.REFINE_TEXTS_CORRECTED,
    # «حذف» rows: the repair happens and is logged, but raises no warning.
    C.ITEM_NUMBER_REPAIRED, C.CONTRACTOR_CANONICALIZED, C.TITLE_BLOCK_INVALID,
    C.REVISION_LIST_CODE_INVALID, C.TITLE_BLOCK_FIELDS_ILLEGIBLE,
    C.REFINE_ITEMS_ADDED, C.LEGACY,
])
def test_a_hidden_code_is_info(code):
    assert w.severity_of(code) == w.INFO
    assert w.category_of(code) == w.LOG_ONLY


def test_an_unknown_code_is_hidden():
    """A code nobody has placed is not shown until it is given a card on
    purpose — the opposite of the old "show everything unknown" rule."""
    assert w.category_of("something_new") == w.LOG_ONLY
    assert w.severity_of("something_new") == w.INFO


# ─── Shape ───────────────────────────────────────────────────────────────────

def test_a_new_warning_is_open_and_carries_its_severity():
    made = w.make_warning(C.REFINE_REVISION_FILLED, "filled", revision="B")

    assert made["code"] == C.REFINE_REVISION_FILLED
    assert made["severity"] == w.WARNING
    assert made["status"] == w.OPEN
    assert made["message"] == "filled"
    assert made["params"] == {"revision": "B"}
    assert made["id"]


def test_two_warnings_never_share_an_id():
    ids = {w.make_warning(C.REFERENCE_INVALID, "x")["id"] for _ in range(200)}
    assert len(ids) == 200


# ─── Counting ────────────────────────────────────────────────────────────────

def test_the_badge_counts_open_carded_warnings_only():
    review = w.make_warning(C.DRAWING_NUMBER_OFF_STANDARD, "a")   # needs review, open
    other = w.make_warning(C.REFERENCE_INVALID, "b")             # has warning, open
    hidden = w.make_warning(C.ITEM_NUMBER_REPAIRED, "c")         # hidden
    reviewed = {**w.make_warning(C.FILENAME_MISMATCH, "d"), "status": w.CONFIRMED}

    assert w.open_count([review, other, hidden, reviewed]) == 2


def test_a_sheet_with_only_hidden_notes_needs_no_review():
    assert w.open_count([w.make_warning(C.TITLE_BLOCK_VLM_FALLBACK, "x"),
                         w.make_warning(C.ITEM_NUMBER_REPAIRED, "y")]) == 0


def test_nothing_counts_as_nothing():
    assert w.open_count(None) == 0
    assert w.open_count([]) == 0


# ─── The card a sheet lands on ─────────────────────────────────────────────────

def test_needs_review_wins_over_has_warning():
    both = [w.make_warning(C.REFERENCE_INVALID, "a"),
            w.make_warning(C.DRAWING_NUMBER_OFF_STANDARD, "b")]

    assert w.attention_category(both) == w.NEEDS_REVIEW
    assert w.open_categories(both) == {w.NEEDS_REVIEW, w.HAS_WARNING}


def test_only_a_non_key_field_lands_on_has_warning():
    assert w.attention_category([w.make_warning(C.REFERENCE_INVALID, "a")]) == w.HAS_WARNING


def test_a_settled_or_hidden_sheet_is_on_no_card():
    assert w.attention_category(None) is None
    assert w.attention_category([w.make_warning(C.ITEM_NUMBER_REPAIRED, "x")]) is None
    assert w.attention_category(
        [{**w.make_warning(C.REFERENCE_INVALID, "a"), "status": w.CONFIRMED}]) is None


def test_the_registry_overrides_a_stored_severity():
    """Moving a code between cards has to take effect on sheets already in the
    archive, not only on the next ones processed."""
    stored = {**w.make_warning(C.TITLE_BLOCK_INVALID, "x"), "severity": w.WARNING}

    [normalised] = w.normalize_warnings([stored])

    assert normalised["severity"] == w.INFO
    assert w.open_count([stored]) == 0


def test_visible_warnings_drops_the_hidden_ones_for_everyone():
    notes = [w.make_warning(C.DRAWING_NUMBER_OFF_STANDARD, "a"),
             w.make_warning(C.REFINE_FAILED, "b"),
             w.make_warning(C.ITEM_NUMBER_REPAIRED, "c")]

    for include_info in (True, False):
        shown = [n["code"] for n in w.visible_warnings(notes, include_info=include_info)]
        assert shown == [C.DRAWING_NUMBER_OFF_STANDARD]


# ─── Old warnings, stored as plain strings ───────────────────────────────────
# Every template core.py wrote before warnings had codes, verbatim. The mapping
# to a code is unchanged; only which card (if any) the code shows on has moved.

LEGACY = [
    ("neighbour region above OCR failed: timeout", C.NEIGHBOUR_REGION_OCR_FAILED),
    ("title block was read by the VLM fallback after OCR failed: 500", C.TITLE_BLOCK_VLM_FALLBACK),
    ("text region #2 OCR failed: empty output", C.TEXT_REGION_OCR_FAILED),
    ("text region #0 was read by the VLM fallback after OCR failed: x", C.TEXT_REGION_VLM_FALLBACK),
    ("text structuring failed after 3 attempts, so the bill of material, revision "
     "list and references of this sheet are missing: boom", C.TEXT_STRUCTURING_FAILED),
    ("title block still invalid after 3 attempts: ['\"size\" was ...']", C.TITLE_BLOCK_INVALID),
    ("the title block carried no usable title ('TITLE'), so the title was read from "
     "the sheet body instead: 'GENERAL ARRANGEMENT'", C.TITLE_RECOVERED_FROM_BODY),
    ("the title block carried no usable title ('') and none could be read from the "
     "sheet body after 3 attempts", C.TITLE_MISSING),
    ("the sheet listed itself among its own references (34-04-01-M-U4-501); the row "
     "was removed", C.SELF_REFERENCE_REMOVED),
    ("the revision box was empty, so the revision was taken from the revision table "
     "instead: 'B'", C.REVISION_FROM_REVISION_TABLE),
    ("the revision box was empty, so the revision was read from the revision table: 'B'",
     C.REFINE_REVISION_FILLED),
    ("item number(s) in neither the dot format nor [A-AAA-]XXNN[A], kept as read: 02",
     C.ITEM_NUMBER_OFF_FORMAT),
    ("the extraction could not be refined after 3 attempt(s) (boom); the sheet is as "
     "first extracted", C.REFINE_FAILED),
]


@pytest.mark.parametrize("message, code", LEGACY, ids=[c for _, c in LEGACY])
def test_every_old_template_is_classified(message, code):
    assert w.classify_legacy(message) == code


def test_the_two_revision_fills_are_told_apart():
    """They differ by a few words, and only one earns a card."""
    rule = w.classify_legacy("the revision box was empty, so the revision was taken "
                             "from the revision table instead: 'B'")
    model = w.classify_legacy("the revision box was empty, so the revision was read "
                              "from the revision table: 'B'")

    assert w.category_of(rule) == w.LOG_ONLY
    assert w.category_of(model) == w.NEEDS_REVIEW


def test_an_unrecognised_old_string_is_now_hidden():
    """warnings.xlsx files the «legacy» catch-all under «حذف»."""
    assert w.classify_legacy("something nobody wrote a pattern for") == C.LEGACY
    assert w.category_of(C.LEGACY) == w.LOG_ONLY


def test_old_strings_are_normalised_with_a_stable_id():
    """The panel reviews by id. An old row that has not been migrated yet must
    give the same id on every read, or a review could never find its warning."""
    stored = ["the drawing number 34X does not follow the numbering standard",
              "text region #1 OCR failed: x"]

    first = w.normalize_warnings(stored)
    second = w.normalize_warnings(stored)

    assert [x["id"] for x in first] == [x["id"] for x in second]
    assert len({x["id"] for x in first}) == 2
    assert all(x["status"] == w.OPEN for x in first)


def test_a_malformed_entry_is_skipped_not_fatal():
    assert w.normalize_warnings([None, 3, "text region #1 OCR failed: x"])[0]["code"] == \
        C.TEXT_REGION_OCR_FAILED
