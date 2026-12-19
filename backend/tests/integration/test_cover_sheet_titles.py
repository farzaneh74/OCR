"""A cover sheet prints its title on the drawing, not in the title block.

Some sheets open a set rather than carry a drawing. Their title block's title
cell is blank, or holds the literal word "TITLE" as a ruled-but-unfilled label,
while the real title is printed large across the sheet body. The title block
pass reads that cell honestly and returns nothing, so the document lands in the
archive with no description — and the title is sitting a few centimetres away,
already OCR'd into the text regions at stage 4.

Stage 6b asks the structuring model to find it there. Text only, no image: the
words are already in hand, and sending an A0 crop back to re-read them would be
the expensive way to ask a cheap question.

The judgement call worth stating: recovery is not silent. Even when it works, a
warning records that the title did not come from the title block, because
"where did this description come from" is a fair question to be able to answer
about any row in the archive.
"""
from __future__ import annotations

import io
import json

import pytest
from PIL import Image

from app.pipeline import core
from app.pipeline.warnings import WarningCode as C
from tests.fakes import (
    DEFAULT_OCR_ELEMENTS,
    DEFAULT_STRUCT_PAYLOAD,
    SAMPLE_DRAWING_NUMBER,
    FakeChatClient,
    FakeDetector,
    fake_ocr_client,
    refine_reply,
    synthetic_sheet,
)

pytestmark = pytest.mark.integration


TITLE_BLOCK_KEYS_OK = {
    "is_readable": True,
    "unreadable_reason": "",
    "drawing_number": SAMPLE_DRAWING_NUMBER,
    "sheet_number": "",
    "revision": "A2",
    "size": "A1",
    "scale": "1:50",
    "item_number": ["02.M.02"],
    "contractor": "ITALIMPIANTI",
    "issue": "AS BUILT",
}


def _recovery_call(struct):
    """The stage 6b call, found by its prompt rather than by its position.

    It used to be `struct.calls[-1]`, which was true only while recovery was
    the last thing the pipeline did. Stage 6c now runs after it, and that pass
    does send the sheet image — so a positional lookup made
    "the recovery call sends no image" fail against the wrong call entirely.
    """
    for call in reversed(struct.calls):
        system = call["messages"][0]["content"]
        if isinstance(system, str) and system.startswith(
                core.TITLE_RECOVERY_SYSTEM_PROMPT[:60]):
            return call
    raise AssertionError("no title-recovery call was made")


def title_block_with(description, illegible=()):
    return json.dumps({**TITLE_BLOCK_KEYS_OK, "description": description,
                       "illegible_fields": list(illegible)}, ensure_ascii=False)


@pytest.fixture()
def sheet() -> Image.Image:
    return Image.open(io.BytesIO(synthetic_sheet(SAMPLE_DRAWING_NUMBER)))


@pytest.fixture()
def run(monkeypatch, sheet):
    """Run the pipeline with a chosen title-block description and struct replies.

    The structuring client is called in a fixed order: the text pass first, then
    the title block, then - only if the title looks like a placeholder - the
    recovery pass, and finally the reference refinement, which runs on every
    sheet that has references. So the reply list IS the scenario.
    """
    def _run(*, description, recovery_replies=(), illegible=()):
        struct = FakeChatClient([
            json.dumps(DEFAULT_STRUCT_PAYLOAD, ensure_ascii=False),
            title_block_with(description, illegible),
            *recovery_replies,
            # Stage 6c. Without it the refinement pass spends its whole
            # temperature schedule on a reply meant for an earlier stage, and
            # every scenario here gains two calls and a warning that has
            # nothing to do with titles.
            refine_reply(),
        ])
        monkeypatch.setattr(core, "detect_regions", FakeDetector())
        monkeypatch.setattr(core, "ocr_client", fake_ocr_client())
        monkeypatch.setattr(core, "struct_client", struct)
        result = core.process_image("sheet.png", image=sheet, stem="cover")
        return result, struct
    return _run


# ─── When it fires ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("description", [
    pytest.param("", id="empty"),
    pytest.param("   ", id="whitespace"),
    pytest.param("TITLE", id="the-literal-word"),
    pytest.param("title", id="lowercase"),
    pytest.param("عنوان", id="persian-label"),
    pytest.param("---", id="a-ruled-but-unfilled-cell"),
])
def test_a_placeholder_title_triggers_recovery(run, description):
    result, _struct = run(description=description,
                          recovery_replies=['{"title": "GENERAL ARRANGEMENT"}'])

    assert result["status"] == "ok"
    assert result["final"]["title_block_structured"]["description"] == \
        "GENERAL ARRANGEMENT"


def test_a_real_title_is_left_alone_and_costs_no_extra_call(run):
    """The common case by far. Recovery must not fire on a sheet that already
    said what it is — that would be one wasted model call per sheet across the
    whole archive, and a chance to overwrite a good title with a worse one."""
    result, struct = run(description="COOLING WATER PIPING LAYOUT")

    assert result["final"]["title_block_structured"]["description"] == \
        "COOLING WATER PIPING LAYOUT"
    assert "6b_title_recovery" not in result["stages"]
    # Text pass + title block + the reference refinement every sheet gets.
    # No recovery call, which is what this test is about.
    assert struct.call_count == 3


# ─── What it records ─────────────────────────────────────────────────────────

def test_a_recovered_title_is_still_flagged(run):
    """Recovery succeeding is not the same as the sheet being normal. The title
    came from somewhere other than the title block, and that has to be
    answerable later."""
    result, _struct = run(description="",
                          recovery_replies=['{"title": "GENERAL ARRANGEMENT"}'])

    [recovery] = [w for w in result["final"]["warnings"]
                  if w["code"] == "title_recovered_from_body"]
    assert "read from the sheet body" in recovery["message"]
    assert recovery["params"]["title"] == "GENERAL ARRANGEMENT"
    # A warning, reviewed like any other: the title is one of the three key
    # fields, and this one did not come from the title block.
    assert recovery["severity"] == "warning"
    assert recovery["status"] == "open"


# ─── A title cell the model called illegible ─────────────────────────────────

def test_a_cover_sheet_whose_title_was_called_illegible_is_not_set_aside(run):
    """The model answered the empty cell with "illegible" instead of "empty".
    The title printed large on the body is looked for before the sheet is set
    aside - and found, it is filed with a warning."""
    result, _struct = run(description="", illegible=["description"],
                          recovery_replies=['{"title": "GENERAL ARRANGEMENT\\nUNIT 04"}'])

    assert result["status"] == "ok"
    title = result["final"]["title_block_structured"]
    assert title["description"] == "GENERAL ARRANGEMENT\nUNIT 04"
    assert "description" not in title["illegible_fields"]
    [recovery] = [w for w in result["final"]["warnings"]
                  if w["code"] == "title_recovered_from_body"]
    assert recovery["severity"] == "warning"
    assert result["stages"]["6b_title_recovery"]["triggered_by"] == "description named illegible"


def test_with_no_title_on_the_body_either_the_sheet_is_kept_for_review(run):
    """The title is one of four key fields. With it the only one missing — and
    nothing to recover it from — the sheet is filed for a person to settle
    (نیازمند بررسی), not set aside; only all four missing sets aside."""
    result, _struct = run(description="", illegible=["description"],
                          recovery_replies=['{"title": ""}'] * 4)

    assert result["status"] == "ok"
    assert C.KEY_FIELD_MISSING in {w["code"] for w in result["final"]["warnings"]}


def test_three_missing_key_fields_are_still_filed_for_review(run):
    """Recovery is still attempted for the blank title; with the revision and an
    item number also unreadable three of the four are missing, but the drawing
    number is readable so the sheet can be filed — kept for review, not set
    aside. Only all four missing (no drawing number) sets a sheet aside."""
    result, _struct = run(description="",
                          illegible=["description", "revision", "item_number"],
                          recovery_replies=['{"title": ""}'])

    assert result["status"] == "ok"
    assert C.KEY_FIELD_MISSING in {w["code"] for w in result["final"]["warnings"]}


def test_the_recovery_attempt_is_recorded_in_the_stage_trace(run):
    result, _struct = run(description="TITLE",
                          recovery_replies=['{"title": "GENERAL ARRANGEMENT"}'])

    stage = result["stages"]["6b_title_recovery"]
    assert stage["triggered_by"] == "TITLE"
    assert stage["recovered"] == "GENERAL ARRANGEMENT"
    assert stage["meta"]["ok"] is True


# ─── When it cannot find one ─────────────────────────────────────────────────

def test_a_sheet_with_no_title_anywhere_is_filed_with_a_warning_not_a_guess(run):
    """A cover sheet that genuinely carries no title is a real outcome. The
    field stays empty and the sheet stays `ok` — inventing a title would put a
    fabricated description into the archive's most-read column."""
    result, _struct = run(description="", recovery_replies=['{"title": ""}'])

    assert result["status"] == "ok"
    assert result["final"]["title_block_structured"]["description"] == ""
    [missing] = [w for w in result["final"]["warnings"] if w["code"] == "title_missing"]
    assert "none could be read from the sheet body" in missing["message"]
    assert missing["severity"] == "info"


def test_a_placeholder_answer_is_rejected_and_retried(run):
    """The model answering "TITLE" is not an answer. A warmer retry may pick a
    different candidate off the sheet, so it is worth spending — but only up to
    the end of the temperature schedule."""
    result, struct = run(description="", recovery_replies=[
        '{"title": "TITLE"}',            # placeholder: rejected
        '{"title": "GENERAL ARRANGEMENT"}',   # accepted
    ])

    assert result["final"]["title_block_structured"]["description"] == \
        "GENERAL ARRANGEMENT"
    assert result["stages"]["6b_title_recovery"]["meta"]["attempts"] == 2
    # Text, title block, two recovery calls, then the reference refinement.
    assert struct.call_count == 5


def test_recovery_stops_at_the_end_of_the_temperature_schedule(run):
    """Unbounded retrying would hang the sheet rather than file it. The schedule
    is the bound, and it is the same one every other structuring call uses."""
    result, _struct = run(description="", recovery_replies=['{"title": "TITLE"}'])

    attempts = result["stages"]["6b_title_recovery"]["meta"]["attempts"]
    assert attempts == len(core.STRUCT_TEMPERATURE_SCHEDULE)
    assert result["status"] == "ok"


# ─── The prompt itself ───────────────────────────────────────────────────────

def test_the_recovery_call_sends_no_image(run):
    """The words were already OCR'd at stage 4. Re-sending an A0 crop to read
    text we are holding is the expensive way to ask a cheap question, and this
    runs on every cover sheet in the archive."""
    _result, struct = run(description="",
                          recovery_replies=['{"title": "GENERAL ARRANGEMENT"}'])

    recovery_call = _recovery_call(struct)
    serialised = json.dumps(recovery_call["messages"], ensure_ascii=False)
    assert "image_url" not in serialised
    assert "data:image" not in serialised


def test_the_recovery_call_is_given_the_sheet_body_text(run):
    _result, struct = run(description="",
                          recovery_replies=['{"title": "GENERAL ARRANGEMENT"}'])

    serialised = json.dumps(_recovery_call(struct)["messages"], ensure_ascii=False)
    sample = str(DEFAULT_OCR_ELEMENTS[0].get("text") or "")[:12]
    assert sample and sample in serialised
