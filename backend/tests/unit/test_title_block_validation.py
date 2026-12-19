"""`validate_title_block` — the gate between the model and the archive.

The structuring model is re-prompted for as long as this function returns
problems, and whatever it returns with an empty problem list is what gets
written to the database. That makes the *empty* problem list the dangerous
return value: it says "this reading is good enough to keep forever".

So each test here asks one of two questions — does a bad reading raise a
problem, and does a good reading survive untouched — and the section at the
bottom documents a case where the answer to the first one is currently no.
"""
import pytest

from app.pipeline.core import TITLE_BLOCK_KEYS, title_block_notes, validate_title_block

pytestmark = pytest.mark.unit

CANONICAL = "34-04-01-M-U4-501"


def readable(**overrides) -> dict:
    """A title block the model read successfully, before any override."""
    block = {
        "is_readable": True,
        "unreadable_reason": "",
        "drawing_number": CANONICAL,
        "sheet_number": "",
        "revision": "A2",
        "size": "A1",
        "scale": "1:50",
        "description": "COOLING WATER PIPING LAYOUT, UNIT 4",
        "item_number": ["02.M.02"],
        "contractor": "italianpiantic",
    }
    block.update(overrides)
    return block


# ─── A good reading is left alone ────────────────────────────────────────────
def test_a_clean_title_block_raises_nothing_and_keeps_every_field():
    """The re-prompt loop only ends when this list is empty. A validator that
    invented problems for a correct reading would spin the structuring model
    through its whole temperature schedule on every single sheet."""
    out, problems = validate_title_block(readable())
    assert problems == []
    assert out["drawing_number"] == CANONICAL
    assert out["drawing_number_core"] == CANONICAL
    assert out["revision"] == "A2"
    assert out["size"] == "A1"
    assert out["item_number"] == ["02.M.02"]
    assert out["drawing_number_status"] == "ok"


def test_persian_text_is_trimmed_but_never_otherwise_touched():
    """Descriptions and contractor names are Persian in most of this archive and
    are the text the search index is built from. Any normalisation beyond
    stripping whitespace would change what operators can search for."""
    persian = "نقشه لوله‌کشی آب خنک‌کننده واحد ۴"
    out, problems = validate_title_block(
        readable(description=f"  {persian}  ", contractor="  ایتالیان پیانتیک  "))
    assert problems == []
    assert out["description"] == persian
    assert out["contractor"] == "ایتالیان پیانتیک"


def test_every_expected_key_comes_back_even_when_the_model_omitted_it():
    """The result is written to a JSON column and read by the record page and by
    the graph builder. A key that is simply absent is a KeyError on somebody's
    screen rather than an empty field they could fill in."""
    out, _ = validate_title_block({"is_readable": True, "drawing_number": CANONICAL})
    assert set(TITLE_BLOCK_KEYS) <= set(out)


# ─── drawing number and sheet number are reconciled ──────────────────────────
def test_a_sheet_number_glued_onto_the_drawing_number_is_recovered():
    """The model is asked for the two separately and often answers with the
    fifteen-character number in the drawing_number box and nothing in the sheet
    box. Both fields have to end up right, because the tree is built from the
    core and the natural key from the pair."""
    out, problems = validate_title_block(
        readable(drawing_number=f"{CANONICAL}-003", sheet_number=""))
    assert problems == []
    assert out["drawing_number_core"] == CANONICAL
    assert out["sheet_number"] == "003"
    assert out["drawing_number"] == f"{CANONICAL}-003"


def test_two_different_sheet_numbers_on_one_sheet_is_reported():
    """If the sheet box says 004 and the number itself ends in 003, one of the
    two was misread and there is no way to tell which. Picking one silently
    files the sheet under a document that may already hold a different sheet."""
    out, problems = validate_title_block(
        readable(drawing_number=f"{CANONICAL}-003", sheet_number="004"))
    assert any("contradicts" in p for p in problems)


def test_a_non_standard_drawing_number_is_kept_whole_and_not_sent_back():
    """A number that does not follow GS-Y-00 is a legitimate reading of a sheet
    from another numbering scheme, not a mistake. Re-prompting over it only
    pressed the model to invent a standard-looking number; it is kept exactly as
    read, grouped by the standard's positions, and filed in the tree by them."""
    out, problems = validate_title_block(readable(drawing_number="ITP-77/B"))
    assert problems == []
    assert out["drawing_number_status"] == "off_standard"
    assert out["drawing_number_raw"] == "ITP-77/B"
    assert out["drawing_number"] == "IT-P7-7B"


def test_a_number_off_the_standard_with_the_sheet_run_on_is_not_given_it_twice():
    out, _ = validate_title_block(readable(drawing_number="ITP-77-B-3", sheet_number="3"))
    assert (out["drawing_number_core"], out["sheet_number"], out["drawing_number"]) == (
        "IT-P7-7B", "3", "IT-P7-7B-3")


@pytest.mark.parametrize("value", ["", "---"])
def test_a_missing_drawing_number_is_sent_back_to_be_looked_for(value):
    """Every sheet prints one, and a sheet without one is set aside: before
    that, the model is sent back to look for it, and only for it."""
    out, problems = validate_title_block(readable(drawing_number=value))
    assert out["drawing_number"] == ""
    assert any('"drawing_number" is empty' in p for p in problems)


def test_no_letter_in_the_title_block_number_is_turned_into_a_digit():
    """The sheet's own number is one of the three key fields: copied, never
    corrected. A digit printed at the department position stays a digit."""
    out, problems = validate_title_block(readable(drawing_number="34-05-25-4-PE-805"))
    assert problems == []
    assert out["drawing_number"] == "34-05-25-4-PE-805"
    assert out["drawing_number_status"] == "off_standard"


def test_a_sheet_number_too_long_to_be_one_is_reported_and_dropped():
    """Keeping it would put it into the natural key and create a document nobody
    can find. The problem sends the block back to the model instead."""
    out, problems = validate_title_block(readable(sheet_number="123456789"))
    assert any("sheet_number" in p for p in problems)
    assert out["sheet_number"] == ""


@pytest.mark.parametrize("sheet", ["AC2", "C02", "3", "003"])
def test_a_sheet_number_is_kept_exactly_as_printed(sheet):
    out, problems = validate_title_block(readable(sheet_number=sheet))
    assert problems == []
    assert out["sheet_number"] == sheet
    assert out["drawing_number"] == f"{CANONICAL}-{sheet}"


def test_a_letter_sheet_number_beside_a_digit_revision_is_no_trouble():
    """The revision/sheet check compares numbers. "AC2" is not one - and int()
    on it used to crash the whole sheet."""
    out, problems = validate_title_block(readable(sheet_number="AC2", revision="2"))
    assert problems == []
    assert (out["sheet_number"], out["revision"]) == ("AC2", "2")


@pytest.mark.parametrize("revision, expected", [
    ("0", "0"), (0, "0"), ("12", "12"), (13, "13"), ("A", "A"), ("a2", "A2"),
])
def test_zero_and_two_digit_revisions_are_real_revisions(revision, expected):
    """"0" is a revision in this archive, and so are "12" and "13". A JSON 0 used
    to vanish in `str(0 or "")`."""
    out, problems = validate_title_block(readable(revision=revision))
    assert problems == []
    assert out["revision"] == expected


def test_a_letter_with_two_digits_is_not_a_revision_code():
    """The order is "" < 0 ... 99 < A < A0..A9 < B: a letter carries ONE digit."""
    out, problems = validate_title_block(readable(revision="A12"))
    assert any("revision" in p for p in problems)
    assert out["revision"] == ""


def test_a_title_keeps_every_line():
    """Titles run to several lines, the UNIT line among them, and an item
    number written in the title stays in the title."""
    title = "UNIT:  HOT STRIP MILL\nMAIN DRIVE   FOUNDATION 02.M.02\n\nGENERAL ARRANGEMENT "
    out, problems = validate_title_block(readable(description=title))
    assert problems == []
    assert out["description"] == ("UNIT: HOT STRIP MILL\nMAIN DRIVE FOUNDATION 02.M.02\n"
                                  "GENERAL ARRANGEMENT")


# ─── The revision / sheet-number confusion ───────────────────────────────────
def test_a_revision_equal_to_the_sheet_number_is_reported_not_argued_with():
    """The archive's classic failure: "…-501-003" is read, the "003" is stripped
    off the number, and its last digit lands in the empty REV box. But sheet 1,
    revision 1 is also perfectly ordinary, and a re-prompt told to doubt a
    correct reading can only make it worse. So the model is not sent back: the
    title block warning names it, and a person looks.
    """
    out, problems = validate_title_block(
        readable(drawing_number=f"{CANONICAL}-003", sheet_number="003", revision="3"))
    assert problems == []
    assert out["revision"] == "3"
    assert any("equals the sheet number" in n for n in title_block_notes(out))


def test_a_digit_revision_that_is_not_the_sheet_number_is_believed():
    """Numbered revisions are real — they are the pre-approval issues. Only the
    coincidence with the sheet number is suspicious, so rejecting every digit
    would throw away a whole legitimate series."""
    out, problems = validate_title_block(
        readable(drawing_number=f"{CANONICAL}-003", sheet_number="003", revision="5"))
    assert problems == []
    assert out["revision"] == "5"


def test_a_two_character_revision_is_never_mistaken_for_a_sheet_number():
    """"A2" cannot have come out of a sheet-number box, so the suspicion rule
    must not fire on it even when the digits line up."""
    out, problems = validate_title_block(
        readable(drawing_number=f"{CANONICAL}-002", sheet_number="002", revision="A2"))
    assert problems == []
    assert out["revision"] == "A2"


def test_a_revision_code_the_archive_cannot_order_is_reported_and_cleared():
    """Keeping an unorderable code would put it in the version history at an
    arbitrary position. Clearing it and telling the model is the only way the
    right code ever gets read."""
    out, problems = validate_title_block(readable(revision="REV.B"))
    assert any("revision" in p for p in problems)
    assert out["revision"] == ""


def test_an_empty_rev_box_is_a_valid_answer():
    """First issues genuinely have no revision code. Demanding one teaches the
    model to invent "A" for every unrevised drawing in the archive."""
    out, problems = validate_title_block(readable(revision=""))
    assert problems == []
    assert out["revision"] == ""


# ─── Paper size ──────────────────────────────────────────────────────────────
@pytest.mark.parametrize("printed,expected", [
    ("A1", "A1"),
    ("A-1", "A1"),     # ruled with a dash on the sheet
    ("A 1", "A1"),
    ("A/1", "A1"),
    ("a1", "A1"),
    ("AO", "A0"),      # letter O read for zero
    ("AI", "A1"),
    ("AL", "A1"),
])
def test_the_way_a_paper_size_is_printed_does_not_change_the_size(printed, expected):
    """Sheets write A1 four different ways. Rejecting the decorated forms would
    send perfectly readable title blocks back through the retry loop and end up
    storing no size at all."""
    out, problems = validate_title_block(readable(size=printed))
    assert out["size"] == expected
    assert problems == []


def test_no_size_printed_is_a_real_answer_not_a_failure():
    """Plenty of drawings here never print a size. If "NONE" were rejected, the
    model would learn to guess one, and a guessed size is indistinguishable from
    a read one once it is in the database."""
    out, problems = validate_title_block(readable(size="NONE"))
    assert (out["size"], problems) == ("NONE", [])


def test_a_size_this_archive_does_not_use_is_cleared_and_reported():
    """"A7" is not a size any drawing in this archive is printed on, so it is a
    misreading of one that is. Storing it would make the size column untrustable
    for filtering."""
    out, problems = validate_title_block(readable(size="A7"))
    assert any("size" in p for p in problems)
    assert out["size"] == ""


# ─── The readability gate ────────────────────────────────────────────────────
def test_an_unreadable_title_block_is_emptied_rather_than_half_filled():
    """An answer in the old shape - `is_readable: false` and no list - means the
    whole block, and the fields it returned anyway are inventions. A
    half-invented title block is worse than an empty one: it looks complete, so
    nobody re-scans the sheet.
    """
    out, problems = validate_title_block(
        readable(is_readable=False, unreadable_reason="the block is torn away"))
    assert out["drawing_number"] == ""
    assert out["revision"] == ""
    assert out["description"] == ""
    assert out["drawing_number_status"] == "unreadable"
    assert problems == [], "no retry will help, so nothing is sent back to the model"


@pytest.mark.parametrize("field", ["drawing_number", "revision", "description"])
def test_an_illegible_key_field_makes_the_block_unreadable_and_is_not_kept(field):
    """Whatever the model wrote into a key field it says it could not read is a
    guess, and a guess is never stored. The fields it did read are kept for the
    person the sheet now goes to."""
    out, problems = validate_title_block(readable(illegible_fields=[field]))
    assert out["is_readable"] is False
    assert out[field] == ""
    assert out["contractor"] == "italianpiantic"
    assert problems == []


def test_an_illegible_secondary_field_is_blanked_and_the_block_stays_readable():
    out, problems = validate_title_block(readable(illegible_fields=["scale", "size"]))
    assert out["is_readable"] is True
    assert (out["scale"], out["size"]) == ("", "")
    assert out["drawing_number"] == CANONICAL
    assert out["illegible_fields"] == ["scale", "size"]
    assert problems == []


def test_a_contractor_answered_by_its_closest_match_is_kept():
    """Every sheet has a contractor, so the model gives the closest known firm
    rather than nothing - and lists it, which is what earns it a warning."""
    out, _ = validate_title_block(readable(illegible_fields=["contractor"],
                                           contractor="italimpianti"))
    assert out["contractor"] == "italimpianti"
    assert out["is_readable"] is True


def test_names_that_are_not_fields_are_ignored():
    out, _ = validate_title_block(readable(illegible_fields=["stamp", "SCALE"]))
    assert out["illegible_fields"] == ["scale"]


def test_the_reason_the_block_could_not_be_read_is_kept():
    """It is the only thing the operator has to go on when the sheet turns up in
    the rejected queue."""
    out, _ = validate_title_block(
        readable(is_readable=False, unreadable_reason="  the block is torn away  "))
    assert out["unreadable_reason"] == "the block is torn away"


@pytest.mark.parametrize("verdict", [False, "false", "False", "no", "0", ""])
def test_every_way_the_model_says_no_is_understood(verdict):
    """The model is prompted for a JSON boolean but answers with a string often
    enough that a bare truthiness check would read "false" as True and keep a
    title block the model just told us it could not read."""
    out, _ = validate_title_block(readable(is_readable=verdict))
    assert out["is_readable"] is False


@pytest.mark.parametrize("verdict", [True, "true", "yes", "1", "TRUE"])
def test_every_way_the_model_says_yes_is_understood(verdict):
    out, _ = validate_title_block(readable(is_readable=verdict))
    assert out["is_readable"] is True
    assert out["drawing_number"] == CANONICAL


def test_an_explicit_null_verdict_is_treated_as_readable():
    """A null is the model declining to answer the meta-question, not a claim
    that the block is illegible — the fields it did return are still worth
    validating."""
    out, problems = validate_title_block(readable(is_readable=None))
    assert out["is_readable"] is True
    assert out["drawing_number"] == CANONICAL
    assert problems == []


# ─── KNOWN BUG ───────────────────────────────────────────────────────────────
# A title block that simply OMITS `is_readable` takes the opposite branch from
# one that sets it to null, even though both mean "the model did not answer the
# question". `out` is built with `result.get(k, "")`, so a missing key becomes
# the empty string; the empty string is in the "means false" list; and the gate
# then wipes every field and returns NO problems — which the caller reads as a
# clean, final result.
#
# Two tests below: the first pins the behaviour that is actually shipping, so a
# change to it is noticed; the second states what it should do and is expected
# to fail until the bug is fixed.

def test_an_omitted_readability_verdict_does_not_discard_the_reading():
    """Regression: an abbreviated response used to wipe a perfectly good block.

    `is_readable` missing from the model's answer became "" through the key
    defaulting in validate_title_block, and "" is in the false list — so the
    drawing number, revision, description and item numbers were all cleared and
    `problems` came back empty. An empty problem list stops structure_title_block
    from retrying, so the sheet was filed unreadable and reported clean.

    A missing key is not a verdict. It is now treated the same as an explicit
    null — readable, so the fields the model did return are still validated —
    and recorded as a problem so the block gets re-prompted.
    """
    out, problems = validate_title_block({
        "drawing_number": CANONICAL,
        "revision": "A2",
        "description": "COOLING WATER PIPING LAYOUT, UNIT 4",
        "item_number": ["02.M.02"],
    })
    assert out["is_readable"] is True
    assert out["drawing_number"] == CANONICAL
    assert out["revision"] == "A2"
    assert out["description"] == "COOLING WATER PIPING LAYOUT, UNIT 4"
    assert out["item_number"] == ["02.M.02"]
    assert out["drawing_number_status"] != "unreadable"
    # Recorded, so the model is re-prompted rather than the omission passing
    # silently as a verdict.
    assert any("illegible_fields" in p for p in problems)


def test_an_explicit_null_verdict_is_still_treated_as_readable():
    """The two "no verdict" shapes must not disagree.

    An explicit null was always read as readable while an omitted key was read
    as unreadable — the same absence of a judgement producing opposite outcomes.
    """
    out, _ = validate_title_block({"is_readable": None, "drawing_number": CANONICAL})
    assert out["is_readable"] is True
    assert out["drawing_number"] == CANONICAL


def test_a_title_block_with_no_readability_verdict_should_not_be_discarded():
    out, problems = validate_title_block({
        "drawing_number": CANONICAL,
        "revision": "A2",
        "description": "COOLING WATER PIPING LAYOUT, UNIT 4",
        "item_number": ["02.M.02"],
    })
    # Either the fields survive, or the caller is told something went wrong.
    # Silently emptying them AND reporting no problem is the failure mode.
    assert out["drawing_number"] == CANONICAL or problems
