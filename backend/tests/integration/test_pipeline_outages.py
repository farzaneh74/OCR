"""A model server being down is never "this drawing is unreadable".

This is the single most valuable file in the suite, and the principle is stated
in `app/pipeline/core.py` itself:

    A dirty verdict is permanent: the sheet is filed as unreadable and a human
    is asked to re-scan it. That is the right answer when the model looked at
    the crop and could not read it — and completely wrong when the model was
    simply unreachable.

`process_image()` talks to three GPU services over HTTP: the YOLO detector,
dots.mocr for OCR, and Qwen on vLLM for structuring. Any of them can restart,
OOM, or drop a connection mid-import. When that happens the sheet is fine and the
infrastructure is not, so the sheet must go **back on the queue** — never to a
human, and never into the archive as a success.

The scale is what makes this brutal. If the OCR container restarts during an
800,000-sheet import, every sheet in flight comes back with a connection error.
Before the fix, that meant:

  * the title block "could not be read" → dirty → a rejected-queue entry asking
    someone to re-scan a perfectly good A0 drawing. Nobody ever re-scans it,
    because there is nothing wrong with it.
  * the text structuring pass returned an empty result → the sheet was filed
    `ok`, with an empty bill of material, an empty revision list and no
    references, then pushed to the graph and the vector index. Once stored,
    that is indistinguishable from a sheet that genuinely carried no tables.
    Nothing downstream ever learns the extraction was attempted and lost.
  * a text region failed → one warning on an otherwise-normal sheet. Same
    silent loss, with a paper trail nobody reads.

`ModelServerUnavailable` is the answer to all three: `pipeline_task` catches it,
puts the revision back to `pending`, and retries with a 120 s backoff until the
server returns.

The other half of the fix matters just as much and is tested at the bottom: a
*genuine* model failure — a valid response saying the crop is illegible — must
still go dirty. Turning every failure into an infinite retry would jam the
queue with sheets that will never succeed and empty the rejected queue that
operators actually work through.

Everything here is in-process: `FakeDetector` and two `FakeChatClient`s replace
the three model seams in `app.pipeline.core`, so there are no sockets, no GPU
and no model servers.
"""
from __future__ import annotations

import io
import json

import httpx
import pytest
from openai import APIConnectionError, APITimeoutError
from PIL import Image

from app.pipeline import core
from app.pipeline.warnings import SET_ASIDE_REASONS
from app.services.detection import DetectionError
from tests.fakes import (
    DEFAULT_OCR_ELEMENTS,
    DEFAULT_STRUCT_PAYLOAD,
    SAMPLE_DRAWING_NUMBER,
    FakeChatClient,
    FakeDetector,
    fake_ocr_client,
    fake_struct_client,
    synthetic_sheet,
)

pytestmark = pytest.mark.integration


# ═════════════════════════════════════════════════════════════════════════════
# Helpers
# ═════════════════════════════════════════════════════════════════════════════
# Real openai exception types, not stand-ins. `_is_infrastructure_failure`
# recognises a fault by the exception's class name as it appears in the
# formatted error string, so the names have to be the ones the client really
# raises — a locally-invented `class ConnectionDown(Exception)` would prove
# nothing about production.
def connection_refused(host: str = "ocr:8080") -> APIConnectionError:
    """What the client raises when the container is down or restarting."""
    return APIConnectionError(
        request=httpx.Request("POST", f"http://{host}/v1/chat/completions"))


def request_timed_out(host: str = "struct:8000") -> APITimeoutError:
    """What it raises when the server is up but wedged — equally not the sheet's fault."""
    return APITimeoutError(
        request=httpx.Request("POST", f"http://{host}/v1/chat/completions"))


OCR_LAYOUT = json.dumps(DEFAULT_OCR_ELEMENTS, ensure_ascii=False)
STRUCT_PAYLOAD = json.dumps(DEFAULT_STRUCT_PAYLOAD, ensure_ascii=False)

# In `ocr_text` mode process_image OCRs the title block first, then the two
# geometric neighbour bands, and only then the text regions. Three healthy
# answers therefore carry the run right up to the first text region — which is
# where a test that wants "the OCR server died partway through the sheet" needs
# the failure to land. In `image_only` there are none of those three.
OCR_CALLS_BEFORE_TEXT_REGIONS = 3


@pytest.fixture(autouse=True)
def _pin_ocr_text_mode(monkeypatch):
    """Everything in this module up to the image_only section exercises the OCR
    chain — the title-block pass, the two neighbour bands, and every way they
    can fail. `image_only` is the default now and has none of those stages, so
    those failures are simply unreachable in it.

    Pinned explicitly rather than left to the setting, so this module goes on
    testing what it was written to test whichever way the default moves later.

    The sideways re-reads of the strip beside the title block are switched off
    for the same reason: every test here counts OCR calls to prove WHERE a
    failure landed, and the extra reads are covered by tests of their own
    (tests/integration/test_sideways_reading.py).
    """
    monkeypatch.setattr(core, "TITLE_BLOCK_MODE", "ocr_text")
    monkeypatch.setattr(core, "SIDE_STRIP_ROTATIONS", ())


@pytest.fixture()
def sheet() -> Image.Image:
    """A decodable synthetic A0-ish sheet with a title block where one belongs.

    Real image bytes rather than a stub: `auto_orient`, the YOLO geometry, the
    crops and the base64 encoding all run for real, so the stage graph under
    test is the production one.
    """
    return Image.open(io.BytesIO(synthetic_sheet(SAMPLE_DRAWING_NUMBER)))


@pytest.fixture()
def models(monkeypatch):
    """Install the three fakes over the pipeline's model seams.

    Returns a callable so each test can choose its own OCR and structuring
    clients. The detector stand-in defaults to the canned detections — the
    detector is almost never the thing under test here, it just has to put a
    title block in the bottom-right corner where `detect_rotation` expects one.
    """
    def _install(*, ocr: FakeChatClient, struct: FakeChatClient,
                 yolo: FakeDetector | None = None) -> dict:
        yolo = FakeDetector() if yolo is None else yolo
        monkeypatch.setattr(core, "detect_regions", yolo)
        monkeypatch.setattr(core, "ocr_client", ocr)
        monkeypatch.setattr(core, "struct_client", struct)
        return {"yolo": yolo, "ocr": ocr, "struct": struct}

    return _install


# ═════════════════════════════════════════════════════════════════════════════
# The baseline: all three models healthy
# ═════════════════════════════════════════════════════════════════════════════
def test_a_healthy_run_produces_a_clean_ok_sheet(models, sheet):
    """Everything below is a deviation from this, so it has to be pinned first.

    It also proves the outage tests are testing what they claim: if the happy
    path could not reach `ok` with these fakes, "raises ModelServerUnavailable"
    would be indistinguishable from "the fakes do not work".
    """
    used = models(ocr=fake_ocr_client(), struct=fake_struct_client())

    result = core.process_image("sheet.png", image=sheet, stem="healthy")

    assert result["status"] == "ok"
    final = result["final"]

    # The drawing number is the archive's primary key. It has to survive OCR,
    # structuring and normalisation intact.
    title = final["title_block_structured"]
    assert title["is_readable"] is True
    assert title["drawing_number"] == SAMPLE_DRAWING_NUMBER
    assert title["drawing_number_status"] == "ok"
    assert title["revision"] == "A2"
    assert title["item_number"] == ["02.M.02"]

    # The tables the text pass exists to recover.
    text = final["text_structured"]
    assert len(text["bill_of_material"]) == 2
    assert len(text["revision_list"]) == 2

    # References arrive abbreviated on real sheets — the second row is written
    # "-------------503" — and are rebuilt deterministically after structuring.
    assert [r["drawing_number"] for r in text["reference_dwg"]] == [
        "34-04-01-M-U4-502", "34-04-01-M-U4-503"]

    # No warnings at all: a healthy run must be silent, or the warning list
    # stops being a signal on the runs that matter.
    assert final["warnings"] == []

    # 3 OCR calls before the text regions, plus one per text region; the
    # structuring model is called three times — the text pass, the title block,
    # and the reference refinement that runs on every sheet carrying
    # references. That third call is the deliberate cost of stage 6c.
    assert used["ocr"].call_count == OCR_CALLS_BEFORE_TEXT_REGIONS + 2
    assert used["struct"].call_count == 3


# ═════════════════════════════════════════════════════════════════════════════
# The rule: an unreachable structuring server is retried, not filed dirty
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.parametrize("outage", [
    pytest.param(connection_refused, id="connection-refused"),
    pytest.param(request_timed_out, id="request-timed-out"),
    # `_is_infrastructure_failure` matches on the exception's class NAME inside
    # the formatted error string, which makes its recognised-name list
    # load-bearing: a name missing from it is an entire class of outage
    # silently filed as dirty. A bare TimeoutError is the one that arrives from
    # below the openai client (socket, DNS) rather than from it.
    pytest.param(lambda: TimeoutError("read timed out"), id="socket-timeout"),
])
def test_title_block_structuring_outage_is_requeued_not_condemned(models, sheet, outage):
    """vLLM restarting must not send a good A0 sheet to a human to re-scan.

    The trap is specific and it is why the check sits where it does. When every
    structuring attempt raises, `structure_title_block` never sees a payload,
    so `validate_title_block({})` fills in the defaults and `is_readable` comes
    back false — which reads *exactly* like "the model looked at the crop and
    could not make it out". The infrastructure check therefore has to run
    BEFORE the readability gate; behind it, a routine vLLM restart during an
    import would file every sheet in flight as `title_block_unreadable`.

    Both failure shapes are checked: a refused connection (container down) and
    a timeout (container up but wedged). Neither is a property of the drawing.
    """
    # Call 1 is the text pass and succeeds, so the failure is isolated to the
    # title block — otherwise the run would raise at stage 5 and this test
    # would pass without ever reaching the code it names.
    struct = FakeChatClient([STRUCT_PAYLOAD, outage()])
    used = models(ocr=fake_ocr_client(), struct=struct)

    with pytest.raises(core.ModelServerUnavailable) as raised:
        core.process_image("sheet.png", image=sheet, stem="tb-struct-outage")

    assert "structuring server unreachable" in str(raised.value)
    assert "title block" in str(raised.value)
    # It retried the whole temperature schedule before giving up — a single
    # dropped connection should not requeue a sheet.
    assert used["struct"].call_count == 1 + len(core.STRUCT_TEMPERATURE_SCHEDULE)


def test_a_structuring_outage_never_returns_a_dirty_verdict(models, sheet):
    """Stated as its own assertion because the wrong answer is a *return*.

    `ModelServerUnavailable` is an exception precisely so this cannot be
    mistaken for a result. If the outage path ever regressed to returning
    `{"status": "dirty", "reason": "title_block_unreadable"}`, `pipeline_task`
    would commit it: the revision would be marked rejected, the sheet would
    leave the queue, and the retry that would have fixed it once the server
    came back would never happen. Asserting "raises" and "the result is not
    dirty" are different assertions, and this is the one with teeth.
    """
    struct = FakeChatClient([STRUCT_PAYLOAD, connection_refused("struct:8000")])
    models(ocr=fake_ocr_client(), struct=struct)

    result = None
    try:
        result = core.process_image("sheet.png", image=sheet, stem="not-dirty")
    except core.ModelServerUnavailable:
        pass

    assert result is None, (
        f"an unreachable structuring server produced a verdict instead of a "
        f"retry: {result if result is None else result.get('status')!r} / "
        f"{None if result is None else result.get('reason')!r}"
    )


def test_text_structuring_outage_never_files_a_sheet_ok_with_an_empty_bom(models, sheet):
    """The silent one: a lost bill of material looks exactly like no BOM.

    This is the worst of the three failure modes because it produces a
    *success*. The structuring pass fails, `result` stays at
    `EMPTY_TEXT_STRUCTURE`, and the sheet is filed `ok` with an empty bill of
    material, an empty revision list, no references — then pushed to Neo4j and
    Qdrant and never looked at again. Once stored, nothing distinguishes it
    from a drawing that genuinely carried no tables, and nothing downstream
    ever learns the extraction was attempted and lost.

    Across an outage that spans a few thousand sheets, that is a few thousand
    silently gutted drawings inside an archive that reports a clean import.
    """
    struct = FakeChatClient(fail_with=connection_refused("struct:8000"))
    used = models(ocr=fake_ocr_client(), struct=struct)

    with pytest.raises(core.ModelServerUnavailable) as raised:
        core.process_image("sheet.png", image=sheet, stem="text-struct-outage")

    assert "structuring server unreachable" in str(raised.value)
    assert "text regions" in str(raised.value)
    # It raised at stage 5 — before the title block was structured at all, so
    # the sheet never got close to being filed as anything.
    assert used["struct"].call_count == len(core.STRUCT_TEMPERATURE_SCHEDULE)


# ═════════════════════════════════════════════════════════════════════════════
# The rule: an unreachable OCR server is retried, not downgraded to a warning
# ═════════════════════════════════════════════════════════════════════════════
def test_text_region_ocr_outage_is_requeued_not_reduced_to_a_warning(models, sheet):
    """A region the server never saw is not an unreadable region.

    Failed text regions are deliberately non-fatal: one illegible corner of a
    sheet should not condemn the whole drawing, so the region is skipped with a
    warning. That rule is right for content and catastrophic for
    infrastructure. When the OCR container dies *after* the title block
    succeeded, every text region fails with a connection error and the sheet
    commits as `ready` with an intact title block, an empty text structure and
    nothing but warnings to show for it — indistinguishable, in the panel, from
    a sheet that simply had no text.

    So the failure is inspected before the warning is written: content failure
    → warning and carry on; infrastructure failure → the whole sheet goes back
    on the queue.
    """
    # Healthy through the title block and both neighbour bands, dead from the
    # first text region onwards: the exact shape of a mid-sheet outage.
    ocr = FakeChatClient([OCR_LAYOUT] * OCR_CALLS_BEFORE_TEXT_REGIONS
                         + [connection_refused("ocr:8080")])
    used = models(ocr=ocr, struct=fake_struct_client())

    with pytest.raises(core.ModelServerUnavailable) as raised:
        core.process_image("sheet.png", image=sheet, stem="text-ocr-outage")

    assert "OCR server unreachable" in str(raised.value)
    assert "text region #0" in str(raised.value)
    assert used["ocr"].call_count == (OCR_CALLS_BEFORE_TEXT_REGIONS
                                      + len(core.OCR_TEMPERATURE_SCHEDULE))
    # The structuring model was never asked to make sense of a sheet that had
    # only half been read.
    assert used["struct"].call_count == 0


def test_title_block_ocr_outage_is_requeued_not_filed_dirty(models, sheet):
    """The title block gates the sheet, so its OCR failure is the loudest one.

    The notebook this was ported from called every OCR failure dirty. That is
    correct for a smudged or torn block and wrong for a dead container, and the
    title block is the one region where "wrong" means the sheet is rejected
    outright rather than merely thinned out.
    """
    ocr = FakeChatClient(fail_with=connection_refused("ocr:8080"))
    used = models(ocr=ocr, struct=fake_struct_client())

    with pytest.raises(core.ModelServerUnavailable) as raised:
        core.process_image("sheet.png", image=sheet, stem="tb-ocr-outage")

    assert "OCR server unreachable" in str(raised.value)
    assert "title block" in str(raised.value)
    # The VLM fallback is deliberately NOT used here. It exists to rescue a
    # crop the OCR specialist could not read; running an entire outage-stricken
    # batch through the weaker general-purpose reader would quietly degrade
    # thousands of sheets instead of waiting two minutes for the container.
    assert used["struct"].call_count == 0


# ═════════════════════════════════════════════════════════════════════════════
# The other half: a genuine failure must still go dirty
# ═════════════════════════════════════════════════════════════════════════════
def test_a_genuinely_unreadable_title_block_still_goes_dirty(models, sheet):
    """The fix must not turn every failure into an infinite retry.

    This is the case the dirty verdict was built for: the server answered, the
    model looked at the crop, and it reported that the scan cannot be read.
    That is a fact about the paper, and a human with the original drawing is
    the only thing that fixes it — so the sheet must leave the queue and land
    in the rejected list with the model's reason attached.

    If this regressed to `ModelServerUnavailable`, the retry loop
    (`max_retries=999_999`, 120 s apart) would hold a permanently unreadable
    sheet in the queue forever, and the rejected queue operators work through
    would go quiet while the backlog grew.
    """
    unreadable = dict(DEFAULT_STRUCT_PAYLOAD, is_readable=False,
                      unreadable_reason="the scan is too faint to read")
    struct = FakeChatClient([STRUCT_PAYLOAD, json.dumps(unreadable, ensure_ascii=False)])
    used = models(ocr=fake_ocr_client(), struct=struct)

    result = core.process_image("sheet.png", image=sheet, stem="genuinely-unreadable")

    assert result["status"] == "dirty"
    # Every key field came back illegible, so the drawing number blanks first and
    # the sheet is set aside (no_drawing_number) rather than requeued forever.
    assert result["reason"] in SET_ASIDE_REASONS
    # The drawing number blanked, so that is the reason the detail carries.
    assert result["reason"] == "no_drawing_number"
    # One attempt, not the whole schedule: "I looked and could not read it" is
    # not a formatting error, and re-prompting only invites the model to invent
    # a plausible drawing number for a sheet nobody can check it against.
    assert used["struct"].call_count == 2


def test_a_title_block_the_ocr_cannot_read_is_read_from_its_image(models, sheet):
    """An OCR that reads nothing is no longer a reason to reject the sheet.

    Only the three key fields decide that, and the structuring model reading
    the title block holds its image: it reads the block itself - exactly what
    image_only mode always does - and the sheet is filed normally, with the
    OCR's failure recorded as info.

    The VLM fallback is still tried for every region the OCR gave up on (it is
    a content failure, not an outage), and fails too, so nothing reaches the
    title block pass but the image.
    """
    ocr = FakeChatClient([""])          # answers, but with nothing in it
    # Five fallbacks that read nothing - the title block, both bands, both text
    # regions - then the title block pass, which reads the image fine.
    struct = FakeChatClient(["", "", "", "", "", STRUCT_PAYLOAD])
    used = models(ocr=ocr, struct=struct)

    result = core.process_image("sheet.png", image=sheet, stem="empty-ocr-readable")

    assert result["status"] == "ok"
    title = result["final"]["title_block_structured"]
    assert title["drawing_number"] == SAMPLE_DRAWING_NUMBER
    codes = {w["code"]: w for w in result["final"]["warnings"]}
    assert codes["title_block_ocr_failed"]["severity"] == "info"

    # The title block pass got no OCR text to lean on - only the image.
    title_call = used["struct"].calls[5]
    texts = [part["text"] for part in title_call["messages"][1]["content"]
             if part.get("type") == "text"]
    assert any("There is no OCR text" in t for t in texts)


def test_a_title_block_nothing_can_read_still_goes_dirty(models, sheet):
    """Same rule one stage earlier, and it exercises the VLM fallback's limits.

    Here both models answer - neither is down - and both produce nothing
    usable: the OCR returns nothing, the fallback returns nothing, and the
    structuring model's reading of the title block is not an answer either. The
    key fields were never read, so the sheet goes to a person.
    """
    ocr = FakeChatClient([""])          # answers, but with nothing in it
    struct = FakeChatClient([""])       # the fallback reader is no better
    used = models(ocr=ocr, struct=struct)

    result = core.process_image("sheet.png", image=sheet, stem="empty-ocr")

    assert result["status"] == "dirty"
    assert result["reason"] in SET_ASIDE_REASONS

    # Every region burns its full retry schedule and one fallback each, and the
    # title block pass its own schedule. Pinned as exact numbers rather than
    # waved at: it is the cost of one hopeless sheet, and during an outage it
    # is the cost of every sheet in flight, so a change to it should be a
    # decision and not a surprise.
    regions = 3 + 2                     # title block, two bands, two text regions
    assert used["ocr"].call_count == regions * len(core.OCR_TEMPERATURE_SCHEDULE)
    assert used["struct"].call_count == regions + len(core.STRUCT_TEMPERATURE_SCHEDULE),         "the VLM fallback must be tried exactly once per region, never retried"


def test_a_sheet_with_no_title_block_still_goes_dirty(models, sheet):
    """A detector verdict, reached without asking any model server at all.

    Included so the outage tests cannot be satisfied by a pipeline that has
    stopped producing dirty verdicts altogether: this one never touches OCR or
    structuring, so it can only fail if the dirty path itself is broken.
    """
    # A detector that finds text regions and no title block — a scan of the
    # wrong side of the sheet, or a drawing whose block was cropped off.
    used = models(
        ocr=fake_ocr_client(), struct=fake_struct_client(),
        yolo=FakeDetector([{"label": "text", "conf": 0.9, "box": [0.04, 0.05, 0.44, 0.37]}]),
    )

    result = core.process_image("sheet.png", image=sheet, stem="no-title-block")

    assert result["status"] == "dirty"
    assert result["reason"] == "no_title_block"
    assert used["ocr"].call_count == 0, \
        "a sheet rejected by the detector must not cost any OCR time"


# ─── The detector, which is a model server like any other ────────────────────
# Detection used to run in-process, so "the detector is down" was not a state
# that could exist: a missing checkpoint raised FileNotFoundError on the first
# sheet and the import stopped. Now that it is a container, it can restart,
# OOM or drop a connection exactly like OCR and structuring — and a sheet
# caught in that window is a good sheet that must be requeued, not a drawing
# with no title block.


def test_a_detector_outage_is_requeued_not_filed_dirty(models, sheet):
    """The failure this test exists to prevent: a down detector returns no
    boxes, `select_title_block` sees none, and the sheet is filed
    `no_title_block` — a permanent verdict, on a perfectly good drawing, for
    every sheet in flight while the container restarts."""
    used = models(
        ocr=fake_ocr_client(), struct=fake_struct_client(),
        yolo=FakeDetector(fail_with=DetectionError(
            "detector service unreachable: [Errno 111] Connection refused")),
    )

    with pytest.raises(core.ModelServerUnavailable) as excinfo:
        core.process_image("sheet.png", image=sheet, stem="detector-down")

    assert "detector server unreachable" in str(excinfo.value)
    assert used["ocr"].call_count == 0, \
        "the sheet never got as far as OCR, so no OCR time should have been spent"


def test_a_detector_outage_names_the_pass_that_failed(models, sheet):
    """Two passes run over every sheet — the orientation probe on the raw scan,
    then the real detection on the corrected one. The probe is first, so that is
    the one an outage hits, and the message has to say so: an operator reading
    `detector server unreachable` in a worker log needs to know whether the
    stack fell over before or after rotation."""
    used = models(
        ocr=fake_ocr_client(), struct=fake_struct_client(),
        yolo=FakeDetector(fail_with=DetectionError("connect timeout")),
    )

    with pytest.raises(core.ModelServerUnavailable, match="orientation probe"):
        core.process_image("sheet.png", image=sheet, stem="detector-down-probe")

    assert used["yolo"].call_count == 1, \
        "the pipeline must give up on the first failed pass, not try the second"


# ─── The exhaustion path, which a fix to a NEIGHBOURING bug once broke ───────

def test_a_reachable_model_that_never_answers_still_reaches_a_human(monkeypatch):
    """No answer at all is not the same as an answer without a verdict.

    `validate_title_block` treats an OMITTED `is_readable` key as readable, on
    purpose: a model that returns a good title block but abbreviates its
    response should not have that reading thrown away.

    `structure_title_block` used to lean on the opposite behaviour. When every
    attempt raised, `result` stayed `{}` and it called `validate_title_block({})`
    — which, before that fix, came back unreadable and sent the sheet to the
    rejected queue. Afterwards the same call produced a *readable* title block
    with every field empty, so the sheet fell through to
    `invalid_drawing_number` and was salvaged as a non-standard document with
    nothing in it. A sheet nobody could structure became archive noise instead
    of a queue entry someone would work.

    The exhaustion path now says unreadable explicitly rather than letting a
    default decide for it.

    The failure injected here is a ValueError, deliberately NOT one of the
    infrastructure exception classes: an unreachable server raises
    ModelServerUnavailable before the readability gate (covered above), so the
    only way to reach this path is a server that answered and kept answering
    unusably.
    """
    monkeypatch.setattr(
        core, "struct_client", FakeChatClient(fail_with=ValueError("not JSON")))

    result, meta = core.structure_title_block(
        [{"category": "Text", "text": "unreadable smudge"}],
        Image.new("RGB", (60, 30), "white"),
    )

    assert core._is_infrastructure_failure(meta["error"]) is False, (
        "the injected failure must not look like infrastructure, or this test "
        "is exercising the wrong branch"
    )
    assert result["is_readable"] is False, (
        "a model that never returned a usable answer must not yield a readable "
        "title block - that is how an unstructurable sheet becomes an empty "
        "non-standard document instead of a rejected-queue entry"
    )
    assert result["drawing_number"] == ""
    assert result["drawing_number_status"] == "unreadable"
    assert result["unreadable_reason"], "the operator needs to be told why"
    assert meta["ok"] is False


# ═════════════════════════════════════════════════════════════════════════════
# image_only: the default mode, which has no title-block OCR at all
# ═════════════════════════════════════════════════════════════════════════════
# Everything above pins `ocr_text` because it tests that chain's failures. This
# section covers the mode that actually ships. The two must reach the same
# verdict on the same sheet — the switch is meant to change how the title block
# is read, not what counts as a readable one.

@pytest.fixture()
def image_only(monkeypatch):
    """Undo the module's autouse pin for the tests that want the real default."""
    monkeypatch.setattr(core, "TITLE_BLOCK_MODE", "image_only")


def test_image_only_reaches_the_same_clean_verdict(models, sheet, image_only):
    """The same synthetic sheet, the same fakes, the same answer. If this ever
    diverges from the ocr_text baseline above, the mode switch is changing the
    extraction rather than the route to it."""
    used = models(ocr=fake_ocr_client(), struct=fake_struct_client())

    result = core.process_image("sheet.png", image=sheet, stem="image-only")

    assert result["status"] == "ok"
    title = result["final"]["title_block_structured"]
    assert title["is_readable"] is True
    assert title["drawing_number"] == SAMPLE_DRAWING_NUMBER
    assert result["final"]["warnings"] == []

    # The whole point: the title block and both neighbour bands are not OCR'd,
    # so only the text regions are — three model calls saved on every sheet of
    # an 800k import. The structuring model is called three times either way:
    # the text pass, the title block, and the reference refinement, none of
    # which depend on which title-block mode is running.
    assert used["ocr"].call_count == 2
    assert used["struct"].call_count == 3


def test_image_only_records_the_skipped_stage_rather_than_omitting_it(
        models, sheet, image_only):
    """A stage trace has to stay comparable between the modes. A missing key
    reads as "this run crashed before stage 3"; an explicit skip reads as what
    it is."""
    models(ocr=fake_ocr_client(), struct=fake_struct_client())

    result = core.process_image("sheet.png", image=sheet, stem="image-only-trace")

    stage3 = result["stages"]["3_ocr_title_block"]
    assert stage3["mode"] == "image_only"
    assert "skipped" in stage3
    assert stage3["crop_size"][0] > 0 and stage3["crop_size"][1] > 0


def test_image_only_sends_a_wider_crop_than_the_detector_box(
        models, sheet, image_only):
    """The padding is what replaces the neighbour bands: the item numbers and
    issue text they used to fetch have to be inside this crop, or the mode has
    simply dropped them."""
    models(ocr=fake_ocr_client(), struct=fake_struct_client())

    result = core.process_image("sheet.png", image=sheet, stem="image-only-pad")

    crop_w, crop_h = result["stages"]["3_ocr_title_block"]["crop_size"]
    box = next(d["box"] for d in result["stages"]["2_detection"]["detections"]
               if d["is_selected_title_block"])
    assert crop_w > box[2] - box[0]
    assert crop_h > box[3] - box[1]


def test_a_detector_outage_is_still_requeued_in_image_only(models, sheet, image_only):
    """Detection runs before the title block in either mode, so this failure has
    to behave identically — a down detector is an outage, never a dirty sheet."""
    models(ocr=fake_ocr_client(), struct=fake_struct_client(),
           yolo=FakeDetector(fail_with=DetectionError("connection refused")))

    with pytest.raises(core.ModelServerUnavailable, match="detector server unreachable"):
        core.process_image("sheet.png", image=sheet, stem="image-only-detector")
