"""Every note the pipeline writes, run end to end, lands in the right group.

The unit tests pin the registry and the two helper functions. This file pins
the wiring: that `process_image` actually routes each situation through them,
so that a sheet the operator must review carries a WARNING and a sheet whose
only story is the pipeline's own run carries nothing but INFO.

The structuring model is faked by prompt rather than by call order, because the
scenarios here change which passes run at all — a positional reply list would
be answering the wrong question the moment one pass is skipped.
"""
from __future__ import annotations

import io
import json
from typing import Any

import pytest
from PIL import Image

from app.pipeline import core
from app.pipeline.warnings import INFO, WARNING, WarningCode as C
from tests.fakes import (
    DEFAULT_OCR_ELEMENTS,
    DEFAULT_STRUCT_PAYLOAD,
    SAMPLE_DRAWING_NUMBER,
    FakeChatClient,
    FakeDetector,
    fake_ocr_client,
    synthetic_sheet,
)
from tests.fakes.models import FakeCompletion

pytestmark = pytest.mark.integration


TITLE_KEYS = ("illegible_fields", "unreadable_reason", "drawing_number", "sheet_number",
              "revision", "size", "scale", "description", "item_number", "contractor")
TEXT_KEYS = ("bill_of_material", "revision_list", "reference_dwg", "other_texts",
             "item_number")


def title_reply(**fields) -> dict:
    return {**{k: DEFAULT_STRUCT_PAYLOAD.get(k, []) for k in TITLE_KEYS}, **fields}


def text_reply(**fields) -> dict:
    return {**{k: DEFAULT_STRUCT_PAYLOAD.get(k, []) for k in TEXT_KEYS}, **fields}


def refine_unchanged(**fields) -> dict:
    """A final pass that looked and changed nothing — the common real outcome."""
    return {"reference_dwg": DEFAULT_STRUCT_PAYLOAD["reference_dwg"],
            "item_number": [], "bill_of_material": DEFAULT_STRUCT_PAYLOAD["bill_of_material"],
            "other_texts_corrections": [], "notes": [], **fields}


class RoutedStruct(FakeChatClient):
    """Answers by which pass is asking. A reply may be a dict (sent as JSON), a
    string, or an exception to raise."""

    def __init__(self, **routes: Any) -> None:
        super().__init__()
        self.routes = {"text": text_reply(), "title": title_reply(),
                       "recovery": {"title": ""}, "refine": refine_unchanged(),
                       "vlm_ocr": json.dumps(DEFAULT_OCR_ELEMENTS, ensure_ascii=False),
                       **routes}
        self.asked: list[str] = []

    @staticmethod
    def _route(messages) -> str:
        first = messages[0]["content"]
        if isinstance(first, list):
            return "vlm_ocr"
        for name, prompt in (("text", core.TEXT_STRUCTURE_SYSTEM_PROMPT),
                             ("title", core.TITLE_BLOCK_SYSTEM_PROMPT),
                             ("recovery", core.TITLE_RECOVERY_SYSTEM_PROMPT),
                             ("refine", core.EXTRACTION_REFINE_SYSTEM_PROMPT)):
            if first == prompt:
                return name
        raise AssertionError(f"unrouted structuring call: {str(first)[:80]!r}")

    def _create(self, args, kwargs):
        self.calls.append(dict(kwargs))
        route = self._route(kwargs["messages"])
        self.asked.append(route)
        reply = self.routes[route]
        if isinstance(reply, BaseException):
            raise reply
        content = reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)
        return FakeCompletion(content=content, model="fake", finish_reason="stop",
                              prompt_tokens=1)


@pytest.fixture()
def sheet() -> Image.Image:
    return Image.open(io.BytesIO(synthetic_sheet(SAMPLE_DRAWING_NUMBER)))


@pytest.fixture()
def process(monkeypatch, sheet):
    """One run of the pipeline, whatever its verdict."""
    def _process(*, struct: RoutedStruct, ocr: FakeChatClient | None = None,
                 mode: str = "image_only", yolo: FakeDetector | None = None,
                 source_filename: str | None = None) -> dict:
        monkeypatch.setattr(core, "TITLE_BLOCK_MODE", mode)
        monkeypatch.setattr(core, "detect_regions", yolo or FakeDetector())
        monkeypatch.setattr(core, "ocr_client", ocr or fake_ocr_client())
        monkeypatch.setattr(core, "struct_client", struct)
        return core.process_image("sheet.png", image=sheet, stem="classify",
                                  source_filename=source_filename)
    return _process


@pytest.fixture()
def run(process):
    def _run(**kwargs) -> dict:
        result = process(**kwargs)
        assert result["status"] == "ok", result.get("reason")
        return result["final"]
    return _run


def by_code(final: dict) -> dict[str, dict]:
    return {w["code"]: w for w in final["warnings"]}


def severities(final: dict) -> set[str]:
    return {w["severity"] for w in final["warnings"]}


# ═════════════════════════════════════════════════════════════════════════════
# Nothing happened
# ═════════════════════════════════════════════════════════════════════════════

def test_a_healthy_sheet_says_nothing(run):
    final = run(struct=RoutedStruct())

    assert final["warnings"] == []


def test_every_stored_note_has_the_full_shape(run):
    final = run(struct=RoutedStruct(refine=refine_unchanged(item_number=["02.M.07"])))

    [note] = final["warnings"]
    # `undo`: the final pass added an item, which a reviewer can take back.
    assert set(note) == {"id", "code", "severity", "message", "params", "status", "undo"}
    assert note["status"] == "open"
    assert note["undo"] == [{"op": "remove_items", "values": ["02.M.07"]}]


# ═════════════════════════════════════════════════════════════════════════════
# The final pass changed something → WARNING
# ═════════════════════════════════════════════════════════════════════════════

def test_a_sheet_number_is_never_filled_from_the_title(run):
    """The title reads "... SHEET 32 OF 33" and the sheet box is empty. The
    final pass used to fill "032" from the title and refile the sheet under it;
    a sheet number is now read from the title block's own box or not at all, and
    nothing the final pass says about it is taken."""
    struct = RoutedStruct(
        title=title_reply(sheet_number="", description="PIPING LAYOUT SHEET 32 OF 33"),
        refine=refine_unchanged(sheet_number="032"))

    final = run(struct=struct)

    title = final["title_block_structured"]
    assert title["sheet_number"] == ""
    assert title["drawing_number"] == SAMPLE_DRAWING_NUMBER
    assert C.REFINE_SHEET_NUMBER_FILLED not in by_code(final)


def test_a_revision_is_never_filled_by_the_final_pass(run):
    """An empty REV box is how a first issue is printed. Whatever the final pass
    answers about the revision is not even read."""
    struct = RoutedStruct(title=title_reply(revision=""),
                          text=text_reply(revision_list=[]),
                          refine=refine_unchanged(revision="B"))

    final = run(struct=struct)

    assert final["title_block_structured"]["revision"] == ""
    assert C.REFINE_REVISION_FILLED not in by_code(final)


def test_an_item_the_final_pass_found_is_a_warning(run):
    final = run(struct=RoutedStruct(refine=refine_unchanged(item_number=["02.M.07"])))

    assert by_code(final)[C.REFINE_ITEMS_ADDED]["params"]["added"] == ["02.M.07"]


def test_a_bom_header_the_final_pass_corrected_is_a_warning(run):
    bom = [{"ITEM": "1", "OTY": "24"}]
    final = run(struct=RoutedStruct(
        text=text_reply(bill_of_material=bom),
        refine=refine_unchanged(bill_of_material=[{"ITEM": "1", "QTY": "24"}])))

    assert by_code(final)[C.REFINE_BOM_CORRECTED]["severity"] == WARNING


def test_a_reference_the_final_pass_corrected_is_a_warning(run):
    refs = [dict(r) for r in DEFAULT_STRUCT_PAYLOAD["reference_dwg"]]
    # The printed "503" is kept; the prefix the pass inherited is what changed.
    refs[1] = {**refs[1], "drawing_number": "34-04-01-M-U5-503"}

    final = run(struct=RoutedStruct(refine=refine_unchanged(reference_dwg=refs)))

    warning = by_code(final)[C.REFINE_REFERENCES_CORRECTED]
    assert [c["after"] for c in warning["params"]["changes"]] == ["34-04-01-M-U5-503"]


# ═════════════════════════════════════════════════════════════════════════════
# A rule still fails → WARNING
# ═════════════════════════════════════════════════════════════════════════════

def test_a_title_block_rule_failing_after_every_retry_is_hidden(run):
    """warnings.xlsx files this under «حذف»: the invalid value is still blanked,
    but it raises no user-facing warning now — only a log line."""
    final = run(struct=RoutedStruct(title=title_reply(size="841x594")))

    warning = by_code(final)[C.TITLE_BLOCK_INVALID]
    assert warning["severity"] == INFO
    assert "size" in " ".join(warning["params"]["problems"])


def test_an_off_format_item_is_a_warning(run):
    final = run(struct=RoutedStruct(title=title_reply(item_number=["02.M.02", "NOTES"])))

    assert by_code(final)[C.ITEM_NUMBER_OFF_FORMAT]["params"]["items"] == ["NOTES"]


def test_an_unreconcilable_reference_is_a_warning(run):
    refs = [{"drawing_number": "SEE VENDOR LIST", "drawing_number_raw": "SEE VENDOR LIST",
             "description": "vendor"}]
    final = run(struct=RoutedStruct(text=text_reply(reference_dwg=refs),
                                    refine=refine_unchanged(reference_dwg=refs)))

    assert by_code(final)[C.REFERENCE_INVALID]["severity"] == WARNING


def test_a_revision_table_code_that_fits_no_format_is_a_warning(run):
    rows = [{"revision": "A", "date": "", "description": "", "by": ""},
            {"revision": "REV-X1", "date": "", "description": "", "by": ""}]
    final = run(struct=RoutedStruct(text=text_reply(revision_list=rows)))

    assert by_code(final)[C.REVISION_LIST_CODE_INVALID]["params"]["codes"] == ["REV-X1"]


def test_a_value_the_final_pass_repaired_is_not_also_reported_broken(run):
    """The rules are judged after the pass and the repairs, not before. An item
    the final pass found as "02M07" is stored as "02.M.07", and the sheet
    carries the find and the repair - not a third warning for a format the
    stored value already has."""
    final = run(struct=RoutedStruct(refine=refine_unchanged(item_number=["02M07"])))

    codes = by_code(final)
    assert "02.M.07" in final["title_block_structured"]["item_number"]
    assert C.ITEM_NUMBER_OFF_FORMAT not in codes


def test_a_secondary_field_nobody_could_read_leaves_the_sheet_filed_and_is_hidden(run):
    """A secondary field (scale) nobody could read never set a sheet aside, and
    it no longer even raises a warning: warnings.xlsx files this under «حذف».
    The value is still blanked and the fact is logged."""
    final = run(struct=RoutedStruct(
        title=title_reply(illegible_fields=["scale"], scale="1:5?",
                          unreadable_reason="scale box covered by a stamp")))

    assert final["title_block_structured"]["scale"] == ""
    warning = by_code(final)[C.TITLE_BLOCK_FIELDS_ILLEGIBLE]
    assert warning["severity"] == INFO
    assert warning["params"]["fields"] == ["scale"]


def test_a_contractor_matched_without_being_read_keeps_the_match(run):
    final = run(struct=RoutedStruct(
        title=title_reply(illegible_fields=["contractor"], contractor="italimpianti")))

    assert final["title_block_structured"]["contractor"] == "italimpianti"
    warning = by_code(final)[C.TITLE_BLOCK_FIELDS_ILLEGIBLE]
    assert warning["params"]["contractor"] == "italimpianti"


@pytest.mark.parametrize("field", ["revision", "description"])
def test_one_unreadable_key_field_is_a_warning_not_a_rejection(run, field):
    """One to three of the four key fields nobody could read no longer sets a
    sheet aside — it is filed with a key_field_missing warning for a person
    (نیازمند بررسی). Only all four missing (which means no drawing number, and
    so the sheet cannot be filed) sets a sheet aside now."""
    final = run(struct=RoutedStruct(title=title_reply(
        illegible_fields=[field], unreadable_reason="smudged")))

    warning = by_code(final)[C.KEY_FIELD_MISSING]
    assert warning["severity"] == WARNING
    assert field in warning["params"]["fields"]


def test_an_unreadable_drawing_number_is_set_aside(process):
    """A number nobody could read is blanked, and a sheet with no number cannot
    be filed at all — set aside, whatever else was readable."""
    result = process(struct=RoutedStruct(title=title_reply(
        illegible_fields=["drawing_number"], unreadable_reason="smudged")))

    assert result["status"] == "dirty"
    assert result["reason"] == "no_drawing_number"


def test_three_unreadable_key_fields_are_a_warning_not_a_rejection(run):
    """Three of the four missing is no longer enough to set a sheet aside: the
    drawing number stays readable, so the sheet can be filed and a person is
    asked to settle the rest (نیازمند بررسی). Only all four missing — which
    means no drawing number — sets it aside."""
    final = run(struct=RoutedStruct(title=title_reply(
        illegible_fields=["item_number", "revision", "description"],
        unreadable_reason="three cells smudged")))

    warning = by_code(final)[C.KEY_FIELD_MISSING]
    assert warning["severity"] == WARNING
    assert set(warning["params"]["fields"]) >= {"item_number", "revision", "description"}


def test_all_four_unreadable_key_fields_set_the_sheet_aside(process):
    """No readable drawing number at all (it is among the four), so the sheet
    cannot be filed — set aside for a person (کنار گذاشته شده)."""
    result = process(struct=RoutedStruct(title=title_reply(
        illegible_fields=["drawing_number", "item_number", "revision", "description"],
        unreadable_reason="all four cells smudged")))

    assert result["status"] == "dirty"
    # No drawing number is the reason a sheet with none can't be filed; it is a
    # set-aside reason (کنار گذاشته شده), which is the point.
    assert result["reason"] in ("no_drawing_number", "title_block_unreadable")


def test_a_drawing_number_of_the_wrong_length_is_set_aside(process):
    """warnings.xlsx: a number outside the archive's 12–15 characters is not a
    real one, so the sheet is set aside rather than filed."""
    result = process(struct=RoutedStruct(title=title_reply(drawing_number="12-34")))

    assert result["status"] == "dirty"
    assert result["reason"] == "drawing_number_length"


def test_two_title_blocks_that_do_not_overlap_are_read_not_rejected(run):
    """The detector contradicting itself is not the key fields being
    unreadable: the largest block is read and a person is told."""
    yolo = FakeDetector([
        {"label": "title_block", "conf": 0.94, "box": [0.700, 0.780, 0.985, 0.970]},
        {"label": "title_block", "conf": 0.60, "box": [0.020, 0.020, 0.120, 0.080]},
        {"label": "text", "conf": 0.88, "box": [0.040, 0.050, 0.440, 0.370]},
    ])

    final = run(struct=RoutedStruct(), yolo=yolo)

    assert final["title_block_structured"]["drawing_number"] == SAMPLE_DRAWING_NUMBER
    assert by_code(final)[C.CONFLICTING_TITLE_BLOCKS]["severity"] == WARNING


def test_a_non_standard_number_runs_the_whole_pipeline(run):
    """It used to leave the pipeline at stage 6 as "dirty", to be salvaged
    without the final pass, the repairs or the contractor's one spelling. It is
    a legitimate reading now: filed as read in its own groups, processed like
    any sheet, and flagged for a person to look at."""
    # A number that is off the standard but still the archive's length (12–15
    # characters), so it is filed-with-a-warning rather than set aside for length.
    struct = RoutedStruct(title=title_reply(drawing_number="IT-PROJ-770077",
                                            contractor="ITALIMPIANTI"))

    final = run(struct=struct)

    title = final["title_block_structured"]
    assert title["drawing_number"] == "IT-PR-OJ-7-70-077"
    assert title["drawing_number_status"] == "off_standard"
    assert title["contractor"] == "italimpianti"
    assert "refine" in struct.asked
    assert by_code(final)[C.DRAWING_NUMBER_OFF_STANDARD]["params"]["number"] == "IT-PR-OJ-7-70-077"


def test_a_sheet_with_no_drawing_number_is_set_aside_after_it_was_looked_for(process):
    """Every attempt comes back without a number: the model is sent back to look
    for it - the retry names the field - and the sheet is then set aside rather
    than filed under a made-up name."""
    struct = RoutedStruct(title=title_reply(drawing_number=""))

    result = process(struct=struct)

    assert result["status"] == "dirty"
    assert result["reason"] == "no_drawing_number"


def test_a_file_name_naming_another_drawing_is_a_warning(run):
    final = run(struct=RoutedStruct(), source_filename="34-04-01-M-U4-777-003_B.tif")

    warning = by_code(final)[C.FILENAME_MISMATCH]
    assert warning["severity"] == WARNING
    assert warning["params"]["filename_number"] == "34-04-01-M-U4-777"
    # The title block's reading stands.
    assert final["title_block_structured"]["drawing_number"] == SAMPLE_DRAWING_NUMBER


def test_a_file_name_that_agrees_says_nothing_and_is_shown_to_the_model(run):
    struct = RoutedStruct()

    final = run(struct=struct, source_filename="340401MU4501_rev-A2.tif")

    assert final["warnings"] == []
    title_call = next(c for c, route in zip(struct.calls, struct.asked) if route == "title")
    texts = [p["text"] for p in title_call["messages"][1]["content"] if p.get("type") == "text"]
    assert any("ORIGINAL FILE NAME" in t and "340401MU4501_rev-A2.tif" in t for t in texts)


def test_a_revision_table_the_final_pass_rebuilt_is_a_warning(run):
    """A description that wrapped onto a second line came back as a row of its
    own; the final pass merges it into the row it belongs to."""
    rows = [{"revision": "A", "date": "1402/03/11", "description": "ISSUED FOR",
             "by": "M.R."},
            {"revision": "", "date": "", "description": "CONSTRUCTION", "by": ""}]
    merged = [{"revision": "A", "date": "1402/03/11",
               "description": "ISSUED FOR CONSTRUCTION", "by": "M.R."}]

    final = run(struct=RoutedStruct(text=text_reply(revision_list=rows),
                                    refine=refine_unchanged(revision_list=merged)))

    assert final["text_structured"]["revision_list"] == merged
    warning = by_code(final)[C.REFINE_REVISION_LIST_CORRECTED]
    assert (warning["params"]["before_rows"], warning["params"]["after_rows"]) == (2, 1)


def test_a_spelling_fix_in_the_free_text_is_info(run):
    other = ["1. ALL MATCH harks TO BE PUNCHED."]
    final = run(struct=RoutedStruct(
        text=text_reply(other_texts=other),
        refine=refine_unchanged(other_texts_corrections=[
            {"index": 0, "text": "1. ALL MATCH MARKS TO BE PUNCHED."}])))

    assert final["text_structured"]["other_texts"] == ["1. ALL MATCH MARKS TO BE PUNCHED."]
    assert by_code(final)[C.REFINE_TEXTS_CORRECTED]["severity"] == INFO


# ═════════════════════════════════════════════════════════════════════════════
# Everything else → INFO
# ═════════════════════════════════════════════════════════════════════════════

def test_a_failed_final_pass_is_info(run):
    """Nothing about the sheet changed, so there is nothing to review."""
    final = run(struct=RoutedStruct(refine=ValueError("model said something odd")))

    assert by_code(final)[C.REFINE_FAILED]["severity"] == INFO
    assert severities(final) == {INFO}


def test_a_failed_text_structuring_pass_is_info(run):
    final = run(struct=RoutedStruct(text=ValueError("not json")))

    assert by_code(final)[C.TEXT_STRUCTURING_FAILED]["severity"] == INFO
    assert WARNING not in severities(final)


def test_a_title_recovered_from_the_sheet_body_is_a_warning(run):
    """A key field that did not come from the title block: a person confirms it."""
    final = run(struct=RoutedStruct(title=title_reply(description=""),
                                    recovery={"title": "GENERAL ARRANGEMENT"}))

    assert by_code(final)[C.TITLE_RECOVERED_FROM_BODY]["severity"] == WARNING


def test_an_empty_revision_box_stays_empty(run):
    """The revision transfer is gone: an empty REV box is not filled from the
    revision table, however clearly the table shows a latest row."""
    final = run(struct=RoutedStruct(title=title_reply(revision="")))

    assert final["title_block_structured"]["revision"] == ""
    assert C.REVISION_FROM_REVISION_TABLE not in by_code(final)


def test_a_self_reference_the_rules_removed_is_info(run):
    refs = [{"drawing_number": SAMPLE_DRAWING_NUMBER,
             "drawing_number_raw": SAMPLE_DRAWING_NUMBER, "description": "this sheet"}]
    final = run(struct=RoutedStruct(text=text_reply(reference_dwg=refs),
                                    refine=refine_unchanged(reference_dwg=[])))

    assert by_code(final)[C.SELF_REFERENCE_REMOVED]["severity"] == INFO


def test_ocr_read_by_the_vlm_fallback_is_info(run, monkeypatch):
    """The OCR server returned nothing on every attempt, the VLM read the crops
    instead. The sheet is fine; the operator has nothing to check."""
    monkeypatch.setattr(core, "OCR_VLM_FALLBACK_ENABLED", True)

    final = run(struct=RoutedStruct(), ocr=FakeChatClient([""]),
                mode="ocr_text")

    codes = by_code(final)
    assert codes[C.TITLE_BLOCK_VLM_FALLBACK]["severity"] == INFO
    assert codes[C.TEXT_REGION_VLM_FALLBACK]["severity"] == INFO
    assert severities(final) == {INFO}


def test_ocr_that_failed_outright_on_a_band_or_region_is_info(run, monkeypatch):
    """The title block read fine; everything after it came back empty and
    the fallback was not available."""
    monkeypatch.setattr(core, "OCR_VLM_FALLBACK_ENABLED", False)
    layout = json.dumps(DEFAULT_OCR_ELEMENTS, ensure_ascii=False)
    ocr = FakeChatClient([layout, ""])

    final = run(struct=RoutedStruct(), ocr=ocr, mode="ocr_text")

    codes = by_code(final)
    assert codes[C.NEIGHBOUR_REGION_OCR_FAILED]["severity"] == INFO
    assert codes[C.TEXT_REGION_OCR_FAILED]["severity"] == INFO
    assert WARNING not in severities(final)
