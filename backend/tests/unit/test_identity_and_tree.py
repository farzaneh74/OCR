"""Which document a processed sheet belongs to, and where it hangs in the tree.

`resolve_identity` produces the natural key. Every sheet that resolves to the
same key becomes a revision of the same document, and every sheet that resolves
to a different one becomes a document of its own. There is no third outcome and
no undo: two drawings merged under one key have lost a revision history between
them, and one drawing split across two keys is a drawing whose latest revision
is not the latest revision.

`tree_levels` then slices the number into the five levels the browse tree is
built from - the only navigation an operator has into 800k sheets. There is one
tree, and every number is in it by the standard's positions, 2-2-2-1-2-3.
"""
import pytest

from app.services.documents import TREE_LEVEL_ABSENT, resolve_identity, tree_levels

pytestmark = pytest.mark.unit

CANONICAL = "34-04-01-M-U4-501"
LEVELS = ["tree_group", "tree_unit", "tree_section", "tree_dept", "tree_subdept",
          "tree_serial"]


def title_block(**overrides) -> dict:
    """The fields `resolve_identity` reads, as `validate_title_block` leaves them."""
    block = {
        "drawing_number": CANONICAL,
        "drawing_number_core": CANONICAL,
        "sheet_number": "",
        "drawing_number_status": "ok",
    }
    block.update(overrides)
    return block


def path(identity: dict) -> list:
    return [identity[level] for level in LEVELS]


# ─── The key ─────────────────────────────────────────────────────────────────
def test_a_sheet_is_identified_by_its_number_and_its_sheet_number_together():
    """Sheet 002 of a drawing is a different document from sheet 001, not a
    later version of it."""
    first = resolve_identity(title_block(sheet_number="001"))
    second = resolve_identity(title_block(sheet_number="002"))
    assert first["full_number"] == f"{CANONICAL}-001"
    assert second["full_number"] == f"{CANONICAL}-002"


def test_a_drawing_with_no_sheet_number_is_keyed_on_the_number_alone():
    identity = resolve_identity(title_block(sheet_number=""))
    assert identity["full_number"] == CANONICAL
    assert identity["drawing_number_core"] == CANONICAL


def test_a_number_off_the_standard_is_keyed_on_what_was_printed():
    """Separators in place, every character as read - "ABCD 2023/0001" is the
    same document however the OCR spaced it."""
    identity = resolve_identity(title_block(
        drawing_number="ABCD-2023-0001", drawing_number_core="ABCD-2023-0001",
        drawing_number_status="off_standard", sheet_number="3"))
    assert identity["full_number"] == "ABCD-2023-0001-3"  # the core as stored
    assert identity["sheet_number"] == "3"


def test_the_core_is_rebuilt_from_the_number_when_it_is_missing():
    identity = resolve_identity({"drawing_number": "34 04 01 M U4 501 003", "sheet_number": ""})
    assert identity["full_number"] == f"{CANONICAL}-003"
    assert identity["sheet_number"] == "003"


@pytest.mark.parametrize("block", [
    {"drawing_number": "", "drawing_number_core": ""},
    {"drawing_number": "---"},
    {},
])
def test_a_sheet_without_a_drawing_number_cannot_be_filed(block):
    """The pipeline sets such a sheet aside and an operator's correction is
    refused, so reaching here without a number is a bug - not a document to be
    filed under a made-up name."""
    with pytest.raises(ValueError):
        resolve_identity(block)


def test_a_key_cannot_outgrow_its_column():
    long = "-".join(["ABCDEFGH"] * 12)
    identity = resolve_identity(title_block(drawing_number=long, drawing_number_core=long))
    assert len(identity["full_number"]) <= 64
    assert len(identity["drawing_number_core"]) <= 32


# ─── The tree ────────────────────────────────────────────────────────────────
def test_a_standard_number_is_split_by_the_standard():
    assert path(resolve_identity(title_block())) == ["34", "04", "01", "M", "U4", "501"]


def test_any_other_number_is_placed_by_the_standard_positions_in_the_same_tree():
    identity = resolve_identity({"drawing_number": "ABCD-2023-0001", "sheet_number": ""})
    assert identity["full_number"] == "AB-CD-20-2-30-001"
    assert path(identity) == ["AB", "CD", "20", "2", "30", "001"]


def test_a_short_number_fills_the_levels_it_has():
    identity = resolve_identity({"drawing_number": "ITP77B", "sheet_number": ""})
    assert path(identity) == ["IT", "P7", "7B", TREE_LEVEL_ABSENT, TREE_LEVEL_ABSENT, None]


def test_a_number_with_a_misread_character_keeps_it_in_its_level():
    """34-04-O1-M-U4-501 has a letter where a digit belongs. Nothing is
    converted, so it sits beside - not inside - 34/04/01."""
    assert list(tree_levels("34-04-O1-M-U4-501").values()) == [
        "34", "04", "O1", "M", "U4", "501"]


def test_characters_beyond_twelve_are_the_sheet_group():
    identity = resolve_identity({"drawing_number": "PARS PETRO STAMP 1979", "sheet_number": ""})
    assert (identity["sheet_number"], identity["full_number"]) == (
        "MP1979", "PA-RS-PE-T-RO-STA-MP1979")


def test_a_seventh_group_too_long_for_a_sheet_stays_in_the_number():
    """The sheet_number column holds eight characters; more than that is part
    of the number, not a sheet."""
    identity = resolve_identity({"drawing_number": "PARS PETRO VENDOR STAMP 1979",
                                 "sheet_number": ""})
    assert identity["sheet_number"] == ""
    assert identity["tree_serial"] == "VEN-DORSTAMP1979"


def test_every_level_is_filled_so_every_document_is_reachable():
    """A NULL at any level leaves a document counted at the root and present in
    no folder."""
    for core in ("ABC", "ABC-1", CANONICAL, ""):
        levels = tree_levels(core)
        assert all(levels[level] for level in LEVELS[:5]), core


def test_the_levels_are_uppercased_so_spellings_group_together():
    assert tree_levels("ab-cd-12")["tree_group"] == "AB"
