"""The Kobe Steel equipment code, and the line between it and everything else.

`clean_item_numbers` deliberately applied no pattern at all for most of this
project's life, with a comment explaining why: the equipment format was unknown,
and any regex written on a guess would have silently mangled the values it could
not describe. The format is now known — a prefix of nought to three letters,
then `XXNN[A]` — so it is enforced and,
more usefully, repaired by position the way drawing numbers are.

That makes the guard the interesting half of this file. Repair that fires on the
wrong value is worse than no repair: it invents an item number that was never on
the sheet, and nothing downstream can tell the difference. So most of what is
tested here is what the repair REFUSES to touch.
"""
from __future__ import annotations

import pytest

from app.pipeline.core import (
    looks_like_equipment_id,
    normalize_equipment_id,
    repair_item_numbers,
    validate_title_block,
)

pytestmark = pytest.mark.unit


# ─── The format itself ───────────────────────────────────────────────────────

@pytest.mark.parametrize("raw, expected", [
    ("AB12", "AB12"),            # bare: two letters, two digits
    ("AB12C", "AB12C"),          # with the optional trailing letter
    ("KS-AB12", "KS-AB12"),      # with an optional prefix of one to three letters
    ("KS-AB12C", "KS-AB12C"),    # both optionals
])
def test_a_canonical_code_is_returned_unchanged(raw, expected):
    value, status, _ = normalize_equipment_id(raw)
    assert (value, status) == (expected, "ok")


@pytest.mark.parametrize("raw", ["KSAB12", "KS AB12", "ks-ab12", "  KS-AB12  "])
def test_the_same_code_written_differently_normalises_to_one_spelling(raw):
    """The dash is a separator for the prefix, not part of it, and the sheets
    are inconsistent about whether it is printed at all."""
    value, status, _ = normalize_equipment_id(raw)
    assert value == "KS-AB12"
    assert status == "ok"


def test_lowercase_is_raised():
    assert normalize_equipment_id("ab12c")[0] == "AB12C"


# ─── Repair by position ──────────────────────────────────────────────────────

@pytest.mark.parametrize("raw, expected, note", [
    ("AB1Z", "AB12", "Z read for 2 in the digit run"),
    ("AB1O", "AB10", "O read for 0"),
    ("A812", "AB12", "8 read for B in the letter run"),
    ("4B12", "AB12", "4 read for A"),
    ("KS-A812", "KS-AB12", "the repair reaches past the prefix"),
])
def test_a_glyph_is_decided_by_its_position(raw, expected, note):
    """A letter run never becomes digits and a digit run never becomes letters;
    the run you are in tells you which way to correct."""
    value, status, _ = normalize_equipment_id(raw)
    assert value == expected, note
    assert status == "repaired"


def test_a_run_with_no_evidence_of_its_class_is_refused():
    """The guard that stops repair becoming reinterpretation.

    "HELLO" is five letters, which is exactly the length of a code with a
    trailing letter. Coercing its middle run to digits produces "HE11O" — a
    plausible-looking equipment id that appears nowhere on the drawing. A run is
    only corrected when it already holds at least one character of the class its
    position calls for.
    """
    value, status, notes = normalize_equipment_id("HELLO")

    assert status == "invalid"
    assert value == "HELLO", "an unrepairable value comes back as it was read"
    assert any("no character of type" in n for n in notes)


# ─── What it must not touch ──────────────────────────────────────────────────

@pytest.mark.parametrize("value", [
    "02.M.02",              # the ordinary dot-separated item format
    "14.P.03.A",
    "02",
    "34-04-01-S-Z4-010",    # a drawing number
    "HELLO", "NOTES", "PLATE",
    "1234",                 # digits only
    "ABCD",                 # letters only
    "AB123456",             # too long even for a three-letter prefix
    "",
])
def test_values_outside_the_family_are_not_equipment_ids(value):
    assert looks_like_equipment_id(value) is False


def test_a_dot_is_enough_to_rule_it_out():
    """The dot is the signature of the other item format, and the two schemes
    must never be able to consume each other's values."""
    assert looks_like_equipment_id("AB.12") is False


# ─── Through the repair pass, which is where it actually runs ────────────────

def test_the_repair_fixes_equipment_and_leaves_everything_else_alone():
    title_block = {
        "item_number": ["AB1Z", "02.M.02", "KSAB12", "NOTES", "14.P.03.A"]}

    repair_item_numbers(title_block, {})

    assert title_block["item_number"] == [
        "AB12",        # repaired
        "02.M.02",     # dot format, untouched
        "KS-AB12",     # normalised
        "NOTES",       # not an equipment id, kept as read
        "14.P.03.A",   # untouched
    ]


def test_an_unrepairable_item_number_is_kept_not_dropped():
    """A missing item number is recoverable by re-reading the sheet; a silently
    deleted one is not, because nothing records that there was anything there."""
    title_block = {"item_number": ["SOMETHING ODD"]}

    repair_item_numbers(title_block, {})

    assert title_block["item_number"] == ["SOMETHING ODD"]


def test_the_validator_no_longer_reshapes_anything():
    """The repair moved out of the validator, which is called once per attempt
    and only ever saw the title block's own list. Leaving a copy behind would
    mean two authorities on the same field."""
    result, problems = validate_title_block({
        "is_readable": True,
        "drawing_number": "34-04-01-S-Z4-010",
        "item_number": ["AB1Z", "KSAB12", "  02.M.02  ", "02.M.02"],
    })

    assert result["item_number"] == ["AB1Z", "KSAB12", "02.M.02"], (
        "trimmed and de-duplicated, and nothing else")
    assert problems == [], "an off-format item number is not a validation problem"
