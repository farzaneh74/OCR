"""Item tables printed sideways, and the file name the scan came in with.

dots.mocr reads text the way it lies, so a table turned 90 degrees to fit the
narrow strip beside the title block came back garbled - and the item numbers in
it, the most valuable field on the sheet after the three key ones, were lost.
The strip is now read turned each way as well, and a turned reading that finds
item-table content reaches the title block pass twice over: shown to it as a
labelled rotated strip, and its item numbers handed over as candidates.

The file name is the other new input. It often IS the drawing's number, which
makes it a free second opinion on the most important field - offered to the
model as a hint, and checked against what it read, but never a source.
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
    SAMPLE_DRAWING_NUMBER,
    FakeChatClient,
    FakeDetector,
    fake_struct_client,
    synthetic_sheet,
)

pytestmark = pytest.mark.integration


AS_LAID = json.dumps(DEFAULT_OCR_ELEMENTS, ensure_ascii=False)
# What sideways text reads as when the OCR takes it as it lies.
GARBLED = json.dumps([{"bbox": [0, 0, 40, 400], "category": "Text", "text": "l1 !| ; ,"}])
# The same strip read the right way up: an item table.
ITEM_TABLE = json.dumps([{
    "bbox": [0, 0, 400, 90], "category": "Table",
    "text": "<table><tr><td>ITEM NO</td><td>DESCRIPTION</td></tr>"
            "<tr><td>02.M.02</td><td>PUMP</td></tr>"
            "<tr><td>02.M.07</td><td>VALVE</td></tr></table>"}])


class APIConnectionError(Exception):
    """Named like the OpenAI client's, which is what marks an outage."""


@pytest.fixture()
def sheet() -> Image.Image:
    return Image.open(io.BytesIO(synthetic_sheet(SAMPLE_DRAWING_NUMBER)))


@pytest.fixture()
def run(monkeypatch, sheet):
    """ocr_text mode, where the strip beside the title block is its own band.

    The OCR is answered in call order: the title block, the band above, the
    band to the left, then each turned reading of the left band, then the text
    regions.
    """
    def _run(ocr_replies, *, rotations=("cw", "ccw"), yolo=None, struct=None,
             source_filename=None):
        monkeypatch.setattr(core, "TITLE_BLOCK_MODE", "ocr_text")
        monkeypatch.setattr(core, "SIDE_STRIP_ROTATIONS", tuple(rotations))
        monkeypatch.setattr(core, "SIDE_STRIP_BANDS", ("left",))
        ocr = FakeChatClient(ocr_replies)
        struct = struct or fake_struct_client()
        monkeypatch.setattr(core, "detect_regions", yolo or FakeDetector())
        monkeypatch.setattr(core, "ocr_client", ocr)
        monkeypatch.setattr(core, "struct_client", struct)
        result = core.process_image("sheet.png", image=sheet, stem="sideways",
                                    source_filename=source_filename)
        return result, ocr, struct
    return _run


def left_band(result):
    regions = result["stages"]["3_ocr_title_block"]["context_regions"]
    return next(r for r in regions if r["name"] == "left")


def title_texts(struct):
    """Every text part of the title block pass's request."""
    for call in struct.calls:
        if call["messages"][0]["content"] == core.TITLE_BLOCK_SYSTEM_PROMPT:
            return [p["text"] for p in call["messages"][1]["content"] if p.get("type") == "text"]
    raise AssertionError("the title block pass was never called")


# ─── The strip beside the title block ────────────────────────────────────────

def test_a_sideways_item_table_reaches_the_title_block_pass(run):
    result, _ocr, struct = run([AS_LAID, AS_LAID, GARBLED, ITEM_TABLE, GARBLED, AS_LAID])

    assert result["status"] == "ok"
    assert left_band(result)["sideways"]["kept"] == "cw"

    texts = title_texts(struct)
    # Shown as a labelled rotated strip...
    assert any(t.startswith("ROTATED STRIP") and "02.M.07" in t for t in texts)
    # ...and its item numbers handed over as candidates the pass must rule out
    # before it may drop them.
    candidates = next(t for t in texts if t.startswith("ITEM NUMBERS READ ELSEWHERE"))
    assert "02.M.07" in candidates

    final = result["final"]
    assert "02.M.07" in final["text_structured"]["item_number"]
    warning = next(w for w in final["warnings"] if w["code"] == C.SIDEWAYS_TEXT_READ)
    assert warning["severity"] == "info"
    assert warning["params"]["items"] == ["02.M.02", "02.M.07"]


def test_the_turned_image_is_sent_but_never_stored(run):
    """The stage record goes into a JSON column; a PIL image in it is a crash."""
    result, _o, _s = run([AS_LAID, AS_LAID, GARBLED, ITEM_TABLE, GARBLED, AS_LAID])

    band = left_band(result)
    assert "crop" not in band
    assert "crop" not in band["rotated"]
    json.dumps(result["stages"]["3_ocr_title_block"])


def test_a_turned_reading_that_finds_no_table_is_dropped(run):
    """A strip of ordinary horizontal text, turned, reads as noise. Nothing is
    added to the request and nothing is said."""
    result, ocr, struct = run([AS_LAID, AS_LAID, AS_LAID, GARBLED, GARBLED, AS_LAID])

    assert left_band(result)["sideways"]["kept"] is None
    assert not any(t.startswith("ROTATED STRIP") for t in title_texts(struct))
    assert all(w["code"] != C.SIDEWAYS_TEXT_READ for w in result["final"]["warnings"])
    # Both directions were tried: 3 bands and blocks + 2 turned + 2 text regions.
    assert ocr.call_count == 7


def test_the_extra_reads_can_be_switched_off(run):
    _result, ocr, struct = run([AS_LAID], rotations=())

    assert ocr.call_count == 5
    assert not any(t.startswith("ROTATED STRIP") for t in title_texts(struct))


def test_a_band_the_ocr_could_not_read_is_not_turned(run):
    """Turning a region nothing could read will not make it readable. The left
    band's three OCR attempts come back empty and so does its VLM fallback -
    the first structuring call - before the rest of the sheet reads normally."""
    payload = fake_struct_client().responses[0]
    result, _ocr, _s = run([AS_LAID, AS_LAID, "", "", "", AS_LAID],
                           struct=FakeChatClient(["", payload]))

    assert left_band(result)["meta"]["ok"] is False
    assert "sideways" not in left_band(result)


def test_an_ocr_server_that_goes_away_mid_strip_requeues_the_sheet(run):
    """An outage, not an unreadable strip: raised at once, rather than spending
    the rest of the retry schedule on a sheet that is going back on the queue."""
    down = APIConnectionError("Connection error.")

    with pytest.raises(core.ModelServerUnavailable):
        run([AS_LAID, AS_LAID, GARBLED, down])


# ─── Text regions shaped like a turned table ─────────────────────────────────

def test_a_tall_text_region_is_read_turned_and_marked_for_the_text_pass(run):
    """A region much taller than it is wide is the shape of a table rotated to
    fit a strip. Its turned reading goes to stage 5 beside the original."""
    yolo = FakeDetector([
        {"label": "title_block", "conf": 0.94, "box": [0.700, 0.780, 0.985, 0.970]},
        {"label": "text", "conf": 0.88, "box": [0.620, 0.100, 0.660, 0.700]},
    ])
    # title block, above, left, left turned (noise), the tall region, it turned.
    result, _ocr, struct = run([AS_LAID, AS_LAID, AS_LAID, GARBLED, GARBLED, ITEM_TABLE],
                               rotations=("cw",), yolo=yolo)

    assert result["stages"]["4_ocr_text"]["sideways"] == [0]
    text_call = next(c for c in struct.calls
                     if c["messages"][0]["content"] == core.TEXT_STRUCTURE_SYSTEM_PROMPT)
    sent = text_call["messages"][1]["content"]
    assert '"rotated": "cw"' in sent
    assert "02.M.07" in sent


# ─── Scoring and the helpers ─────────────────────────────────────────────────

def test_an_item_table_outscores_the_same_strip_read_as_noise():
    table, relevant = core._sideways_score(json.loads(ITEM_TABLE))
    noise, noise_relevant = core._sideways_score(json.loads(GARBLED))

    assert relevant and not noise_relevant
    assert table > noise


@pytest.mark.parametrize("text, items", [
    ("ITEM NO 02.M.02 02.M.07", ["02.M.02", "02.M.07"]),
    ("01.IN.01 14.P.03.A", ["01.IN.01", "14.P.03.A"]),
    ("DATE 12.03.98 WEIGHT 1.5 ST37 DN50", []),     # dates, decimals, grades: not items
])
def test_only_values_that_can_only_be_items_are_handed_over(text, items):
    assert core.sideways_item_numbers([{"text": text}]) == items


# ─── The original file name ──────────────────────────────────────────────────

@pytest.mark.parametrize("name, number", [
    ("34-04-01-M-U4-501-003_B.tif", "340401MU4501"),
    ("340401MU4501003B.tif", "340401MU4501"),
    ("scan 2023 34 04 01 M U4 501.png", "340401MU4501"),
    ("C:/scans/unit-04/34.04.01.S.Z4.010 rev A.tif", "340401SZ4010"),
    ("IMG_0042.tif", ""),
    ("", ""),
    (None, ""),
])
def test_a_drawing_number_is_found_in_a_file_name_by_its_shape(name, number):
    assert core.drawing_number_in_filename(name) == number


def test_a_file_name_naming_the_same_drawing_says_nothing(run):
    result, _o, struct = run([AS_LAID], rotations=(),
                             source_filename="34-04-01-M-U4-501-003_B.tif")

    assert all(w["code"] != C.FILENAME_MISMATCH for w in result["final"]["warnings"])
    assert any(t.startswith("ORIGINAL FILE NAME") and "34-04-01-M-U4-501-003_B.tif" in t
               for t in title_texts(struct))


def test_a_file_name_naming_another_drawing_is_reported_never_followed(run):
    result, _o, _s = run([AS_LAID], rotations=(),
                         source_filename="34-04-01-M-U4-777.tif")

    title = result["final"]["title_block_structured"]
    assert title["drawing_number"] == SAMPLE_DRAWING_NUMBER
    [warning] = [w for w in result["final"]["warnings"] if w["code"] == C.FILENAME_MISMATCH]
    assert warning["params"] == {"filename": "34-04-01-M-U4-777.tif",
                                 "filename_number": "34-04-01-M-U4-777",
                                 "read_number": SAMPLE_DRAWING_NUMBER}


def test_no_file_name_no_hint():
    title = {"is_readable": True, "drawing_number_core": SAMPLE_DRAWING_NUMBER}

    assert core.filename_warnings(title, None) == []
    assert core.filename_warnings(title, "IMG_0042.tif") == []
