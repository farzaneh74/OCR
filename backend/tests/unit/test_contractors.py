"""Feeding the archive's own contractor spellings back into the prompt.

The set of contractors is closed and small, but each sheet is transcribed
freehand from a scan, so one firm becomes four rows in
`SELECT DISTINCT contractor`. Nothing downstream can merge them again — by the
time the value is stored, the evidence that this sheet said what a thousand
others said is gone. So the spellings already chosen are offered back to the
model as a reference.

The two failure modes are opposite and both matter: too rigid and the first
sheet of a genuinely new contractor is forced onto the nearest existing name;
too loose and the drift this exists to stop carries on.

Every name is stored lower-case: "ITALIMPIANTI", "Italimpianti" and
"italimpianti" were three companies in every listing, and case says nothing
about which firm it is.
"""
from __future__ import annotations

import pytest

from app.pipeline.core import (
    canonical_contractor, canonicalize_contractor, contractor_display, contractor_key,
)
from app.pipeline.warnings import WarningCode as C
from app.services import contractors


@pytest.fixture(autouse=True)
def _clear_cache():
    """The cache is process-global, so a value one test seeds would otherwise be
    served to the next one."""
    contractors.reset_cache()
    yield
    contractors.reset_cache()


def test_an_empty_archive_offers_no_spellings(db):
    """Not an error state. The first sheet ever ingested has nothing to learn
    from, and the prompt simply omits the section."""
    assert contractors.known_contractors(db) == []


def test_names_come_back_most_used_first(db, make_document):
    """Frequency order is what makes the cap safe to apply: it keeps the names
    that carry the archive and drops the tail of one-off misreadings, which are
    precisely the values that must not be taught back to the model."""
    for i in range(3):
        make_document(f"34-04-01-M-U4-{100 + i:03d}", contractor="ITALIMPIANTI")
    make_document("34-04-01-M-U4-200", contractor="DANIELI")

    assert contractors.known_contractors(db) == ["italimpianti", "danieli"]


def test_blank_and_missing_contractors_are_not_offered_as_spellings(db, make_document):
    """An empty string is the honest record of a sheet whose title block did not
    name one. Offering "" back as a known spelling would invite the model to
    reuse it."""
    make_document("34-04-01-M-U4-101", contractor="ITALIMPIANTI")
    make_document("34-04-01-M-U4-102", contractor="")
    make_document("34-04-01-M-U4-103", contractor=None)

    assert contractors.known_contractors(db) == ["italimpianti"]


def test_the_list_is_capped(db, make_document, monkeypatch):
    """A polluted column must not inflate every prompt for the rest of the
    import — the request is sent once per sheet, 800k times."""
    monkeypatch.setattr(contractors, "KNOWN_CONTRACTOR_LIMIT", 3)
    for i in range(6):
        make_document(f"34-04-01-M-U4-{300 + i:03d}", contractor=f"FIRM {i}")

    assert len(contractors.known_contractors(db)) == 3


def test_the_second_call_is_served_from_cache(db, make_document):
    """One query every few minutes, not one per sheet. A contractor added after
    the cache warmed is invisible until it expires, which is the trade being
    made deliberately — the set changes on the timescale of a contract."""
    make_document("34-04-01-M-U4-401", contractor="ITALIMPIANTI")
    assert contractors.known_contractors(db) == ["italimpianti"]

    make_document("34-04-01-M-U4-402", contractor="DANIELI")
    assert contractors.known_contractors(db) == ["italimpianti"]

    assert contractors.known_contractors(db, force=True) == ["italimpianti", "danieli"]


def test_a_database_failure_yields_no_list_rather_than_failing_the_sheet(db, monkeypatch):
    """This is a prompt hint, not a correctness input. A sheet must still
    process when the query fails; it just goes without the prior spellings."""
    def boom(_db):
        raise RuntimeError("connection reset")

    monkeypatch.setattr(contractors, "_query", boom)
    assert contractors.known_contractors(db) == []


def test_a_stale_list_is_preferred_to_no_list_when_the_query_fails(db, make_document,
                                                                   monkeypatch):
    """An old list is still a better prior than none, and this failure is
    usually a blip rather than a state."""
    make_document("34-04-01-M-U4-501", contractor="ITALIMPIANTI")
    assert contractors.known_contractors(db) == ["italimpianti"]

    def boom(_db):
        raise RuntimeError("connection reset")

    monkeypatch.setattr(contractors, "_query", boom)
    assert contractors.known_contractors(db, force=True) == ["italimpianti"]


# ─── One firm, one spelling ──────────────────────────────────────────────────
# Offering the archive's own values back is only half the answer: it ASKS, and a
# model that reads a trailing flourish as a "C" answers honestly. So the
# spelling is also decided on the way in.

@pytest.mark.parametrize("a, b", [
    ("ITALIMPIANTI", "italimpianti"),
    ("ITALIMPIANTI", "Ital Impianti"),
    ("ITALIMPIANTI", "italimpianti."),
    ("ITALIMPIANTI", "  ITALIMPIANTI  "),
])
def test_case_spacing_and_punctuation_are_not_a_different_firm(a, b):
    assert contractor_key(a) == contractor_key(b)


def test_a_persian_name_keys_to_something():
    """`str.isalnum`, not an ASCII range. A filter that dropped these characters
    would key every Persian contractor to the empty string — one firm called
    nothing, swallowing all the others."""
    assert contractor_key("ایتالیان پیانتیک") != ""


@pytest.mark.parametrize("a, b", [
    ("Italimpianti S.p.A.", "ITALIMPIANTI"),
    ("ITALIMPIANTI S. P. A.", "italimpianti"),
    ("Kobe Steel, Ltd.", "KOBE STEEL"),
    ("DANIELI & C. S.R.L.", "danieli & c"),
])
def test_a_legal_form_is_not_a_different_firm(a, b):
    assert contractor_key(a) == contractor_key(b)


def test_a_legal_form_word_that_IS_the_name_is_kept():
    """Only a trailing legal form is dropped. A firm whose name starts with
    one of those words is not renamed by it."""
    assert contractor_key("CO STEEL") == "COSTEEL"


def test_the_stored_form_is_lower_case_with_single_spaces():
    assert contractor_display("  ITAL   Impianti ") == "ital impianti"
    assert contractor_display("ایتالیان پیانتیک") == "ایتالیان پیانتیک"


def test_a_trailing_letter_is_resolved_to_the_known_spelling():
    """The reported failure: one firm, eight nodes, because the transcription
    picked up a "C" on some sheets and not others."""
    value, matched = canonical_contractor("ITALIMPIANTIC", ["italimpianti", "danieli"])

    assert (value, matched) == ("italimpianti", "italimpianti")


def test_a_known_name_with_more_written_after_it_is_that_firm():
    """"ITALIMPIANTI GENOVA", "Italimpianti S.p.A. - Genova": the known name
    whole, with a city or a department after it. A judgement, so it is
    reported."""
    value, matched = canonical_contractor("ITALIMPIANTI GENOVA", ["italimpianti"])

    assert (value, matched) == ("italimpianti", "italimpianti")


def test_a_different_case_or_legal_form_is_only_tidied_never_reported():
    """No judgement was made - the name IS the known one - so nothing is said."""
    assert canonical_contractor("ITALIMPIANTI", ["italimpianti"]) == ("italimpianti", None)
    assert canonical_contractor("Italimpianti S.p.A.", ["italimpianti"]) == ("italimpianti", None)


def test_the_known_spelling_itself_is_left_alone():
    assert canonical_contractor("italimpianti", ["italimpianti"]) == ("italimpianti", None)


@pytest.mark.parametrize("name", ["DANIELI", "TENOVA", "SMS GROUP", "PRIMETALS"])
def test_a_firm_that_is_not_a_misreading_of_a_known_one_is_stored_as_read(name):
    """The opposite failure, and the worse one: the first sheet of a genuinely
    new contractor forced onto the nearest existing name. Nothing afterwards
    records that the sheet said something else. Stored as read - in the
    archive's one form, lower case."""
    assert canonical_contractor(name, ["italimpianti"]) == (name.lower(), None)


def test_two_real_firms_that_look_alike_are_not_merged():
    assert canonical_contractor("NISCO", ["NISIC"])[1] is None


def test_an_empty_archive_changes_nothing_but_the_case():
    assert canonical_contractor("ITALIMPIANTIC", []) == ("italimpiantic", None)
    assert canonical_contractor("", ["italimpianti"]) == ("", None)


# ─── The vocabulary is clustered before it is offered ────────────────────────

def _archive(make_document, counts):
    """`counts` is [(spelling, how many sheets carry it)]."""
    number = 100
    for name, count in counts:
        for _ in range(count):
            make_document(f"34-04-01-M-U4-{number:03d}", contractor=name)
            number += 1


def test_four_spellings_of_one_firm_offer_one_name(db, make_document):
    """Read straight off the column, the list carries the very pollution it
    exists to prevent — forty rows that are a dozen firms, teaching a misreading
    back as if it were a company."""
    _archive(make_document, [("ITALIMPIANTI", 5), ("DANIELI", 4),
                             ("ITALIMPIANTIC", 3), ("italimpiantic", 2),
                             ("Italimpianti", 1), ("ITALIMPIANTI S.P.A. GENOVA", 1)])

    assert contractors.known_contractors(db) == ["italimpianti", "danieli"]


def test_the_group_is_led_by_the_spelling_the_archive_agrees_on(db, make_document):
    """Frequency decides, not correctness — this function has no way to know
    which transcription is right, only which one the archive already uses."""
    _archive(make_document, [("ITALIMPIANTIC", 9), ("ITALIMPIANTI", 2)])

    assert contractors.known_contractors(db) == ["italimpiantic"]


def test_case_variants_are_counted_as_one_spelling_before_the_head_is_chosen():
    """"Italimpianti S.p.A." on 4 sheets outnumbers "ITALIMPIANTI" on 3 - but
    "ITALIMPIANTI" and "italimpianti" together are 5, and they are one spelling
    in the archive's stored form."""
    clusters = contractors.cluster_spellings([
        ("Italimpianti S.p.A.", 4), ("ITALIMPIANTI", 3), ("italimpianti", 2)])

    assert clusters == [[("italimpianti", 5), ("italimpianti s.p.a.", 4)]]


def test_the_cap_counts_firms_not_transcriptions():
    rows = [("FIRM%02d" % i, 100 - i) for i in range(contractors.KNOWN_CONTRACTOR_LIMIT)]
    rows += [("FIRM00X", 1)]   # a misreading of the first

    clusters = contractors.cluster_spellings(rows)

    assert len(clusters) == contractors.KNOWN_CONTRACTOR_LIMIT


# ─── Through the pass that actually runs it ──────────────────────────────────

def test_the_substitution_is_made_and_said():
    """Said, because this is the one thing here that can be wrong. The model's
    own answer survives in the run's stage data, so an operator who decides this
    really was a new firm can put it back — the warning is what tells them to
    look."""
    title_block = {"contractor": "ITALIMPIANTIC"}

    [warning] = canonicalize_contractor(title_block, ["italimpianti"])

    assert title_block["contractor"] == "italimpianti"
    assert warning["code"] == C.CONTRACTOR_CANONICALIZED
    # Hidden now (warnings.xlsx «حذف»): the substitution is still made and logged.
    assert warning["severity"] == "info"
    assert warning["params"] == {"from": "ITALIMPIANTIC", "to": "italimpianti"}


def test_a_name_that_was_already_right_is_stored_lower_case_without_a_warning():
    title_block = {"contractor": "ITALIMPIANTI"}

    assert canonicalize_contractor(title_block, ["italimpianti"]) == []
    assert title_block["contractor"] == "italimpianti"


def test_a_new_firm_passes_through_in_the_stored_form():
    title_block = {"contractor": "TENOVA"}

    assert canonicalize_contractor(title_block, ["italimpianti"]) == []
    assert title_block["contractor"] == "tenova"


def test_a_blank_contractor_is_left_blank():
    """An empty string is the honest record of a sheet that did not name one.
    Resolving it to the archive's most common firm would be a fabrication."""
    title_block = {"contractor": ""}

    assert canonicalize_contractor(title_block, ["ITALIMPIANTI"]) == []
    assert title_block["contractor"] == ""


def test_a_matched_contractor_carries_the_name_as_read_to_take_it_back():
    title_block = {"contractor": "Italimpianti  Genova"}

    [warning] = canonicalize_contractor(title_block, ["italimpianti"])

    assert warning["undo"] == [{"op": "set", "target": "title_block", "key": "contractor",
                                "before": "italimpianti genova", "after": "italimpianti"}]
