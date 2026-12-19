"""Three corrections code can make exactly, so it makes them.

Each of these could have been asked of the model instead. None of them should
be: a deterministic fix is cheaper than a prompt, it cannot regress between
runs, and it leaves the model a cleaner input to work on. The model still gets
a second look afterwards — that is the point of the final pass — but it starts
from a list these rules have already tidied.
"""
from __future__ import annotations

import pytest

from app.pipeline.core import (
    EQUIPMENT_HUMAN_FORMAT,
    drop_self_references,
    item_number_conforms,
    normalize_equipment_id,
    revision_rank,
)

pytestmark = pytest.mark.unit


# ─── A sheet cannot reference itself ─────────────────────────────────────────

def reference(number: str) -> dict:
    return {"drawing_number": number, "drawing_number_raw": number,
            "description": "x"}


def test_a_sheet_listing_itself_has_the_row_removed():
    """Seen in real output. Left in place it becomes a self-loop in the graph:
    the statement MERGEs the reference target, which resolves to this very
    document, so the sheet ends up pointing at nothing but itself."""
    rows = [reference("34-04-01-M-U4-501"), reference("34-04-01-M-U4-502")]

    kept, removed = drop_self_references(rows, "34-04-01-M-U4-501")

    assert [r["drawing_number"] for r in kept] == ["34-04-01-M-U4-502"]
    assert removed == ["34-04-01-M-U4-501"]


def test_punctuation_does_not_hide_a_self_reference():
    """The comparison is on alphanumerics, because the same drawing is written
    several ways and a row that escapes on a missing dash is not caught at all."""
    rows = [reference("340401MU4501"), reference("34.04.01.M.U4.501")]

    kept, removed = drop_self_references(rows, "34-04-01-M-U4-501")

    assert kept == []
    assert len(removed) == 2


def test_the_core_number_is_matched_too():
    """A sheet's own core, without its sheet number, is still itself."""
    rows = [reference("34-04-01-M-U4-501")]

    kept, _ = drop_self_references(
        rows, "34-04-01-M-U4-501-003", core_number="34-04-01-M-U4-501")

    assert kept == []


def test_an_unrelated_reference_is_untouched():
    rows = [reference("34-04-01-M-U4-900")]

    kept, removed = drop_self_references(rows, "34-04-01-M-U4-501")

    assert kept == rows
    assert removed == []


def test_a_malformed_row_does_not_crash_the_filter():
    """The reference list is model output; it is not guaranteed to be rows."""
    kept, _ = drop_self_references(
        ["not a dict", {"drawing_number": None}], "34-04-01-M-U4-501")

    assert len(kept) == 2


# ─── Item numbers: kept either way, but warned about ─────────────────────────

@pytest.mark.parametrize("value", [
    "02.M.02", "14.P.03.A", "02.M.02.12",     # the dot format
    "AB12", "AB12C", "K-AB12", "KS-AB12", "KSA-AB12C",   # equipment, 0-3 prefix
])
def test_a_value_in_either_format_is_conforming(value):
    assert item_number_conforms(value) is True


@pytest.mark.parametrize("value", [
    "02",          # a bare number carries no group at all
    "NOTES",       # a word
    "AB123456",    # too long for the equipment shape
    "",
])
def test_a_value_in_neither_format_is_flagged(value):
    """Flagged, not dropped. A missing item number is recoverable by re-reading
    the sheet; a silently deleted one is not, because nothing records that
    anything was there."""
    assert item_number_conforms(value) is False


def test_the_warning_names_the_format_it_expected():
    """So the message is actionable rather than just disapproving."""
    assert EQUIPMENT_HUMAN_FORMAT == "[A-AAA-]XXNN[A]"


# ─── The equipment prefix is 0 to 3 letters ──────────────────────────────────

@pytest.mark.parametrize("raw, expected", [
    ("AB12", "AB12"),              # no prefix
    ("K-AB12", "K-AB12"),          # one
    ("KS-AB12", "KS-AB12"),        # two
    ("KSA-AB12", "KSA-AB12"),      # three
    ("KSA-AB12C", "KSA-AB12C"),    # three, with the trailing letter
])
def test_every_prefix_length_is_accepted(raw, expected):
    """«۰ تا ۳ حرف» — not "nothing or three". One and two are real."""
    assert normalize_equipment_id(raw)[:2] == (expected, "ok")


@pytest.mark.parametrize("raw, expected", [
    ("KAB12", "K-AB12"),
    ("KSAB12", "KS-AB12"),
    ("KSAAB12C", "KSA-AB12C"),
])
def test_a_prefix_run_together_with_the_body_is_split(raw, expected):
    """The dash is not always printed. The body is always 4-5 characters of a
    known shape, so whatever precedes it is the prefix."""
    assert normalize_equipment_id(raw)[0] == expected


# ─── A missing revision comes off the revision table ─────────────────────────

def test_the_latest_revision_code_is_the_highest_ranked():
    """The fill is deterministic because the ordering already is: `revision_rank`
    is what the archive uses everywhere else, so "the latest row" is not a
    judgement call and does not need a model."""
    codes = ["A", "C", "B"]

    assert max(codes, key=revision_rank) == "C"


def test_a_two_character_code_outranks_its_own_letter():
    """A2 is a re-issue of A, so it is later than A and earlier than B."""
    assert revision_rank("A2") > revision_rank("A")
    assert revision_rank("A2") < revision_rank("B")


def test_digits_sort_below_letters():
    """The archive's own order: "" < 0-9 < A < A0-A9 < B ..."""
    assert revision_rank("3") < revision_rank("A")
