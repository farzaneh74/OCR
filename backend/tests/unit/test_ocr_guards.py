"""The guards on both sides of a model call.

Going out: `fit_for_ocr` decides what the model is allowed to see, and
`detect_rotation` decides which way up it sees it. Coming back:
`check_ocr_output`, `_repetition_ratio`, `_extract_json_from_response` and
`_parse_ocr_payload` decide whether the answer may be believed, and
`_is_infrastructure_failure` decides what a failure *means*.

That last one is the load-bearing question in the whole module. A sheet that
failed because the drawing is illegible has to reach a human. A sheet that
failed because the OCR container was restarting has to be retried — because
nothing is wrong with it, and if it is filed as unreadable nobody will ever
re-scan it. During an 800k-sheet import the two are separated by nothing except
this predicate.
"""
import json

import pytest
from PIL import Image

from app.pipeline import core
from app.pipeline.core import (
    MIN_SAFE_SCALE,
    STRIP_WIDTH_RATIO,
    _extract_json_from_response,
    _is_infrastructure_failure,
    _orientation_score,
    _parse_ocr_payload,
    _repetition_ratio,
    check_ocr_output,
    detect_rotation,
    fit_for_ocr,
    run_yolo,
)
from tests.fakes import FakeDetector

pytestmark = pytest.mark.unit


# ═════════════════════════════════════════════════════════════════════════════
# What we send: the pixel budget
# ═════════════════════════════════════════════════════════════════════════════
def test_an_image_inside_the_budget_is_sent_exactly_as_it_is():
    """Re-encoding a sheet that already fits costs a LANCZOS pass on an A0 scan
    and loses detail for nothing. `resized` is what tells the debug output which
    happened."""
    image = Image.new("RGB", (1000, 800))
    sent, meta = fit_for_ocr(image, max_pixels=2_000_000)
    assert sent is image
    assert meta["resized"] is False
    assert meta["scale"] == 1.0
    assert meta["sent_size"] == [1000, 800]


def test_an_oversized_image_is_scaled_to_fit_the_context_window():
    """The OCR model's context is finite and an image over the budget is not a
    slow request, it is a rejected one — the whole sheet fails on a limit that
    has nothing to do with the drawing."""
    image = Image.new("RGB", (2000, 2000))
    sent, meta = fit_for_ocr(image, max_pixels=1_000_000)
    assert sent.size[0] * sent.size[1] <= 1_000_000
    assert meta["resized"] is True
    assert meta["orig_size"] == [2000, 2000]
    assert meta["sent_size"] == list(sent.size)


def test_the_aspect_ratio_survives_the_downscale():
    """The pipeline maps detections back onto the original sheet by a single
    scale factor. A distorted image would put every box in the wrong place."""
    image = Image.new("RGB", (4000, 1000))
    sent, _ = fit_for_ocr(image, max_pixels=250_000)
    assert abs(sent.size[0] / sent.size[1] - 4.0) < 0.05


@pytest.mark.parametrize("max_pixels,expected_tiling", [
    (1_000_000, False),   # no downscale at all
    (302_500, False),     # scale exactly MIN_SAFE_SCALE — still legible
    (250_000, True),      # past the safe scale
    (40_000, True),       # far past it
])
def test_needs_tiling_marks_the_point_where_the_text_stops_being_legible(
        max_pixels, expected_tiling):
    """Below MIN_SAFE_SCALE the drawing still fits the context window, but the
    dimension text on it has been scaled into mush — the model will read
    *something* and it will be fiction. The flag is how the pipeline knows to
    tile the sheet instead of quietly sending an unreadable thumbnail.
    """
    image = Image.new("RGB", (1000, 1000))
    _, meta = fit_for_ocr(image, max_pixels=max_pixels)
    assert meta["needs_tiling"] is expected_tiling
    if meta["resized"]:
        assert (meta["scale"] < MIN_SAFE_SCALE) is expected_tiling


def test_a_downscale_records_what_it_did_for_the_operator():
    """When an operator asks why a huge sheet read badly, this meta is the whole
    answer — how big it was, what was actually sent, and by how much."""
    image = Image.new("RGB", (3000, 2000))
    _, meta = fit_for_ocr(image, max_pixels=500_000)
    assert meta["orig_megapixels"] == 6.0
    assert 0.0 < meta["scale"] < 1.0
    assert meta["est_image_tokens"] > 0


# ═════════════════════════════════════════════════════════════════════════════
# What we send: which way up
# ═════════════════════════════════════════════════════════════════════════════
def test_the_title_block_belongs_in_the_bottom_right_of_a_large_sheet():
    """Orientation is decided entirely by where the title block ended up, so the
    scoring function has to prefer the bottom-right corner over every other
    corner — and by a wide margin, or a slightly-off detection flips the sheet.
    """
    bottom_right = _orientation_score(0.84, 0.88, 0.28)
    for cx, cy in [(0.16, 0.12), (0.84, 0.12), (0.16, 0.88)]:
        assert bottom_right > _orientation_score(cx, cy, 0.28)


def test_on_a_narrow_sheet_only_being_at_the_bottom_matters():
    """Small sheets print the title block as a full-width strip along the
    bottom, so it has no corner to be in. Scoring it by distance to the
    bottom-right would make a correctly oriented small sheet look wrong."""
    strip = _orientation_score(0.5, 0.95, STRIP_WIDTH_RATIO + 0.1)
    upside_down = _orientation_score(0.5, 0.05, STRIP_WIDTH_RATIO + 0.1)
    assert strip > upside_down
    # A centred strip is scored on bottom-ness alone: being off to the left
    # costs it nothing.
    assert strip == _orientation_score(0.1, 0.95, STRIP_WIDTH_RATIO + 0.1)


@pytest.mark.parametrize("box,expected_k", [
    ([0.700, 0.780, 0.985, 0.970], 0),   # already upright
    ([0.700, 0.030, 0.985, 0.220], 1),   # title block top-right
    ([0.015, 0.030, 0.300, 0.220], 2),   # upside down
    ([0.015, 0.780, 0.300, 0.970], 3),   # title block bottom-left
])
def test_a_sheet_is_turned_until_its_title_block_is_bottom_right(
        box, expected_k, monkeypatch):
    """Scans arrive in every orientation the scanner operator felt like. Every
    later stage — the neighbour bands, the crop padding, the tiling — assumes
    the title block is at the bottom, so getting this wrong does not degrade the
    reading, it aims the whole pipeline at blank paper.
    """
    monkeypatch.setattr(core, "detect_regions",
                        FakeDetector([{"label": "title_block", "conf": 0.9, "box": box}]))
    image = Image.new("RGB", (1600, 1131))
    k, info = detect_rotation(image, run_yolo(image, with_crops=False))
    assert k == expected_k
    assert info["rotated_degrees_cw"] == 90 * expected_k
    assert info["ambiguous"] is False


def test_a_title_block_in_the_middle_of_the_sheet_is_flagged_as_ambiguous(monkeypatch):
    """All four rotations then score the same, so the "winner" is an artefact of
    sort order. The flag is what lets the pipeline treat the sheet as suspect
    rather than confidently rotating it at random."""
    monkeypatch.setattr(core, "detect_regions", FakeDetector(
        [{"label": "title_block", "conf": 0.9, "box": [0.40, 0.40, 0.60, 0.60]}]))
    image = Image.new("RGB", (1600, 1131))
    _, info = detect_rotation(image, run_yolo(image, with_crops=False))
    assert info["ambiguous"] is True


def test_a_sheet_with_no_title_block_is_left_the_way_it_arrived(monkeypatch):
    """With nothing to orient by, rotating is a guess. Leaving the scan alone
    keeps it the way a human will see it in the rejected queue."""
    monkeypatch.setattr(core, "detect_regions", FakeDetector(
        [{"label": "text", "conf": 0.9, "box": [0.1, 0.1, 0.4, 0.4]}]))
    image = Image.new("RGB", (1600, 1131))
    k, info = detect_rotation(image, run_yolo(image, with_crops=False))
    assert k == 0
    assert info["ok"] is False
    assert info["reason"] == "no_title_block"
    assert info["ambiguous"] is True


def test_the_biggest_title_block_wins_not_the_most_confident_one(monkeypatch):
    """Duplicate detections of one block differ in size, and the small
    high-confidence one is usually a single ruled cell inside the block. Letting
    confidence decide would orient the sheet by a box that is not the title
    block and crop the title block reading from one row of it.
    """
    monkeypatch.setattr(core, "detect_regions", FakeDetector([
        {"label": "title_block", "conf": 0.60, "box": [0.700, 0.780, 0.985, 0.970]},
        {"label": "title_block", "conf": 0.99, "box": [0.050, 0.050, 0.110, 0.100]},
    ]))
    image = Image.new("RGB", (1600, 1131))
    k, info = detect_rotation(image, run_yolo(image, with_crops=False))
    assert k == 0
    assert info["title_block_conf"] == 0.6
    assert info["title_block_selection"] == "no_overlap", (
        "two boxes that do not overlap cannot both be the title block, and the "
        "sheet has to be marked dirty rather than read from the wrong one"
    )


# ═════════════════════════════════════════════════════════════════════════════
# What we accept back
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.parametrize("raw", ["", "   ", "\n\t\n"])
def test_an_empty_answer_is_a_failure_not_an_empty_drawing(raw):
    """Silence from the model means the request failed, not that the region is
    blank. Accepting it would record a title block with nothing in it and mark
    the sheet processed."""
    assert check_ocr_output(raw, "stop") == "empty_output"


def test_an_answer_cut_off_at_the_token_limit_is_rejected():
    """Truncated layout JSON often still parses — the tail is simply missing —
    so the only signal that half the drawing's text was dropped is the finish
    reason. Everything read after the cut-off point is silently absent."""
    assert check_ocr_output("[{\"category\": \"Text\"", "length") == "truncated_output"


def test_a_missing_finish_reason_is_not_treated_as_a_truncation():
    """Not every OpenAI-compatible server sends one. Treating its absence as a
    cut-off would fail every sheet against those servers."""
    assert check_ocr_output("REV A2  SIZE A1  SCALE 1:50", None) is None


def test_a_looping_model_is_caught_before_its_output_is_stored():
    """A VLM that starts repeating produces thousands of confident, plausible
    lines. They parse, they look like drawing text, and they would be indexed
    and searched. This is the only thing standing between a degenerate
    generation and the knowledge base.
    """
    problem = check_ocr_output("REV A ISSUED FOR CONSTRUCTION\n" * 40, "stop")
    assert problem is not None
    assert problem.startswith("degenerate_repetition")


def test_ordinary_layout_json_passes_every_guard():
    """Real layout JSON repeats "bbox" and "category" on every element. A
    repetition check that could not tell that apart from a loop would reject
    every successful OCR call the pipeline ever makes."""
    payload = json.dumps([
        {"bbox": [18, 12, 512, 58], "category": "Title",
         "text": "شرکت فولاد مبارکه اصفهان — MOBARAKEH STEEL COMPANY"},
        {"bbox": [18, 66, 512, 104], "category": "Text",
         "text": "DWG. NO. / شماره نقشه: 34-04-01-M-U4-501"},
        {"bbox": [18, 110, 512, 146], "category": "Text",
         "text": "REV / بازنگری: A2    SIZE / اندازه: A1"},
    ], ensure_ascii=False)
    assert check_ocr_output(payload, "stop") is None


# ─── the repetition measure itself ───────────────────────────────────────────
@pytest.mark.parametrize("text", [
    "REV A2",
    "SCALE 1:50",
    "شماره نقشه: 34-04-01-M-U4-501",
])
def test_a_short_answer_is_never_called_degenerate(text):
    """A title-block crop legitimately returns a handful of words, and a handful
    of words has almost no distinct windows in it. Judging them by the same
    measure would reject the shortest and most reliable readings in the
    pipeline."""
    assert _repetition_ratio(text) == 1.0


def test_a_looping_phrase_scores_far_below_varied_text():
    """The threshold is a single number for the whole archive, so the gap
    between "a model stuck in a loop" and "a drawing with a lot of text on it"
    has to be wide, not marginal."""
    looping = _repetition_ratio("SEE DETAIL 3 ON SHEET 2. " * 60)
    varied = _repetition_ratio("".join(
        f"NOTE {i}: line {i} of the general notes for unit 4. " for i in range(40)))
    assert looping < 0.2 < 0.8 < varied


def test_line_breaks_do_not_change_the_verdict():
    """The same text wrapped differently by two servers must score the same, or
    the guard fires on one deployment and not the other."""
    words = ("ALL DIMENSIONS ARE IN MILLIMETERS UNLESS OTHERWISE NOTED. " * 8).split()
    assert _repetition_ratio(" ".join(words)) == _repetition_ratio("\n".join(words))


# ─── unwrapping the answer ───────────────────────────────────────────────────
@pytest.mark.parametrize("raw", [
    '[{"category": "Text"}]',
    '```json\n[{"category": "Text"}]\n```',
    '```\n[{"category": "Text"}]\n```',
    '  [{"category": "Text"}]  ',
])
def test_a_markdown_fence_around_the_answer_is_not_part_of_the_answer(raw):
    """The prompt forbids fences and the models add them anyway. Without this
    the entire reading is thrown away over three backticks."""
    assert _extract_json_from_response(raw) == [{"category": "Text"}]


def test_prose_is_not_forced_into_json():
    """When the model answers in words instead of JSON, that is a fact the
    caller has to handle — quietly returning an empty structure would look like
    a drawing with no text on it."""
    with pytest.raises(json.JSONDecodeError):
        _extract_json_from_response("I am unable to read this drawing.")


# ─── turning the answer into elements ────────────────────────────────────────
def test_an_answer_that_is_not_json_is_kept_as_text_rather_than_discarded():
    """A model that describes the region in prose has still read something. It
    is preserved as a single Text element — searchable, and visible to the
    operator — while `parse_ok` records that the shape was wrong."""
    elements, parse_ok = _parse_ocr_payload("The title block is smudged but "
                                            "reads 34-04-01-M-U4-501.")
    assert parse_ok is False
    assert len(elements) == 1
    assert "34-04-01-M-U4-501" in elements[0]["text"]
    assert elements[0]["category"] == "Text"


@pytest.mark.parametrize("raw,expected", [
    ('[{"text": "a"}]', [{"text": "a"}]),                    # the documented shape
    ('{"elements": [{"text": "a"}]}', [{"text": "a"}]),      # wrapped in an object
    ('{"layout": [{"text": "a"}]}', [{"text": "a"}]),        # wrapped, other key
    ('{"text": "a"}', [{"text": "a"}]),                      # a single bare element
])
def test_the_layout_is_recovered_from_whichever_shape_the_model_chose(raw, expected):
    """Three servers, three habits. Each of these is a successful reading, and
    rejecting the shape would throw away text that was read correctly."""
    elements, parse_ok = _parse_ocr_payload(raw)
    assert elements == expected
    assert parse_ok is True


def test_persian_text_survives_the_parse_unchanged():
    """Everything the archive is searched by is on this path. Any mangling here
    — encoding, normalisation, escaping — is invisible until an operator cannot
    find a drawing by its own title."""
    title = "نقشه لوله‌کشی آب خنک‌کننده واحد ۴"
    elements, _ = _parse_ocr_payload(
        json.dumps([{"category": "Title", "text": title}], ensure_ascii=False))
    assert elements[0]["text"] == title


# ═════════════════════════════════════════════════════════════════════════════
# Retry, or send it to a human?
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.parametrize("error", [
    "APIConnectionError: Connection error.",
    "APITimeoutError: Request timed out.",
    "APIStatusError: Error code: 503 - Service Unavailable",
    "InternalServerError: Error code: 500 - internal error",
    "RateLimitError: Error code: 429 - too many requests",
    "ConnectionError: [Errno 111] Connection refused",
    "ConnectError: All connection attempts failed",
    "ReadTimeout: timed out",
    "ConnectTimeout: timed out",
    "TimeoutError: ",
])
def test_the_server_not_being_there_is_a_reason_to_try_again(error):
    """Three separate pipeline paths raise ModelServerUnavailable on this
    verdict so Celery requeues the sheet.

    The case it exists for: the OCR container restarts in the middle of a large
    import. Every sheet in flight comes back with a connection error. Without
    this check all of them are marked unreadable and dropped — and nobody ever
    re-scans them, because there is nothing wrong with them.
    """
    assert _is_infrastructure_failure(error) is True


@pytest.mark.parametrize("error", [
    "empty_output",
    "truncated_output",
    "degenerate_repetition(ratio=0.05)",
    "BadRequestError: Error code: 400 - image dimensions exceed the limit",
    "ValueError: Expecting value: line 1 column 1 (char 0)",
    "KeyError: 'choices'",
    "not_attempted",
])
def test_a_drawing_the_model_cannot_read_is_a_reason_to_fetch_a_human(error):
    """Retrying these forever is how a poison sheet occupies a worker for the
    rest of the import. The drawing has to reach the rejected queue, where
    somebody can look at the scan and decide."""
    assert _is_infrastructure_failure(error) is False


@pytest.mark.parametrize("error", [None, ""])
def test_no_error_at_all_is_not_an_infrastructure_failure(error):
    """`meta["error"]` is None on the success path and the predicate is called
    on it unconditionally. Reading a success as "the server is down" would
    requeue sheets that were already processed correctly."""
    assert _is_infrastructure_failure(error) is False


def test_the_verdict_survives_the_way_the_pipeline_formats_its_exceptions():
    """`ocr_image` stores `f"{type(exc).__name__}: {exc}"` truncated to 300
    characters. The class name has to stay recognisable through that, including
    when a long server message pushes everything else off the end."""
    class APIConnectionError(Exception):
        pass

    exc = APIConnectionError("upstream " + "x" * 500)
    formatted = f"{type(exc).__name__}: {exc}"[:300]
    assert _is_infrastructure_failure(formatted) is True


# Regression: the check used to substring-match the whole formatted error,
# message included. Both vLLM and llama.cpp answer a permanent 400 with a body
# quoting the upstream fault, so a sheet that could never succeed was classified
# as retryable infrastructure and burned its entire retry budget instead of
# reaching a human. It now matches the exception class only.
def test_a_permanent_400_is_not_made_retryable_by_the_words_in_its_message():
    permanent = ("BadRequestError: Error code: 400 - {'message': 'upstream "
                 "ConnectError while loading the vision tower'}")
    assert _is_infrastructure_failure(permanent) is False
