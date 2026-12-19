"""The two things that make a warning, tested as functions.

`apply_refine_corrections` turns every change the final pass made into a
warning. `final_rule_checks` turns every rule the stored output still fails into
one. Both run on plain dicts, so each rule is tested on its own here and the
pipeline test only has to show they are wired in.
"""
from __future__ import annotations

import copy

import pytest

from app.pipeline import core
from app.pipeline.warnings import INFO, OPEN, WARNING, WarningCode as C, severity_of

pytestmark = pytest.mark.unit


TITLE = {
    "is_readable": True,
    "drawing_number": "34-04-01-M-U4-501",
    "drawing_number_core": "34-04-01-M-U4-501",
    "sheet_number": "",
    "revision": "A",
    "size": "A1",
    "scale": "1:50",
    "description": "COOLING WATER PIPING LAYOUT",
    "item_number": ["02.M.02"],
    "contractor": "ITALIMPIANTI",
    "issue": "AS BUILT",
}

TEXT = {
    "reference_dwg": [
        {"drawing_number": "34-04-01-M-U4-502", "drawing_number_raw": "34-04-01-M-U4-502",
         "description": "SHEET 2", "drawing_number_status": "ok"},
    ],
    "item_number": ["02.M.02"],
    "bill_of_material": [{"ITEM": "1", "QTY": "24"}],
    "revision_list": [{"revision": "A"}],
    "other_texts": [],
}


def title(**fields):
    return {**copy.deepcopy(TITLE), **fields}


def text(**fields):
    return {**copy.deepcopy(TEXT), **fields}


def codes(warnings):
    return [x["code"] for x in warnings]


# ═════════════════════════════════════════════════════════════════════════════
# Rule failures
# ═════════════════════════════════════════════════════════════════════════════

def test_a_clean_sheet_breaks_no_rule():
    """A healthy sheet must be silent, or the review queue stops being a signal."""
    assert core.final_rule_checks(title(), text()) == []


def test_title_block_problems_from_the_last_attempt_are_a_warning():
    problems = ['"size" was \'841X594\'; it must be one of [...]']

    [warning] = core.final_rule_checks(title(), text(), title_problems=problems,
                                       title_attempts=3)

    assert warning["code"] == C.TITLE_BLOCK_INVALID
    # warnings.xlsx files this under «حذف»: still recorded and logged, hidden.
    assert warning["severity"] == INFO
    assert warning["status"] == OPEN
    assert warning["params"]["problems"] == problems
    assert "after 3 attempts" in warning["message"]


def test_a_refused_value_is_still_reported_after_it_was_blanked():
    """The validator stores a size it refuses as "", so the stored block
    re-validates clean. The last attempt's verdict is what keeps the failure
    visible."""
    blanked = title(size="")
    problems = ['"size" was \'841X594\'; it must be one of [...]']

    assert codes(core.final_rule_checks(blanked, text(), title_problems=problems)) == [
        C.TITLE_BLOCK_INVALID]


def test_a_revision_equal_to_the_sheet_number_is_part_of_the_title_block_warning():
    """The classic confusion - the sheet number's last digit in the REV box -
    is named in the warning for a person to check, never argued with the model."""
    conflicted = title(revision="3", sheet_number="003",
                       drawing_number="34-04-01-M-U4-501-003")

    [warning] = core.final_rule_checks(conflicted, text())

    assert warning["code"] == C.TITLE_BLOCK_INVALID
    assert any("equals the sheet number" in p for p in warning["params"]["problems"])


def test_the_same_problem_is_not_reported_twice():
    conflicted = title(revision="3", sheet_number="003",
                       drawing_number="34-04-01-M-U4-501-003")
    notes = core.title_block_notes(conflicted)

    [warning] = core.final_rule_checks(conflicted, text(), title_problems=notes)

    assert warning["params"]["problems"] == notes


def test_a_number_off_the_standard_is_a_warning_that_names_it():
    [warning] = core.final_rule_checks(
        title(drawing_number="ABCD-2023-0001", drawing_number_core="ABCD-2023-0001",
              drawing_number_status="off_standard"), text())

    assert warning["code"] == C.DRAWING_NUMBER_OFF_STANDARD
    assert warning["params"]["number"] == "ABCD-2023-0001"


def test_an_unreadable_block_is_not_re_validated():
    """Its fields are blank by design; judging them would invent problems."""
    unreadable = title(is_readable=False, drawing_number="", drawing_number_core="")

    assert core.final_rule_checks(unreadable, text()) == []


@pytest.mark.parametrize("value", ["02", "NOTES", "AB123456"])
def test_an_item_number_in_neither_format_is_a_warning(value):
    [warning] = core.final_rule_checks(title(item_number=["02.M.02", value]), text())

    assert warning["code"] == C.ITEM_NUMBER_OFF_FORMAT
    assert warning["params"]["items"] == [value]


def test_a_value_the_repair_could_fix_is_not_also_reported_as_broken():
    """`repair_item_numbers` runs first, on purpose. A sheet whose "02V02" was
    silently rewritten AND flagged off-format would be asking the operator to
    review something that is no longer there."""
    title_block = title(item_number=["02V02"])
    core.repair_item_numbers(title_block, {})

    assert core.final_rule_checks(title_block, text()) == []
    assert title_block["item_number"] == ["02.V.02"]


def test_a_value_the_repair_refuses_is_still_reported():
    """The other half of the same rule. "HX-1204/B" is a real code from this
    archive in neither scheme, and it is kept and flagged, not reshaped."""
    title_block = title(item_number=["HX-1204/B"])
    assert core.repair_item_numbers(title_block, {}) == []

    [warning] = core.final_rule_checks(title_block, text())

    assert warning["code"] == C.ITEM_NUMBER_OFF_FORMAT
    assert warning["params"]["items"] == ["HX-1204/B"]


def test_an_off_format_item_added_by_the_final_pass_is_checked_too():
    [warning] = core.final_rule_checks(title(), text(), extra_items=["NOTES"])

    assert warning["params"]["items"] == ["NOTES"]


def test_an_item_on_both_lists_is_reported_once():
    [warning] = core.final_rule_checks(title(item_number=["NOTES"]), text(),
                                       extra_items=["NOTES"])

    assert warning["params"]["items"] == ["NOTES"]


def test_a_reference_that_matches_no_format_is_a_warning():
    """It used to be a note under the table row and nothing else — never counted,
    never reviewed."""
    refs = TEXT["reference_dwg"] + [
        {"drawing_number": "", "drawing_number_raw": "SEE VENDOR DWG",
         "description": "", "drawing_number_status": "invalid"}]

    [warning] = core.final_rule_checks(title(), text(reference_dwg=refs))

    assert warning["code"] == C.REFERENCE_INVALID
    assert warning["params"]["references"] == ["SEE VENDOR DWG"]


def test_a_revision_table_code_that_was_blanked_is_a_warning():
    [warning] = core.final_rule_checks(title(), text(), invalid_revision_codes=["REV-X1"])

    assert warning["code"] == C.REVISION_LIST_CODE_INVALID
    assert warning["params"]["codes"] == ["REV-X1"]


def test_every_failing_rule_is_its_own_warning():
    """Reviewed one at a time, so they cannot be merged into one."""
    refs = [{"drawing_number": "", "drawing_number_raw": "??",
             "drawing_number_status": "invalid"}]

    found = core.final_rule_checks(
        title(item_number=["NOTES"]), text(reference_dwg=refs),
        title_problems=["x"], invalid_revision_codes=["??"])

    assert sorted(codes(found)) == sorted([
        C.TITLE_BLOCK_INVALID, C.ITEM_NUMBER_OFF_FORMAT, C.REFERENCE_INVALID,
        C.REVISION_LIST_CODE_INVALID])
    # Each carries the severity the registry gives its code (some now hidden).
    assert all(x["severity"] == severity_of(x["code"]) for x in found)


def test_the_text_pass_records_revision_codes_it_had_to_blank(monkeypatch):
    from tests.fakes import FakeChatClient
    import json

    reply = {"bill_of_material": [], "reference_dwg": [], "other_texts": [],
             "item_number": [],
             "revision_list": [{"revision": "B"}, {"revision": "REV-X1"}, {"revision": ""}]}
    monkeypatch.setattr(core, "struct_client", FakeChatClient([json.dumps(reply)]))

    result, meta = core.structure_text_only([{"text": "x"}])

    assert [r["revision"] for r in result["revision_list"]] == ["B", "", ""]
    assert meta["invalid_revision_codes"] == ["REV-X1"]


# ═════════════════════════════════════════════════════════════════════════════
# Final pass changes
# ═════════════════════════════════════════════════════════════════════════════

def test_no_corrections_means_no_warnings():
    t, x = title(), text()

    assert core.apply_refine_corrections(t, x, {}) == []
    assert (t, x) == (title(), text())


@pytest.mark.parametrize("key, value", [
    ("revision", "B"),
    ("sheet_number", "032"),
    ("drawing_number", "34-04-01-M-U4-999"),
    ("description", "SOMETHING ELSE"),
])
def test_the_key_fields_are_never_written_whatever_the_diff_says(key, value):
    """The final pass is not asked for them, and a diff naming one is ignored:
    the drawing number, revision, title and sheet number come from the title
    block and nowhere else."""
    t = title(revision="", description="PIPING LAYOUT SHEET 32 OF 33")
    before = copy.deepcopy(t)

    assert core.apply_refine_corrections(t, text(), {key: value}) == []
    assert t == before


def test_corrected_references_carry_the_before_and_after():
    x = text(reference_dwg=[{"drawing_number": "Z4-503", "drawing_number_raw": "Z4-503",
                             "description": "SHEET 3"}])
    fixed = [{"drawing_number": "34-04-01-M-U4-503", "drawing_number_raw": "Z4-503",
              "description": "SHEET 3"}]

    [warning] = core.apply_refine_corrections(title(), x, {"reference_dwg": fixed})

    assert x["reference_dwg"] == fixed
    assert warning["code"] == C.REFINE_REFERENCES_CORRECTED
    assert warning["params"]["changes"] == [{
        "raw": "Z4-503", "before": "Z4-503", "after": "34-04-01-M-U4-503",
        "description_before": "SHEET 3", "description_after": "SHEET 3"}]


def test_references_that_differ_only_in_bookkeeping_are_not_a_change():
    """De-duplication re-derives status keys; the rows a reader sees are the
    same, and a warning with nothing in it is a review nobody can do."""
    x = text()
    same = [{k: v for k, v in r.items() if k != "drawing_number_status"}
            for r in TEXT["reference_dwg"]]

    assert core.apply_refine_corrections(title(), x, {"reference_dwg": same}) == []
    assert x["reference_dwg"] == same


def test_collapsing_two_references_into_one_is_a_change():
    x = text(reference_dwg=TEXT["reference_dwg"] * 2)

    [warning] = core.apply_refine_corrections(
        title(), x, {"reference_dwg": TEXT["reference_dwg"]})

    assert (warning["params"]["before_count"], warning["params"]["after_count"]) == (2, 1)


def test_added_items_are_named():
    x = text()

    [warning] = core.apply_refine_corrections(
        title(), x, {"item_number": ["02.M.02", "02.M.07"]})

    assert x["item_number"] == ["02.M.02", "02.M.07"]
    assert warning["code"] == C.REFINE_ITEMS_ADDED
    assert warning["params"]["added"] == ["02.M.07"]


def test_added_items_reach_the_title_block_the_document_is_built_from():
    """They used to land in the text structure alone - and the document list,
    the graph and search read the title block's items, so a found item number
    reached none of them."""
    t = title()

    core.apply_refine_corrections(t, text(), {"item_number": ["02.M.02", "02.M.07"]})

    assert t["item_number"] == ["02.M.02", "02.M.07"]


def test_bom_headers_are_shown_before_and_after():
    x = text(bill_of_material=[{"ITEM": "1", "OTY": "24"}])

    [warning] = core.apply_refine_corrections(
        title(), x, {"bill_of_material": [{"ITEM": "1", "QTY": "24"}],
                     "bill_of_material_columns": ["ITEM", "QTY"]})

    assert warning["code"] == C.REFINE_BOM_CORRECTED
    assert warning["params"] == {"before_headers": ["ITEM", "OTY"],
                                 "after_headers": ["ITEM", "QTY"],
                                 "before_rows": 1, "after_rows": 1}
    assert x["bill_of_material_columns"] == ["ITEM", "QTY"]


def test_a_rebuilt_revision_table_is_warned_with_its_row_counts():
    x = text(revision_list=[{"revision": "A", "date": "", "description": "ISSUED", "by": ""},
                            {"revision": "", "date": "", "description": "FOR USE", "by": ""}])
    merged = [{"revision": "A", "date": "", "description": "ISSUED FOR USE", "by": ""}]

    [warning] = core.apply_refine_corrections(title(), x, {"revision_list": merged})

    assert x["revision_list"] == merged
    assert warning["code"] == C.REFINE_REVISION_LIST_CORRECTED
    assert (warning["params"]["before_rows"], warning["params"]["after_rows"]) == (2, 1)


def test_a_spelling_fix_in_the_notes_is_info_and_shows_the_change():
    x = text(other_texts=["NOTES", "MATCH harks"])

    [warning] = core.apply_refine_corrections(
        title(), x, {"other_texts": ["NOTES", "MATCH MARKS"]})

    assert x["other_texts"] == ["NOTES", "MATCH MARKS"]
    assert warning["code"] == C.REFINE_TEXTS_CORRECTED
    assert warning["severity"] == "info"
    assert warning["params"]["changes"] == [
        {"index": 1, "before": "MATCH harks", "after": "MATCH MARKS"}]


def test_every_change_is_its_own_warning():
    found = core.apply_refine_corrections(
        title(), text(),
        {"item_number": ["02.M.02", "02.M.09"],
         "bill_of_material": [{"ITEM": "1", "QTY": "25"}],
         "revision_list": [{"revision": "A", "date": "", "description": "", "by": ""}]})

    assert sorted(codes(found)) == sorted([
        C.REFINE_ITEMS_ADDED, C.REFINE_BOM_CORRECTED, C.REFINE_REVISION_LIST_CORRECTED])
    assert all(x["severity"] == severity_of(x["code"]) for x in found)


def test_a_reference_row_without_a_status_is_judged_on_its_number():
    """The final pass hands rows back without `drawing_number_status`. Treating
    a missing status as fine would wave through every row that pass touched."""
    refs = [{"drawing_number": "SEE VENDOR LIST", "drawing_number_raw": "SEE VENDOR LIST"},
            {"drawing_number": "34-04-01-M-U4-502", "drawing_number_raw": "-502"}]

    [warning] = core.final_rule_checks(title(), text(reference_dwg=refs))

    assert warning["params"]["references"] == ["SEE VENDOR LIST"]


# ═════════════════════════════════════════════════════════════════════════════
# Every change carries how to take it back
# ═════════════════════════════════════════════════════════════════════════════

def test_a_table_correction_carries_the_table_as_it_was():
    before = [{"ITEM": "1", "OTY": "24"}]
    x = text(bill_of_material=before)
    after = [{"ITEM": "1", "QTY": "24"}]

    [warning] = core.apply_refine_corrections(
        title(), x, {"bill_of_material": after, "bill_of_material_columns": ["ITEM", "QTY"]})

    assert warning["undo"] == [
        {"op": "set", "target": "text_structured", "key": "bill_of_material",
         "before": before, "after": after},
        {"op": "set", "target": "text_structured", "key": "bill_of_material_columns",
         "before": None, "after": ["ITEM", "QTY"]}]


def test_a_revision_table_correction_carries_the_table_as_it_was():
    before = [{"revision": "A", "date": "", "description": "ISSUED", "by": ""}]
    merged = [{"revision": "A", "date": "", "description": "ISSUED FOR USE", "by": ""}]

    [warning] = core.apply_refine_corrections(title(), text(revision_list=before),
                                              {"revision_list": merged})

    assert warning["undo"] == [{"op": "set", "target": "text_structured",
                                "key": "revision_list", "before": before, "after": merged}]


def test_a_reference_correction_carries_the_list_as_it_was():
    before = [{"drawing_number": "Z4-503", "drawing_number_raw": "Z4-503", "description": "S"}]
    fixed = [{"drawing_number": "34-04-01-M-U4-503", "drawing_number_raw": "Z4-503",
              "description": "S"}]

    [warning] = core.apply_refine_corrections(title(), text(reference_dwg=before),
                                              {"reference_dwg": fixed})

    [op] = warning["undo"]
    assert (op["key"], op["before"], op["after"]) == ("reference_dwg", before, fixed)


def test_added_items_carry_which_ones_to_remove():
    [warning] = core.apply_refine_corrections(
        title(), text(), {"item_number": ["02.M.02", "02.M.07"]})

    assert warning["undo"] == [{"op": "remove_items", "values": ["02.M.07"]}]


def test_an_item_repair_carries_the_values_as_printed():
    [warning] = core.repair_item_numbers({"item_number": ["02V02", "02.M.02"]}, {})

    assert warning["undo"] == [{"op": "replace_items", "pairs": [["02V02", "02.V.02", False]]}]


def test_an_item_repair_remembers_when_the_repaired_form_was_printed_too():
    """"02V02" and "02.V.02" on one sheet become one item. Taking the repair
    back must restore "02V02" without losing the "02.V.02" that was printed."""
    [warning] = core.repair_item_numbers({"item_number": ["02V02", "02.V.02"]}, {})

    assert warning["undo"] == [{"op": "replace_items", "pairs": [["02V02", "02.V.02", True]]}]


def test_a_spelling_fix_is_info_and_carries_nothing_to_reject():
    [warning] = core.apply_refine_corrections(
        title(), text(other_texts=["MATCH harks"]), {"other_texts": ["MATCH MARKS"]})

    assert "undo" not in warning
