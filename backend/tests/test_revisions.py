"""Revision ordering and tree placement — the two rules the archive rests on."""
import pytest

from app.pipeline.core import normalize_revision_code
from app.services.documents import resolve_identity, revision_rank, tree_levels


def test_first_issue_sorts_below_everything():
    assert revision_rank("") < revision_rank("0") < revision_rank("A") < revision_rank("Z")


def test_arrival_order_does_not_decide_the_latest():
    """A, then C, then B: C is still the highest rank."""
    ranks = {code: revision_rank(code) for code in ("A", "C", "B")}
    assert max(ranks, key=ranks.get) == "C"


def test_tree_path_comes_from_the_drawing_number():
    path = tree_levels("34-04-01-M-U4-501")
    assert [path["tree_group"], path["tree_unit"], path["tree_section"],
            path["tree_dept"], path["tree_subdept"]] == ["34", "04", "01", "M", "U4"]


def test_a_number_off_the_standard_is_filed_in_the_same_tree_by_the_standard_positions():
    identity = resolve_identity({"drawing_number": "ITP 77/B", "sheet_number": ""})
    assert identity["full_number"] == "IT-P7-7B"
    assert (identity["tree_group"], identity["tree_unit"], identity["tree_section"]) == (
        "IT", "P7", "7B")


def test_sheet_number_becomes_part_of_the_identity():
    identity = resolve_identity({
        "drawing_number_core": "34-04-01-M-U4-501", "sheet_number": "003",
        "drawing_number_status": "ok", "drawing_number": "34-04-01-M-U4-501-003",
    })
    assert identity["full_number"] == "34-04-01-M-U4-501-003"


# ─── Two-character revision codes ────────────────────────────────────────────
def test_sub_series_sorts_inside_its_own_letter():
    """A2 is a re-issue of A, not a version that outranks B."""
    assert revision_rank("A") < revision_rank("A2") < revision_rank("B")


def test_sub_series_digits_order_among_themselves():
    assert revision_rank("A1") < revision_rank("A2") < revision_rank("A9")


def test_two_character_code_survives_normalisation():
    assert normalize_revision_code("a2") == "A2"
    assert normalize_revision_code(" B 5 ") == "B5"


def test_unusable_codes_become_empty_rather_than_guessed():
    # A code we cannot place in the ordering is worse than no code at all: it
    # would silently claim a position in the version history.
    for raw in ("AB", "2A", "A12", "REV", None, ""):
        assert normalize_revision_code(raw) == ""
        assert revision_rank(raw) == -1
