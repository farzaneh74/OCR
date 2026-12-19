"""Putting an item number into the format the archive stores it in.

Two schemes share this one field — the dot-separated `[UU].[L].NN.[S]` most of
the archive uses, and the Kobe Steel `[AAA-]XXNN[A]` — and for a long time
nothing in code reshaped either of them. That cost more than the caution saved:

  * "02V02" was stored exactly so and flagged off-format forever, when the dots
    it is missing are the one thing about it that is not in doubt; and
  * "2V02" fell THROUGH the item format into the equipment repair, whose
    positional rules coerced its leading digit into a letter, and the archive
    gained a "ZV02" that was never on any sheet — with nothing said about it.

So the two tests that matter most here are the ordering ones: a value starting
with a digit must never reach the equipment repair, and a value that is already
an equipment code must never be re-punctuated with dots. Everything else follows
from those.
"""
from __future__ import annotations

import pytest

from app.pipeline.core import (
    normalize_item_number,
    normalize_item_numbers,
    repair_item_numbers,
)
from app.pipeline.warnings import WarningCode as C

pytestmark = pytest.mark.unit


# ─── The dots go in ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("raw, expected", [
    ("02V02", "02.V.02"),       # the reported failure
    ("02v02", "02.V.02"),       # letters come out uppercase, as the prompt asks
    ("02M02A", "02.M.02.A"),
    ("01IN01", "01.IN.01"),     # a two-letter run is still one group
    ("M02", "M.02"),            # the leading unit code is optional
    ("02-M-02", "02.M.02"),     # every separator is a group boundary...
    ("02 M 02", "02.M.02"),
    ("02/M/02", "02.M.02"),
    ("  02M02  ", "02.M.02"),
])
def test_a_dot_less_item_number_is_grouped(raw, expected):
    value, status, _ = normalize_item_number(raw)

    assert (value, status) == (expected, "repaired")


def test_the_repair_invents_no_character():
    """The output is the input with its separators moved, always. A repair that
    can add a glyph can add a wrong one, and nothing downstream could tell."""
    for raw in ("02V02", "01IN01", "02M02A", "02-M-02"):
        value, _, _ = normalize_item_number(raw)
        assert [c for c in value if c != "."] == [c for c in raw.strip().upper()
                                                  if c.isalnum()]


# ─── ...and stay out where they already are ──────────────────────────────────

@pytest.mark.parametrize("value", ["02.M.02", "14.P.03.A", "02.IN.01"])
def test_a_value_already_in_the_item_format_is_left_alone(value):
    assert normalize_item_number(value) == (value, "ok", [])


def test_an_ambiguous_tail_is_left_exactly_as_the_model_wrote_it():
    """"02.M.0212" could be [02][M][02][12] or [02][M][0212], and only the sheet
    knows which. A value that has already said where its groups end does not get
    a second opinion."""
    assert normalize_item_number("02.M.0212")[0] == "02.M.0212"


def test_an_unsplittable_run_is_refused_rather_than_guessed():
    value, status, _ = normalize_item_number("02M0212")

    assert (value, status) == ("02M0212", "invalid")


# ─── The ordering guard: the two schemes cannot eat each other ───────────────

def test_a_short_value_starting_with_a_digit_never_reaches_the_equipment_repair():
    """The regression. "2V02" fits the equipment BODY shape, so the repair used
    to coerce its "2" to a "Z" and store "ZV02" as if it were correct."""
    value, status, _ = normalize_item_number("2V02")

    assert (value, status) == ("2.V.02", "repaired")


@pytest.mark.parametrize("value", ["AB12", "AB12C", "KS-AB12", "KS-AB12C"])
def test_a_canonical_equipment_code_is_never_re_punctuated(value):
    assert normalize_item_number(value) == (value, "ok", [])


@pytest.mark.parametrize("raw, expected", [
    ("KSAB12", "KS-AB12"),      # the dash the sheet ran together
    ("AB1Z", "AB12"),           # a digit position, read as a letter
    ("ab12c", "AB12C"),
])
def test_an_equipment_code_is_still_repaired_as_an_equipment_code(raw, expected):
    assert normalize_item_number(raw)[0] == expected


# ─── What it refuses ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("value", [
    "HX-1204/B",        # a real code from this archive, in neither scheme
    "07",               # one group is not an item number
    "NOTES",
    "SOMETHING ODD",
    "AB123456",
])
def test_a_value_neither_scheme_fits_comes_back_exactly_as_given(value):
    """Kept, not dropped. A missing item number is recoverable by re-reading the
    sheet; a deleted one is not, because nothing records it was ever there."""
    result, status, _ = normalize_item_number(value)

    assert (result, status) == (value, "invalid")


def test_nothing_is_read_as_nothing():
    assert normalize_item_number("")[1] == "invalid"
    assert normalize_item_number(None)[1] == "invalid"


# ─── The list ────────────────────────────────────────────────────────────────

def test_the_list_reports_every_change_it_made():
    items, repairs = normalize_item_numbers(["02V02", "02.M.02", "KSAB12"])

    assert items == ["02.V.02", "02.M.02", "KS-AB12"]
    assert repairs == ["02V02 -> 02.V.02", "KSAB12 -> KS-AB12"]


def test_a_change_is_reported_by_comparison_not_by_verdict():
    """`normalize_equipment_id` calls "KSAB12" -> "KS-AB12" an "ok", because it
    coerced no character. True of the repair, false of the value: the archive
    holds a different string than the sheet showed."""
    _, repairs = normalize_item_numbers(["KSAB12"])

    assert repairs == ["KSAB12 -> KS-AB12"]


def test_two_spellings_that_repair_to_one_item_are_stored_once():
    items, _ = normalize_item_numbers(["02V02", "02.V.02"])

    assert items == ["02.V.02"]


# ─── Through the pass that actually runs it ──────────────────────────────────

def test_the_repair_covers_both_lists_and_warns_once():
    """Items recovered by the final correction pass are merged into
    `text_structured`, not into the title block. Repairing only the title block
    is how they used to reach the archive unrepaired."""
    title_block = {"item_number": ["02V02"]}
    text = {"item_number": ["02V02", "01IN01"]}

    [warning] = repair_item_numbers(title_block, text)

    assert title_block["item_number"] == ["02.V.02"]
    assert text["item_number"] == ["02.V.02", "01.IN.01"]
    assert warning["code"] == C.ITEM_NUMBER_REPAIRED
    # Hidden now (warnings.xlsx «حذف»): the repair is still made and logged.
    assert warning["severity"] == "info"
    assert warning["params"]["repairs"] == ["02V02 -> 02.V.02", "01IN01 -> 01.IN.01"]


def test_a_sheet_that_needed_nothing_is_not_warned_about():
    assert repair_item_numbers({"item_number": ["02.M.02", "AB12"]}, {}) == []


def test_a_missing_list_is_not_invented():
    title_block = {}

    assert repair_item_numbers(title_block, {}) == []
    assert "item_number" not in title_block
