"""Stage 6c: one model call over the finished extraction.

It runs on every sheet, and that is the design. The retry loop in
`structure_title_block` fires only when validation raises a problem, and the
faults this pass exists for raise nothing at all — a reference that is merely
WRONG, an item number nobody noticed was missing, a BOM header read off by one.
They validate, they store, and nothing downstream ever learns.

JSON in, JSON out. It corrects an extraction; it does not re-read the sheet.

What is tested here is mostly what it REFUSES to do. A correcting pass that can
also lose data is worse than no pass at all, because the output still looks like
a clean extraction — so each field has its own guarantee, and they are not the
same guarantee:

    references      may not shrink
    items           may not shrink, but may GROW — that is the point
    BOM, revisions  rows and columns may be rebuilt, but every number and code
                    must come back unchanged
    other texts     the spelling of words, and nothing else
    key fields      never touched: the drawing number, revision, title and sheet
                    number are not even part of the answer
"""
from __future__ import annotations

import json

import pytest

from app.pipeline import core
from tests.fakes import FakeChatClient

pytestmark = pytest.mark.integration


REFERENCES = [
    {"drawing_number": "34-04-01-M-U4-502",
     "drawing_number_raw": "34-04-01-M-U4-502", "description": "SHEET 2"},
    {"drawing_number": "Z4-503",
     "drawing_number_raw": "Z4-503", "description": "SHEET 3"},
]

TITLE_BLOCK = {
    "drawing_number": "34-04-01-M-U4-501",
    "drawing_number_core": "34-04-01-M-U4-501",
    "sheet_number": "",
    "description": "COOLING WATER PIPING LAYOUT",
    "revision": "A",
}

TEXT = {
    "reference_dwg": REFERENCES,
    "item_number": ["02.M.02"],
    "other_texts": ["GENERAL NOTES", "UNIT: 02.M.07"],
    "bill_of_material": [{"ITEM": "1", "OTY": "24"}],
    "revision_list": [{"revision": "A", "date": "2019"}],
}


@pytest.fixture()
def refine(monkeypatch):
    """Run the pass against chosen model replies."""
    def _run(replies, title_block=None, text=None):
        client = FakeChatClient(replies)
        monkeypatch.setattr(core, "struct_client", client)
        corrections, meta = core.refine_extraction(
            dict(title_block or TITLE_BLOCK),
            json.loads(json.dumps(text if text is not None else TEXT)))
        return corrections, meta, client
    return _run


def reply(**fields) -> str:
    body = {"reference_dwg": REFERENCES, "item_number": ["02.M.02"],
            "bill_of_material": TEXT["bill_of_material"], "notes": []}
    body.update(fields)
    return json.dumps(body, ensure_ascii=False)


# ─── It sends JSON, and only JSON ────────────────────────────────────────────

def test_no_image_is_sent(refine):
    """It corrects an extraction; it does not re-read the drawing. An image in
    this payload is cost with nothing to buy — the passes that needed the crops
    already had them."""
    _c, _m, client = refine([reply()])

    serialised = json.dumps(client.calls[-1]["messages"], ensure_ascii=False)
    assert "image_url" not in serialised
    assert "data:image" not in serialised


def test_everything_it_needs_to_do_its_jobs_is_sent(refine):
    """Each input is there because the pass that produced the field could not
    see it: `other_texts` is where a missed item number lives, the reference
    list as a whole is what resolves a shared prefix."""
    _c, _m, client = refine([reply()])

    sent = json.dumps(client.calls[-1]["messages"], ensure_ascii=False)
    assert "UNIT: 02.M.07" in sent, "the text where a missed item number lives"
    assert "Z4-503" in sent, "the row that needs its prefix"
    assert "34-04-01-M-U4-501" in sent, "this sheet's own number, the prefix prior"
    assert "OTY" in sent, "the BOM header to check"


# ─── References ──────────────────────────────────────────────────────────────

def test_a_partial_reference_is_completed_from_the_rest_of_the_table(refine):
    """"Z4-503" is not a drawing number, it is the tail of one, and the row
    above spells out the prefix that was dashed away."""
    corrected = [REFERENCES[0],
                 {"drawing_number": "34-04-01-M-Z4-503",
                  "drawing_number_raw": "Z4-503", "description": "SHEET 3"}]

    corrections, meta, _ = refine([reply(reference_dwg=corrected)])

    assert meta["ok"] is True
    assert [r["drawing_number"] for r in corrections["reference_dwg"]] == [
        "34-04-01-M-U4-502", "34-04-01-M-Z4-503"]
    assert corrections["reference_dwg"][1]["drawing_number_status"] == "ok"


def test_a_completion_that_changes_a_printed_character_is_refused(refine):
    """"Z4" printed, "U4" returned: the pass may add the prefix, never turn one
    character into another. The row keeps the number it had."""
    corrected = [REFERENCES[0],
                 {"drawing_number": "34-04-01-M-U4-503",
                  "drawing_number_raw": "Z4-503", "description": "SHEET 3"}]

    corrections, meta, _ = refine([reply(reference_dwg=corrected)])

    assert "reference_dwg" not in corrections
    assert any("Z4-503" in r for r in meta["refused"])


def test_a_reference_the_table_never_had_is_dropped(refine):
    invented = [*REFERENCES,
                {"drawing_number": "34-04-01-M-U4-777",
                 "drawing_number_raw": "34-04-01-M-U4-777", "description": "NEW"}]

    corrections, meta, _ = refine([reply(reference_dwg=invented)])

    assert "reference_dwg" not in corrections
    assert any("not a row of the table" in r for r in meta["refused"])


def test_a_reply_that_drops_references_is_refused(refine):
    """One row in, one row out. A shorter list is the silent loss this pass
    exists to prevent, arriving by another route."""
    corrections, meta, _ = refine([reply(reference_dwg=[REFERENCES[0]])])

    assert meta["ok"] is False
    assert "refusing to lose references" in meta["error"]
    assert corrections == {}


def test_two_rows_resolving_to_one_drawing_is_a_success_not_a_loss(refine):
    """The guard is checked against what the MODEL returned, before our own
    de-duplication — otherwise collapsing two abbreviations of one reference,
    which is correct, trips it."""
    both = [{"drawing_number": "34-04-01-M-U4-503",
             "drawing_number_raw": "Z4-503", "description": "SHEET 3"},
            {"drawing_number": "34-04-01-M-U4-503",
             "drawing_number_raw": "-503", "description": "SHEET 3"}]

    corrections, meta, _ = refine([reply(reference_dwg=both)])

    assert meta["ok"] is True
    assert len(corrections["reference_dwg"]) == 1


def test_the_raw_cell_is_carried_through(refine):
    """It is the audit trail — what the sheet actually says — and a pass that
    "improves" it destroys the only evidence of what was read."""
    corrected = [REFERENCES[0],
                 {"drawing_number": "34-04-01-M-U4-503",
                  "drawing_number_raw": "Z4-503", "description": "x"}]

    corrections, _m, _ = refine([reply(reference_dwg=corrected)])

    assert corrections["reference_dwg"][1]["drawing_number_raw"] == "Z4-503"


# ─── Item numbers: the field most often lost ─────────────────────────────────

def test_an_item_number_found_in_the_text_is_added(refine):
    """The whole reason the pass is given `other_texts`. The title-block pass
    sees one crop, so an item printed anywhere else was invisible to the field's
    own arbiter."""
    corrections, meta, _ = refine([reply(item_number=["02.M.02", "02.M.07"])])

    assert corrections["item_number"] == ["02.M.02", "02.M.07"]
    assert any("items(+1)" in c for c in meta["changed"])


def test_the_item_list_can_never_shrink(refine):
    """A model that omits half the list must not cost us the half it omitted,
    so the answer is merged with what went in rather than replacing it."""
    corrections, meta, _ = refine([reply(item_number=[])])

    assert "item_number" not in corrections, "an empty answer changes nothing"
    assert meta["ok"] is True


def test_a_recovered_item_is_merged_not_substituted(refine):
    corrections, _m, _ = refine([reply(item_number=["AB12"])])

    assert corrections["item_number"] == ["02.M.02", "AB12"]


# ─── BOM: rows and columns ───────────────────────────────────────────────────

def test_a_misread_bom_header_is_corrected(refine):
    """A misread header becomes a key on every row, and one wrong key is a
    column of data nobody can find again."""
    fixed = [{"ITEM": "1", "QTY": "24"}]

    corrections, meta, _ = refine([reply(bill_of_material=fixed)])

    assert corrections["bill_of_material"] == fixed
    assert corrections["bill_of_material_columns"] == ["ITEM", "QTY"]
    assert any(c.startswith("bom") for c in meta["changed"])


WRAPPED_BOM = [
    {"ITEM": "1", "DESCRIPTION": "PIPE, SEAMLESS", "QTY": "24"},
    {"ITEM": "", "DESCRIPTION": "8\" SCH40", "QTY": ""},
    {"ITEM": "2", "DESCRIPTION": "ELBOW 90 DEG", "QTY": "6"},
]


def test_a_wrapped_description_is_merged_into_its_row(refine):
    """The second line of a long description came out as a row of its own. The
    pass sees the whole table and puts it back; every number is conserved."""
    merged = [{"ITEM": "1", "DESCRIPTION": "PIPE, SEAMLESS 8\" SCH40", "QTY": "24"},
              {"ITEM": "2", "DESCRIPTION": "ELBOW 90 DEG", "QTY": "6"}]
    text = {**TEXT, "bill_of_material": WRAPPED_BOM}

    corrections, meta, _ = refine([reply(bill_of_material=merged)], text=text)

    assert corrections["bill_of_material"] == merged
    assert "bom(3->2 rows)" in meta["changed"]


def test_a_cell_in_the_wrong_column_is_moved_back(refine):
    shifted = [{"ITEM": "1", "DESCRIPTION": "24", "QTY": "PIPE"}]
    fixed = [{"ITEM": "1", "DESCRIPTION": "PIPE", "QTY": "24"}]
    text = {**TEXT, "bill_of_material": shifted}

    corrections, _m, _ = refine([reply(bill_of_material=fixed)], text=text)

    assert corrections["bill_of_material"] == fixed


def test_the_column_order_is_the_sheets(refine):
    """The rows are stored as JSONB, which keeps an object's keys sorted by
    length; the order the pass gives is what the table is shown in."""
    text = {**TEXT, "bill_of_material": [{"QTY": "24", "ITEM": "1"}],
            "bill_of_material_columns": ["QTY", "ITEM"]}

    corrections, _m, _ = refine(
        [reply(bill_of_material=[{"ITEM": "1", "QTY": "24"}],
               bill_of_material_columns=["ITEM", "QTY"])], text=text)

    assert corrections["bill_of_material_columns"] == ["ITEM", "QTY"]


@pytest.mark.parametrize("answer, why", [
    ([{"ITEM": "1", "QTY": "42"}], "a quantity changed"),
    ([{"ITEM": "1", "QTY": "24"}, {"ITEM": "2", "QTY": "6"}], "a row invented"),
    ([{"ITEM": "1", "QTY": ""}], "a quantity lost"),
    ([], "the table emptied"),
])
def test_a_repair_that_changes_a_number_is_refused(refine, answer, why):
    """Structure and spelling are the pass's to fix; the numbers are the facts
    the table exists to carry. An answer that alters one is not taken at all."""
    text = {**TEXT, "bill_of_material": [{"ITEM": "1", "QTY": "24"}]}

    corrections, meta, _ = refine([reply(bill_of_material=answer)], text=text)

    assert "bill_of_material" not in corrections, why
    assert meta["ok"] is True
    assert any(r.startswith("bill of material") for r in meta["refused"])


def test_a_bom_left_as_it_was_is_not_a_change(refine):
    corrections, meta, _ = refine([reply()])

    assert "bill_of_material" not in corrections
    assert meta["ok"] is True


# ─── The revision table: rows and columns ────────────────────────────────────

REVISION_ROWS = [
    {"revision": "A", "date": "2019-03-11", "description": "ISSUED FOR", "by": "MR"},
    {"revision": "", "date": "", "description": "CONSTRUCTION", "by": ""},
    {"revision": "12", "date": "2021-08-02", "description": "ROUTING REVISED", "by": "SK"},
]


def test_a_wrapped_revision_row_is_merged(refine):
    merged = [{"revision": "A", "date": "2019-03-11",
               "description": "ISSUED FOR CONSTRUCTION", "by": "MR"},
              REVISION_ROWS[2]]
    text = {**TEXT, "revision_list": REVISION_ROWS}

    corrections, meta, _ = refine([reply(revision_list=merged)], text=text)

    assert corrections["revision_list"] == merged
    assert "revision_list(3->2 rows)" in meta["changed"]


@pytest.mark.parametrize("change", ["revision", "date"])
def test_a_revision_code_or_date_is_never_changed(refine, change):
    altered = [dict(r) for r in REVISION_ROWS]
    altered[2][change] = "13" if change == "revision" else "2021-08-03"
    text = {**TEXT, "revision_list": REVISION_ROWS}

    corrections, meta, _ = refine([reply(revision_list=altered)], text=text)

    assert "revision_list" not in corrections
    assert any(r.startswith("revision table") for r in meta["refused"])


# ─── Free text: spelling, and only spelling ──────────────────────────────────

def test_a_misspelt_word_in_the_notes_is_corrected(refine):
    """The OCR wrote an H for an M. Nothing earlier fixed "harks"."""
    text = {**TEXT, "other_texts": ["GENERAL NOTES", "ALL MATCH harks TO BE PUNCHED"]}

    corrections, meta, _ = refine(
        [reply(other_texts_corrections=[{"index": 1, "text": "ALL MATCH MARKS TO BE PUNCHED"}])],
        text=text)

    assert corrections["other_texts"] == ["GENERAL NOTES", "ALL MATCH MARKS TO BE PUNCHED"]
    assert "texts(1)" in meta["changed"]


def test_every_note_is_sent_with_its_index(refine):
    _c, _m, client = refine([reply()])

    sent = json.loads(client.calls[-1]["messages"][1]["content"])
    assert sent["other_texts"] == [{"index": 0, "text": "GENERAL NOTES"},
                                   {"index": 1, "text": "UNIT: 02.M.07"}]


@pytest.mark.parametrize("fix", [
    {"index": 1, "text": "UNIT: 02.M.09"},             # a code changed
    {"index": 1, "text": "SEE THE VENDOR MANUAL FOR ALL DETAILS"},  # rewritten
    {"index": 7, "text": "GENERAL NOTES"},             # no such entry
    {"index": "1", "text": "UNIT: 02.M.07"},           # not an index
])
def test_a_text_correction_that_is_not_a_spelling_fix_is_refused(refine, fix):
    corrections, meta, _ = refine([reply(other_texts_corrections=[fix])])

    assert "other_texts" not in corrections
    assert meta["ok"] is True


# ─── The key fields are never part of the answer ─────────────────────────────

def test_the_revision_is_never_filled_or_changed(refine):
    """The revision transfer is gone. An empty REV box stays empty, whatever
    the revision table says and whatever the model answers."""
    empty_rev = {**TITLE_BLOCK, "revision": ""}

    corrections, meta, _ = refine([reply(revision="B")], title_block=empty_rev)

    assert "revision" not in corrections
    assert not any("revision=" in c for c in meta["changed"])


def test_the_sheet_number_is_never_filled_from_the_title(refine):
    titled = {**TITLE_BLOCK, "description": "PIPING LAYOUT SHEET 32 OF 33"}

    corrections, _m, _ = refine([reply(sheet_number="032")], title_block=titled)

    assert "sheet_number" not in corrections


def test_the_key_fields_are_sent_as_locked_context(refine):
    _c, _m, client = refine([reply()])

    sent = json.loads(client.calls[-1]["messages"][1]["content"])
    assert sent["title_block"]["drawing_number"] == "34-04-01-M-U4-501"
    assert "THE KEY FIELDS ARE LOCKED" in core.EXTRACTION_REFINE_SYSTEM_PROMPT
    for key in ('"revision": ""', '"sheet_number": ""'):
        assert key not in core.EXTRACTION_REFINE_SYSTEM_PROMPT.split("=== 1.")[0]


def test_a_title_naming_its_sheet_is_no_reason_to_call_on_an_empty_sheet(refine):
    """The pass used to be called for such a sheet to fill its sheet number.
    Nothing is filled from a title any more, so an otherwise empty sheet costs
    nothing."""
    empty = {"reference_dwg": [], "item_number": [], "other_texts": [],
             "bill_of_material": [], "revision_list": []}
    titled = {**TITLE_BLOCK, "description": "GENERAL ARRANGEMENT SHEET 32 OF 33"}

    corrections, meta, client = refine([reply()], title_block=titled, text=empty)

    assert client.call_count == 0
    assert meta["skipped"] == "nothing to refine"


def test_the_items_already_in_the_title_block_are_sent_too(refine):
    """The pass is told never to drop a value it was given, and it can only
    avoid re-finding one it can see."""
    with_items = {**TITLE_BLOCK, "item_number": ["01.IN.01"]}

    _c, _m, client = refine([reply()], title_block=with_items)

    sent = json.loads(client.calls[-1]["messages"][1]["content"])
    assert sent["item_number"] == ["01.IN.01", "02.M.02"]


# ─── Failure is never destructive ────────────────────────────────────────────

def test_a_model_outage_changes_nothing(refine):
    """Non-fatal by construction. A sheet is not worth failing over a review
    step, and the extraction it already has is worth more than nothing."""
    corrections, meta, _ = refine([RuntimeError("APIConnectionError: refused")])

    assert meta["ok"] is False
    assert corrections == {}


def test_a_reply_that_is_not_an_object_changes_nothing(refine):
    corrections, meta, _ = refine(['"just a string"'])

    assert meta["ok"] is False
    assert corrections == {}


def test_the_pass_can_be_turned_off(monkeypatch, refine):
    monkeypatch.setattr(core, "EXTRACTION_REFINE_ENABLED", False)

    corrections, meta, client = refine([reply()])

    assert corrections == {}
    assert meta["skipped"] == "disabled"
    assert client.call_count == 0


def test_an_empty_sheet_costs_no_model_call(refine):
    empty = {"reference_dwg": [], "item_number": [], "other_texts": [],
             "bill_of_material": [], "revision_list": []}

    corrections, meta, client = refine([reply()], text=empty)

    assert corrections == {}
    assert meta["skipped"] == "nothing to refine"
    assert client.call_count == 0


def test_the_title_block_prompt_does_not_take_the_sheet_number_from_the_title():
    """If the first model fills it from the description, the value looks read
    and nobody is ever told. It is read from its own box or not at all."""
    assert "Never take it from the title/description line" in core.TITLE_BLOCK_SYSTEM_PROMPT
