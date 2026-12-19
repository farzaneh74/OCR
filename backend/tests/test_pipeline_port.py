"""The notebook's own self-test, run against the ported module.

If this fails, the port has drifted from pipeline_v3.ipynb.
"""
import pytest

from app.pipeline.core import (
    clean_item_numbers, expand_reference_rows, join_drawing_number,
    normalize_drawing_number, normalize_sheet_number, split_drawing_number,
)


@pytest.mark.parametrize("raw,expected_status", [
    ("34-04-01-M-U4-501", "ok"),
    ("340401MU4501", "ok"),
    ("34-13-02-U-91-001", "ok"),
])
def test_valid_numbers_pass(raw, expected_status):
    _, status, _ = normalize_drawing_number(raw)
    assert status == expected_status


def test_a_character_is_never_converted_to_fit_the_standard():
    """A '4' where a letter belongs may be a misread 'A' - or what the sheet
    prints. It is kept, and the number is reported as off the standard."""
    normalized, status, notes = normalize_drawing_number("34-05-25-4-PE-805")
    assert status == "off_standard"
    assert normalized == "34-05-25-4-PE-805"
    assert notes


def test_sheet_number_is_not_stolen_by_revision():
    """The real failure this guards: '003' dropped from the number and a bare
    '3' landing in the empty revision field instead."""
    normalized, _, _ = normalize_drawing_number("340401MU4501003")
    core, sheet = split_drawing_number(normalized)
    assert sheet == "003"
    assert join_drawing_number(core, sheet).endswith("-003")


def test_reference_rows_expand_shared_prefix():
    """Reference tables write the prefix once and abbreviate the rest."""
    rows = expand_reference_rows([
        {"drawing_number": "34-04-01-M-U4-501"},
        {"drawing_number": "-------------502"},
    ])
    assert rows[1]["drawing_number"].startswith("34-04-01-M-U4-")


def test_item_numbers_are_not_force_fitted():
    """Item numbers are taught as a template in the prompt, not rewritten in
    code — some drawings carry an equipment id in a completely different
    format, and reformatting it would corrupt a valid value."""
    assert clean_item_numbers(["02.M.02"]) == ["02.M.02"]
    assert clean_item_numbers(["HX-1204/B"]) == ["HX-1204/B"]
