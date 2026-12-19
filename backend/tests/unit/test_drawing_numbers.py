"""The identifiers printed on a sheet: drawing number, sheet number, revision.

These functions decide the archive's natural key. Every one of them reads an
OCR reading of ink on paper, and the rule under test for the drawing number is
simple: put the separators in place and change nothing else. A character the
reading got wrong is for a person to correct from the scan; a character a
program "corrected" by guessing files the sheet under somebody else's drawing,
and nobody ever looks for it again.
"""
import pytest

from app.pipeline.core import (
    DRAWING_NUMBER_SEGMENTS,
    SHEET_SEGMENT,
    _align_tokens,
    _coerce_segment,
    clean_item_numbers,
    dedupe_reference_rows,
    expand_reference_rows,
    is_standard_number,
    join_drawing_number,
    normalize_drawing_number,
    normalize_revision_code,
    normalize_sheet_number,
    revision_rank,
    split_drawing_number,
)

pytestmark = pytest.mark.unit

CANONICAL = "34-04-01-M-U4-501"


# ─── The canonical form ──────────────────────────────────────────────────────
@pytest.mark.parametrize("raw", [
    CANONICAL,
    "340401MU4501",            # separators lost by the OCR
    "34.04.01.M.U4.501",       # printed with dots
    "34/04/01/M/U4/501",       # printed with slashes
    "34 04 01 M U4 501",       # printed with spaces
    "34_04_01_M_U4_501",
    "  34-04-01-M-U4-501  ",   # whitespace around the cell
    "34‐04‐01‐M‐U4‐501",   # unicode hyphen
    "34-04-01-m-u4-501",       # lowercase
    "340401-M-U4501",          # separators in the wrong places
])
def test_separators_and_case_are_cosmetic_not_part_of_the_number(raw):
    """One drawing must be one document.

    The same sheet is scanned more than once over the life of the archive, and
    the model writes the separators differently every time. If any of these
    produced a different string, the second scan would create a second document
    and split the drawing's revision history in two.
    """
    normalized, status, _ = normalize_drawing_number(raw)
    assert (normalized, status) == (CANONICAL, "ok")


def test_a_number_already_in_canonical_form_says_nothing():
    _, status, notes = normalize_drawing_number(CANONICAL)
    assert status == "ok"
    assert notes == []


@pytest.mark.parametrize("raw,expected", [
    ("34-04-01-M-U4-501-AC2", "34-04-01-M-U4-501-AC2"),   # a sheet of letters and digits
    ("34-04-01-M-U4-501-003", "34-04-01-M-U4-501-003"),
    ("340401MU4501003", "34-04-01-M-U4-501-003"),
])
def test_a_sheet_group_is_carried_as_printed(raw, expected):
    assert normalize_drawing_number(raw) == (expected, "ok", [])


# ─── No character is ever converted ──────────────────────────────────────────
@pytest.mark.parametrize("raw,expected", [
    ("34-05-25-4-PE-805", "34-05-25-4-PE-805"),   # a digit where a letter is usual
    ("34-O4-O1-M-U4-5O1", "34-O4-O1-M-U4-5O1"),   # letters where digits are usual
    ("3404 D1SZ4010", "34-04-D1-S-Z4-010"),
    ("3X-04-01-M-U4-501", "3X-04-01-M-U4-501"),
])
def test_a_character_of_the_other_kind_is_kept_and_the_number_is_off_standard(raw, expected):
    """A 4 printed where the standard wants a letter may be a misread A - or the
    sheet may really print a 4. A program cannot know, and a guess that is wrong
    files the sheet under another drawing. It is kept, the number is grouped by
    the standard's positions all the same, and a warning sends a person to it."""
    normalized, status, notes = normalize_drawing_number(raw)
    assert (normalized, status) == (expected, "off_standard")
    assert notes


@pytest.mark.parametrize("subdept", ["U4", "91", "A9", "3C", "BB", "10", "80"])
def test_the_sub_department_group_is_letters_or_digits(subdept):
    """GS-Y-00 ENCLOSURE 2 lists real sub-department codes that are digits
    ("91", "10"), letters ("BB") and mixtures ("A9", "3C")."""
    raw = f"34-13-02-U-{subdept}-001"
    normalized, status, _ = normalize_drawing_number(raw)
    assert status == "ok"
    assert normalized.split("-")[4] == subdept


@pytest.mark.parametrize("raw", ["34-13-02-U-91-001", "34-04-01-M-3C-501"])
def test_an_unlisted_department_letter_is_accepted(raw):
    """The archive holds drawings that follow the SHAPE of the standard without
    using its value lists."""
    _, status, _ = normalize_drawing_number(raw)
    assert status == "ok"


# ─── Numbers that are not the standard's ─────────────────────────────────────
@pytest.mark.parametrize("raw,expected", [
    ("ABCD-2023-0001", "AB-CD-20-2-30-001"),
    ("ITP-77/B", "IT-P7-7B"),                         # short: the trailing groups are missing
    ("34-04-01-M-U4-50", "34-04-01-M-U4-50"),         # one character short
    ("34-4-01-M-U4-501", "34-40-1M-U-45-01"),         # separators in the wrong places
    ("34040", "34-04-0"),
    ("34-04-01-M-U4-5#1", "34-04-01-M-U4-51"),
    ("PARS PETRO STAMP 1979", "PA-RS-PE-T-RO-STA-MP1979"),
])
def test_any_other_number_is_grouped_by_the_standard_positions(raw, expected):
    """Never padded, never completed, no character changed: every number is cut
    2-2-2-1-2-3 from its start, whatever it holds, so it has a place in the tree
    at the standard's levels - with a warning that it is not the standard's."""
    normalized, status, _ = normalize_drawing_number(raw)
    assert (normalized, status) == (expected, "off_standard")


def test_characters_beyond_twelve_are_the_seventh_group():
    """The standard's twelve, then the rest as the sheet group."""
    assert normalize_drawing_number("34-04-01-M-U4-5011")[0] == "34-04-01-M-U4-501-1"


@pytest.mark.parametrize("raw", ["", None, "   ", "---", "?", "/ / /"])
def test_no_letter_or_digit_is_no_number(raw):
    """What sets a sheet aside: there is nothing to file it under."""
    normalized, status, notes = normalize_drawing_number(raw)
    assert (normalized, status) == ("", "invalid")
    assert notes


def test_is_standard_number_is_the_same_verdict():
    assert is_standard_number(CANONICAL)
    assert not is_standard_number("ABCD-2023-0001")


# ─── core / sheet ────────────────────────────────────────────────────────────
@pytest.mark.parametrize("core,sheet", [
    (CANONICAL, "003"),
    (CANONICAL, ""),
    ("34-13-02-U-91-001", "012"),
])
def test_a_number_survives_being_split_and_rebuilt(core, sheet):
    """The core is the document, the sheet is which page of it. The pipeline
    splits them apart to build the tree and joins them back to build the natural
    key, so the round trip has to be lossless in both directions."""
    full = join_drawing_number(core, sheet)
    assert split_drawing_number(full) == (core, sheet)


def test_a_missing_core_cannot_be_dressed_up_as_a_number_by_its_sheet():
    """"-003" is not a drawing number. Returning one would put an unidentified
    sheet into the standard branch of the tree."""
    assert join_drawing_number("", "003") == ""


@pytest.mark.parametrize("raw", [None, "", "   ", "-", "—", "."])
def test_the_sheet_number_is_optional_and_never_invented(raw):
    """Most drawings in this archive are a single sheet and print no sheet
    number at all. Defaulting the blank to "001" would give every one of them a
    sheet number the paper does not have — and the day a real sheet 001 of the
    same drawing arrives, the two collide."""
    assert normalize_sheet_number(raw) == ("", "ok")


@pytest.mark.parametrize("raw,expected", [
    ("003", "003"),
    ("3", "3"),        # printed as "3": never padded
    ("03", "03"),
    ("12", "12"),
    ("AC2", "AC2"),    # letters and digits mixed: never turned into "002"
    ("C02", "C02"),
    ("ac2", "AC2"),
    ("O3", "O3"),      # a letter where a digit might be: kept as read
    (" 0 03 ", "003"),
])
def test_a_printed_sheet_number_is_kept_exactly_as_printed(raw, expected):
    """Sheet numbers are not only digits, and the model is told never to
    correct one. The old repair padded to three digits and read letters as the
    digits they resemble - "AC2" and "C02" both became "002", and two different
    sheets were filed as one document."""
    assert normalize_sheet_number(raw) == (expected, "ok")


@pytest.mark.parametrize("raw,expected", [
    ("SHEET 3 OF 8", "3"),
    ("SHT. 3/8", "3"),
    ("SH. 03", "03"),
    ("SHEET NO. AC2", "AC2"),
    ("SHEET", ""),
])
def test_a_caption_and_a_total_around_the_value_are_not_part_of_it(raw, expected):
    """The model is asked for the sheet number alone but sometimes returns the
    whole printed phrase. The words around the value go; the value itself is
    untouched - and it is the FIRST number, the sheet, not the total."""
    assert normalize_sheet_number(raw) == (expected, "ok")


def test_a_caption_run_into_the_value_is_left_alone():
    """"SH03" might be a caption and a number, or a sheet whose number begins
    with those letters. There is no telling, so it is kept as read."""
    assert normalize_sheet_number("SH03") == ("SH03", "ok")


@pytest.mark.parametrize("raw", ["123456789", "A-2", "3.1"])
def test_a_sheet_number_that_will_not_fit_is_flagged_rather_than_trimmed(raw):
    """Longer than the column, or punctuation inside the value: handed back
    untouched with an "invalid" verdict so the title block validator can raise
    it rather than store a guess."""
    normalized, status = normalize_sheet_number(raw)
    assert status == "invalid"
    assert normalized == raw.upper(), "the operator needs to see what was read"


# ─── The character-class coercion itself ─────────────────────────────────────
@pytest.mark.parametrize("chunk,kind,expected,changed", [
    ("04", "D", "04", False),
    ("O4", "D", "04", True),
    ("M", "A", "M", False),
    ("4", "A", "A", True),
    ("U4", "M", "U4", False),     # mixed class: taken exactly as read
    ("91", "M", "91", False),
    ("BB", "M", "BB", False),
])
def test_a_segment_is_only_repaired_towards_the_class_it_was_asked_for(
        chunk, kind, expected, changed):
    """The confusion tables are only safe because the caller has already proved,
    from the character's position, which class it must belong to. The "M"
    (alphanumeric) positions prove nothing, so nothing is changed there."""
    fixed, was_changed, _ = _coerce_segment(chunk, kind)
    assert fixed == expected
    assert was_changed is changed


@pytest.mark.parametrize("chunk,kind", [
    ("X", "D"),      # no digit is confusable with X
    ("#", "D"),
    ("$", "M"),      # not even alphanumeric
    (" ", "A"),
])
def test_a_character_with_no_confusion_partner_is_refused_not_dropped(chunk, kind):
    """Dropping the character would shorten the segment and shift everything
    after it — a number that then normalizes cleanly into somebody else's."""
    fixed, _, notes = _coerce_segment(chunk, kind)
    assert fixed is None
    assert notes, "the refusal has to say which character it choked on"


# ─── Reference tables ────────────────────────────────────────────────────────
def test_an_abbreviated_reference_row_inherits_the_prefix_above_it():
    """Reference tables write the long shared prefix once and dash it away on
    every following row. Read literally, those rows are not drawing numbers at
    all, and every reference edge in the graph after the first would be lost."""
    rows = expand_reference_rows([
        {"drawing_number": CANONICAL},
        {"drawing_number": "-------------502"},
        {"drawing_number": "U5-503"},
    ])
    assert [r["drawing_number"] for r in rows] == [
        CANONICAL, "34-04-01-M-U4-502", "34-04-01-M-U5-503",
    ]
    assert all(r["drawing_number_status"] != "invalid" for r in rows)


@pytest.mark.parametrize("ditto", ['"', "''", "”", ",,", "DO", "DITTO", "SAME",
                                   "IDEM", "*", "•", "—", "–"])
def test_a_ditto_mark_repeats_the_row_directly_above_it(ditto):
    """A ditto cell means "the same number again", which in a reference table
    means the row above as it was finally resolved — not the row that first
    spelled the prefix out."""
    rows = expand_reference_rows([
        {"drawing_number": CANONICAL},
        {"drawing_number": "-------------502"},
        {"drawing_number": ditto},
    ])
    assert rows[2]["drawing_number"] == "34-04-01-M-U4-502"


# Regression: U+2033 DOUBLE PRIME was listed as a ditto token but could never
# match, because the tokenizer NFKC-normalises the cell first and NFKC decomposes
# it into two U+2032 PRIME. The token set is now normalised the same way.
def test_a_double_prime_ditto_mark_repeats_the_row_above_it():
    rows = expand_reference_rows([
        {"drawing_number": CANONICAL},
        {"drawing_number": "″"},
    ])
    assert rows[1]["drawing_number"] == CANONICAL


def test_a_row_carrying_a_complete_number_never_inherits_a_prefix():
    """"340401 SZ4010" is a full twelve-character number that merely lost its
    separators, not an abbreviated row. Running it through prefix expansion
    would splice a neighbouring drawing's prefix onto it."""
    rows = expand_reference_rows([
        {"drawing_number": CANONICAL},
        {"drawing_number": "340401 SZ4010"},
    ])
    assert rows[1]["drawing_number"] == "34-04-01-S-Z4-010"
    assert rows[1]["drawing_number_status"] == "ok"


def test_a_reference_character_is_never_converted():
    """"3404 D1SZ4010" has a D where a digit is expected. It is not read as a 0:
    the reference is grouped by position with every character as printed, and
    the rule checks report it. "8O8" below it inherits its prefix, O and all."""
    rows = expand_reference_rows([
        {"drawing_number": CANONICAL},
        {"drawing_number": "3404 D1SZ4010"},
        {"drawing_number": "8O8"},
    ])
    assert [(r["drawing_number"], r["drawing_number_status"]) for r in rows[1:]] == [
        ("34-04-D1-S-Z4-010", "off_standard"), ("34-04-D1-S-Z4-8O8", "off_standard")]


def test_the_first_row_has_nothing_to_inherit_and_says_so():
    """An abbreviated row with no anchor above it is unresolvable. Guessing a
    prefix would fabricate a reference to a drawing nobody cited."""
    rows = expand_reference_rows([{"drawing_number": "-------------502"}])
    assert rows[0]["drawing_number_status"] == "off_standard"
    assert rows[0]["drawing_number"] == "50-2"
    assert rows[0]["drawing_number_notes"]


def test_an_unresolvable_reference_keeps_the_text_that_was_printed():
    """The row stays in the record with its printed text so an operator can read
    the reference off the sheet themselves."""
    rows = expand_reference_rows([{"drawing_number": "garbage!!!",
                                  "description": "نقشه مرجع"}])
    row = rows[0]
    assert row["drawing_number_status"] == "off_standard"
    assert row["drawing_number_raw"] == "garbage!!!"
    assert row["drawing_number"] == "GA-RB-AG-E"
    assert row["description"] == "نقشه مرجع"


def test_a_saved_row_is_read_from_the_number_not_rebuilt_from_the_printed_cell():
    """An operator's save sends the number they see - possibly corrected - with
    the printed cell beside it. Rebuilding from the cell threw the correction
    away on every save."""
    rows = expand_reference_rows([
        {"drawing_number": "34-04-01-M-U4-503", "drawing_number_raw": "Z4-503"},
    ], source="number")
    assert rows[0]["drawing_number"] == "34-04-01-M-U4-503"
    assert rows[0]["drawing_number_raw"] == "Z4-503"


def test_every_reference_row_comes_back_with_a_description_key():
    """The record builder in the UI renders the reference table straight from
    this list; a missing key there is a crash on the operator's screen, not a
    blank cell."""
    rows = expand_reference_rows([{"drawing_number": CANONICAL},
                                  "34-04-01-M-U4-502"])
    assert all("description" in r for r in rows)
    assert all("drawing_number_raw" in r for r in rows)


# ─── Right-hand alignment of abbreviated rows ────────────────────────────────
def test_a_lone_trailing_group_is_the_serial_not_a_sheet_number():
    """Three digits alone could be the serial ("...-502") or a sheet number
    ("...-501-002"). It is read as the serial, because the abbreviation always
    drops what is on the LEFT — and reading it as a sheet number would produce a
    reference to "34-04-01-M-U4-501-502", a drawing that does not exist."""
    offset, segments = _align_tokens(["502"])
    assert len(segments) == len(DRAWING_NUMBER_SEGMENTS)
    assert offset == len(DRAWING_NUMBER_SEGMENTS) - 1


@pytest.mark.parametrize("tokens,expected_offset,expected_slots", [
    (["502"], 5, 6),
    (["U4", "502"], 4, 6),
    (["34", "04", "01", "M", "U4", "501"], 0, 6),
    (["34", "04", "01", "M", "U4", "501", "003"], 0, 7),
])
def test_written_groups_are_aligned_to_the_right_hand_end(
        tokens, expected_offset, expected_slots):
    """Whatever the row wrote is the TAIL of the number; the head is what it
    inherits. Aligning from the left instead would make "U4-502" mean group 34,
    unit 04 — a completely different drawing."""
    offset, segments = _align_tokens(tokens)
    assert (offset, len(segments)) == (expected_offset, expected_slots)


def test_a_row_with_more_groups_than_the_standard_has_cannot_be_aligned():
    """A cell that splits into eight groups is not an abbreviated drawing
    number, it is something else entirely — a note, a range, a merged cell.
    Forcing an alignment onto it invents a reference."""
    assert _align_tokens(["1", "2", "3", "4", "5", "6", "7", "8"]) is None


def test_the_sheet_slot_is_the_only_optional_one():
    """The standard's sheet number is optional, everything before it is not, so
    the aligner considers exactly two shapes and no others."""
    _, six = _align_tokens(["34", "04", "01", "M", "U4", "501"])
    _, seven = _align_tokens(["34", "04", "01", "M", "U4", "501", "003"])
    assert len(seven) - len(six) == 1
    assert seven[-1] == SHEET_SEGMENT


# ─── Item numbers ────────────────────────────────────────────────────────────
def test_item_numbers_keep_the_order_they_were_printed_in():
    """The list is shown to operators as it appears on the sheet. Sorting or
    de-duplicating out of order would make the record disagree with the paper
    it was read from."""
    assert clean_item_numbers(["  02.M.02 ", "02.M.03", "02.M.02", "", None,
                               "HX-1204/B"]) == ["02.M.02", "02.M.03", "HX-1204/B"]


@pytest.mark.parametrize("value,expected", [
    (None, []),
    ("", []),
    ([], []),
    ("02.M.02", ["02.M.02"]),        # the model returned a bare string
])
def test_item_numbers_are_always_a_list_never_a_none_or_a_bare_string(value, expected):
    """This value is written straight into a JSON column and read back by the
    UI. A None or a string where a list belongs breaks the record page for a
    document nobody can then fix."""
    assert clean_item_numbers(value) == expected


# ─── Revision codes: the other identifier on the sheet ───────────────────────
def test_the_whole_revision_ladder_is_strictly_ordered_with_no_collisions():
    """Every revision of every document is ranked by this one integer, and
    `is_latest` is decided by taking the maximum. Two codes sharing a rank means
    the "current" revision of that document is decided by row order — which
    changes between queries.
    """
    codes = ([""] + [str(d) for d in range(10)]
             + [c for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"]
             + [c + str(d) for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" for d in range(10)])
    ranks = [revision_rank(c) for c in codes]
    assert len(set(ranks)) == len(ranks)


def test_a_bare_letter_and_its_first_sub_series_are_two_different_revisions():
    """"A" and "A0" are two separate issues of the drawing that both exist on
    paper. Collapsing them onto one rank would let either win at random."""
    assert revision_rank("A") < revision_rank("A0") < revision_rank("A9")
    assert revision_rank("A9") < revision_rank("B")


def test_every_numbered_revision_sorts_below_every_lettered_one():
    """Numbered issues are the pre-approval drafts; the letter series starts at
    formal issue. A draft must never outrank an issued revision."""
    assert revision_rank("9") < revision_rank("A")
    assert revision_rank("0") > revision_rank("")


@pytest.mark.parametrize("raw,expected", [
    ("a2", "A2"),
    (" B 5 ", "B5"),
    ("A-2", "A2"),      # the separator is how the REV box is ruled, not part of the code
    ("A.2", "A2"),
    (2, "2"),           # the model answered with a JSON number
    ("  c  ", "C"),
])
def test_the_way_the_rev_box_is_ruled_is_not_part_of_the_code(raw, expected):
    assert normalize_revision_code(raw) == expected


@pytest.mark.parametrize("raw", [
    "REV A",      # the label came along with the value
    "A/B",        # two codes in one box
    "A12",        # three characters: not a sub-series we can place
    "1A",
    "--",
])
def test_a_code_we_cannot_place_becomes_empty_rather_than_a_guess(raw):
    """An unorderable code that is *kept* claims a position in the version
    history anyway — usually the top, because it is the newest row. An empty
    code sorts below everything and gets looked at."""
    assert normalize_revision_code(raw) == ""
    assert revision_rank(raw) == -1


# ─── Reference de-duplication ────────────────────────────────────────────────
# Reference tables list the same drawing over and over: once per zone, once per
# discipline, written out in one row and dittoed in the next. Every one of those
# survives expansion as its own row, and until now only the graph collapsed them
# — so the document page, the API and the vector payload each showed the same
# sheet four times and left an operator to notice they were identical.
#
# Collapsing is deliberately NOT part of expand_reference_rows: a ditto resolving
# to the row above is expansion working, and the tests above index that result
# positionally. dedupe_reference_rows is the separate second step.

def test_rows_written_four_different_ways_collapse_to_one_drawing():
    """The same number spaced, run together and dotted is one reference, and
    which of the four spellings the table happened to use is not information."""
    rows = dedupe_reference_rows(expand_reference_rows([
        {"drawing_number": "34-04-01-M-U4-501"},
        {"drawing_number": "34 04 01 M U4 501"},
        {"drawing_number": "340401MU4501"},
        {"drawing_number": "34.04.01.M.U4.501"},
    ]))
    assert [r["drawing_number"] for r in rows] == ["34-04-01-M-U4-501"]


def test_a_dittoed_row_is_the_same_reference_and_is_collapsed():
    """A ditto cell means "that drawing again". Expansion resolves it to the
    number above; keeping both rows would list the drawing twice."""
    rows = dedupe_reference_rows(expand_reference_rows([
        {"drawing_number": CANONICAL},
        {"drawing_number": '"'},
    ]))
    assert [r["drawing_number"] for r in rows] == [CANONICAL]


def test_a_bare_duplicate_donates_its_description_to_the_row_that_had_none():
    """The first occurrence keeps its place in the table, but if it arrived
    without a title and a later copy carries one, the title is worth more than
    the position it was written at."""
    rows = dedupe_reference_rows(expand_reference_rows([
        {"drawing_number": CANONICAL, "description": ""},
        {"drawing_number": "340401MU4501", "description": "PIPING PLAN"},
    ]))
    assert len(rows) == 1
    assert rows[0]["description"] == "PIPING PLAN"


def test_a_description_already_present_is_not_overwritten_by_a_later_copy():
    rows = dedupe_reference_rows(expand_reference_rows([
        {"drawing_number": CANONICAL, "description": "AS WRITTEN FIRST"},
        {"drawing_number": CANONICAL, "description": "SOMETHING ELSE"},
    ]))
    assert rows[0]["description"] == "AS WRITTEN FIRST"


def test_unresolvable_rows_are_never_collapsed_onto_each_other():
    """Two cells that could not be resolved are not evidence of the same
    drawing — they are two unknowns. Collapsing them would destroy one
    reference and no one would ever learn it had been there."""
    rows = dedupe_reference_rows(expand_reference_rows([
        {"drawing_number": "-----502", "description": "a"},
        {"drawing_number": "-----502", "description": "b"},
    ]))
    assert len(rows) == 2
    assert all(r["drawing_number_status"] == "off_standard" for r in rows)


# ─── Token alignment scores character class, not only length ─────────────────

def test_alignment_prefers_the_slot_whose_character_class_fits():
    """Scoring on length alone could not tell a 2-digit unit slot from the
    2-character alphanumeric sub-technologic slot, so an abbreviated row could
    align one position off and still win — pointing the reference confidently at
    the wrong sheet. Three all-digit tokens belong on digit slots."""
    offset, segments = _align_tokens(["10", "54", "001"])
    kinds = [segments[offset + i][0] for i in range(3)]
    assert kinds == ["M", "D", "D"]
