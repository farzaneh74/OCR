"""In-process stand-ins for the three model services the pipeline calls.

The pipeline reaches them through exactly three module-level names in
`app.pipeline.core` — `detect_regions`, `ocr_client` and `struct_client`. That
indirection is the test seam: monkeypatching those three names replaces every
network dependency in one line each, with no HTTP, no sockets and no weights.

    monkeypatch.setattr(core, "detect_regions", FakeDetector())
    monkeypatch.setattr(core, "ocr_client", fake_ocr_client())
    monkeypatch.setattr(core, "struct_client", fake_struct_client())

Everything here is deterministic and offline. Nothing imports torch, ultralytics,
httpx or openai — none of the first three are needed to build these shapes, and
importing the last would only be a slower way of doing the same.
"""
from __future__ import annotations

import json
from typing import Any, Iterable, Sequence

# ═════════════════════════════════════════════════════════════════════════════
#                              Region detector
# ═════════════════════════════════════════════════════════════════════════════
# The detector is an HTTP service now, so the surface to imitate is the client
# function `app.services.detection.detect`, not an ultralytics object:
#
#     detect(image, conf=...) -> [{"label": str,
#                                  "box": [x1, y1, x2, y2],
#                                  "conf": float}]
#
# That is the whole contract. The tensor-shaped scaffolding this file used to
# carry (`.cls[0]`, `.xyxy[0].tolist()`, a `names` map) is gone with the
# in-process model — the service resolves labels before answering.


# Fractions of the sheet, not pixels: the pipeline detects twice (an orientation
# probe on the raw scan, then the real pass on the corrected one) and tests feed
# crops of every size, so canned pixel boxes would fall outside most images.
# Scaling to whatever image arrives keeps one default usable everywhere.
#
# The geometry is not arbitrary. `detect_rotation()` scores the title block by
# how close its centre is to the bottom-right corner, so a title block at
# (0.84, 0.88) with a width ratio below STRIP_WIDTH_RATIO (0.55) makes k=0 win
# by ~0.75 — far more than ORIENT_MARGIN (0.05). A default that landed
# elsewhere would silently rotate every synthetic sheet.
#
# `mocks/model_server` serves the same rectangles under MOCK_ROLE=detector, and
# `sheets._TITLE_BLOCK` draws the title block at the first of them. All three
# have to agree or a "title block" crop comes back as blank paper.
DEFAULT_BOXES: list[dict[str, Any]] = [
    {"label": "title_block", "conf": 0.94, "box": [0.700, 0.780, 0.985, 0.970]},
    {"label": "text", "conf": 0.88, "box": [0.040, 0.050, 0.440, 0.370]},
    {"label": "text", "conf": 0.81, "box": [0.475, 0.100, 0.960, 0.460]},
]

# Used only when a call carries something with no measurable size.
_REFERENCE_SIZE = (1600, 1131)


class FakeDetector:
    """Drop-in for `app.services.detection.detect`. Call it; get canned boxes.

    `boxes` entries are `{"label": str, "box": [x1, y1, x2, y2], "conf": float}`.
    Coordinates may be absolute pixels or — when every value is <= 1.0 —
    fractions of the image passed to the call, which is how DEFAULT_BOXES is
    written. `conf` defaults to 0.9 and `label` to "text".

    `fail_with=` makes every call raise, which is how a detector outage is
    expressed. Pass a `DetectionError`: that is what the real client raises and
    what `run_yolo` translates into `ModelServerUnavailable`.
    """

    def __init__(self, boxes: list[dict] | None = None, *,
                 fail_with: BaseException | None = None) -> None:
        self._boxes: list[dict[str, Any]] = [
            dict(b) for b in (DEFAULT_BOXES if boxes is None else boxes)
        ]
        self.fail_with = fail_with
        # An affordance for assertions on how many passes the pipeline made
        # (it runs one probe plus one real pass).
        self.calls: list[dict[str, Any]] = []

    @property
    def call_count(self) -> int:
        return len(self.calls)

    def __call__(self, image: Any = None, conf: float | None = None,
                 **kwargs: Any) -> list[dict[str, Any]]:
        size = self._size_of(image)
        # Recorded BEFORE any raise, so a test asserting "the pipeline tried"
        # sees the failed attempt too.
        self.calls.append({"size": size, "conf": conf, "kwargs": dict(kwargs)})

        if self.fail_with is not None:
            raise self.fail_with

        return [
            {
                "label": str(b.get("label", "text")),
                "box": self._to_pixels(b["box"], size),
                "conf": float(b.get("conf", 0.9)),
            }
            for b in self._boxes
        ]

    @staticmethod
    def _size_of(source: Any) -> tuple[int, int]:
        size = getattr(source, "size", None)
        if isinstance(size, tuple) and len(size) == 2:
            return int(size[0]), int(size[1])
        return _REFERENCE_SIZE

    @staticmethod
    def _to_pixels(box: Sequence[float], size: tuple[int, int]) -> list[float]:
        x1, y1, x2, y2 = (float(v) for v in box)
        if max(x1, y1, x2, y2) <= 1.0:
            w, h = size
            return [x1 * w, y1 * h, x2 * w, y2 * h]
        return [x1, y1, x2, y2]


# ═════════════════════════════════════════════════════════════════════════════
#                          OpenAI-compatible chat client
# ═════════════════════════════════════════════════════════════════════════════
# The pipeline reads exactly four things off a completion:
#
#     response.choices[0].message.content
#     response.choices[0].finish_reason     (via getattr, for check_ocr_output)
#     response.usage.prompt_tokens / .completion_tokens   (inside try/except)
#
# so the object graph below is deliberately thin. It is attribute-based, not
# dict-based, because `check_ocr_output` treats a missing finish_reason as
# "fine" and a truncated one as a failure — a dict would silently take the
# wrong branch.


class _FakeMessage:
    __slots__ = ("role", "content", "tool_calls", "refusal")

    def __init__(self, content: str) -> None:
        self.role = "assistant"
        self.content = content
        self.tool_calls = None
        self.refusal = None


class _FakeChoice:
    __slots__ = ("index", "message", "finish_reason", "logprobs")

    def __init__(self, content: str, finish_reason: str) -> None:
        self.index = 0
        self.message = _FakeMessage(content)
        self.finish_reason = finish_reason
        self.logprobs = None


class _FakeUsage:
    __slots__ = ("prompt_tokens", "completion_tokens", "total_tokens")

    def __init__(self, prompt_tokens: int, completion_tokens: int) -> None:
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens
        self.total_tokens = prompt_tokens + completion_tokens


class FakeCompletion:
    """What `chat.completions.create(...)` returns."""

    __slots__ = ("id", "object", "created", "model", "choices", "usage",
                 "system_fingerprint")

    def __init__(self, content: str, model: str, finish_reason: str,
                 prompt_tokens: int) -> None:
        self.id = "chatcmpl-fake"
        self.object = "chat.completion"
        # Fixed, not time.time(): a timestamp is the one thing that would make
        # two otherwise identical runs differ.
        self.created = 0
        self.model = model
        self.choices = [_FakeChoice(content, finish_reason)]
        self.usage = _FakeUsage(prompt_tokens, max(1, len(content) // 4))
        self.system_fingerprint = "fake-chat-client"


class _Completions:
    __slots__ = ("_client",)

    def __init__(self, client: "FakeChatClient") -> None:
        self._client = client

    def create(self, *args: Any, **kwargs: Any) -> FakeCompletion:
        return self._client._create(args, kwargs)


class _Chat:
    __slots__ = ("completions",)

    def __init__(self, client: "FakeChatClient") -> None:
        self.completions = _Completions(client)


class FakeChatClient:
    """Drop-in for `openai.OpenAI` — supports `.chat.completions.create(...)`.

    Responses are served in order and the LAST one repeats once the list runs
    out. That matters: `ocr_image` and `structure_title_block` retry across a
    temperature schedule, so a client that raised IndexError on the second
    attempt would fail the very tests the retry logic exists for.

    Two ways to make a call fail:
      * `fail_with=SomeError(...)` — every call raises it, for the "server is
        down" path (`_is_infrastructure_failure` reads the exception's class
        name out of the formatted string, so pass a realistically named one,
        e.g. `APIConnectionError`).
      * an `Exception` instance inside `responses` — that one call raises and
        the following calls carry on, which is how "fails twice, then succeeds"
        is expressed.

    Every request is recorded in `calls` as the raw kwargs dict, so a test can
    assert on the model name, the temperature schedule, `response_format`, or
    the exact prompt that was sent.
    """

    def __init__(self, responses: list[str] | None = None, *,
                 fail_with: Exception | None = None) -> None:
        self.responses: list[Any] = list(responses) if responses else [""]
        self.fail_with = fail_with
        self.calls: list[dict[str, Any]] = []
        # `finish_reason` is settable so a test can drive check_ocr_output's
        # "truncated_output" branch without inventing a 32k-token string.
        self.finish_reason = "stop"
        self.chat = _Chat(self)

    # -- assertions helpers (not part of the openai API) -----------------------
    @property
    def call_count(self) -> int:
        return len(self.calls)

    @property
    def last_call(self) -> dict[str, Any] | None:
        return self.calls[-1] if self.calls else None

    # -- internals ------------------------------------------------------------
    def _create(self, args: tuple, kwargs: dict) -> FakeCompletion:
        record = dict(kwargs)
        if args:
            record["_args"] = args
        # Recorded BEFORE any raise: a test asserting "the pipeline retried
        # three times" needs the failed attempts too.
        self.calls.append(record)

        if self.fail_with is not None:
            raise self.fail_with

        index = min(len(self.calls) - 1, len(self.responses) - 1)
        item = self.responses[index]
        if isinstance(item, BaseException):
            raise item

        return FakeCompletion(
            content=str(item),
            model=str(kwargs.get("model", "fake-model")),
            finish_reason=self.finish_reason,
            prompt_tokens=_rough_prompt_tokens(kwargs.get("messages")),
        )


def _rough_prompt_tokens(messages: Any) -> int:
    """A stable, cheap token count. Only its stability matters — the pipeline
    logs the number and never acts on it."""
    if not isinstance(messages, Iterable) or isinstance(messages, (str, bytes)):
        return 1
    total = 0
    for message in messages:
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, str):
            total += len(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    total += len(part["text"])
    return max(1, total // 4)


# ═════════════════════════════════════════════════════════════════════════════
#                              Canned payloads
# ═════════════════════════════════════════════════════════════════════════════
# The sample number is the one used throughout the test suite and by
# `synthetic_sheet()`. It has to survive `normalize_drawing_number()` with
# status "ok" (NN-NN-NN-A-XX-NNN), or the pipeline files the sheet as dirty
# before the assertion under test is ever reached.
SAMPLE_DRAWING_NUMBER = "34-04-01-M-U4-501"

# A dots.mocr answer: a JSON array of layout elements, each with bbox/category/
# text, tables as HTML and everything else as Markdown — exactly what
# DOTS_OCR_PROMPT asks for and what `_parse_ocr_payload` expects. Persian and
# Latin are mixed because real sheets in this archive are.
DEFAULT_OCR_ELEMENTS: list[dict[str, Any]] = [
    {"bbox": [18, 12, 512, 58], "category": "Title",
     "text": "شرکت فولاد مبارکه اصفهان — MOBARAKEH STEEL COMPANY"},
    {"bbox": [18, 66, 512, 104], "category": "Text",
     "text": f"DWG. NO. / شماره نقشه: {SAMPLE_DRAWING_NUMBER}"},
    {"bbox": [18, 110, 512, 146], "category": "Text",
     "text": "REV / بازنگری: A2    SIZE / اندازه: A1    SCALE / مقیاس: 1:50"},
    {"bbox": [18, 152, 512, 208], "category": "Text",
     "text": "TITLE / عنوان: نقشه لوله‌کشی آب خنک‌کننده واحد ۴ — "
             "COOLING WATER PIPING LAYOUT, UNIT 4"},
    {"bbox": [18, 214, 512, 248], "category": "Text",
     "text": "CONTRACTOR / پیمانکار: italianpiantic"},
    {"bbox": [18, 256, 512, 292], "category": "Text",
     "text": "ITEM NO / شماره آیتم: 02.M.02"},
    {"bbox": [18, 300, 512, 386], "category": "Table",
     "text": "<table><tr><th>REV</th><th>DATE</th><th>DESCRIPTION</th>"
             "<th>BY</th></tr>"
             "<tr><td>A</td><td>1402/03/11</td><td>صدور اولیه — "
             "ISSUED FOR CONSTRUCTION</td><td>M.R.</td></tr>"
             "<tr><td>A2</td><td>1403/08/02</td><td>اصلاح مسیر خط ۸ اینچ — "
             "8&quot; LINE ROUTING REVISED</td><td>S.K.</td></tr></table>"},
]

# The structuring model is asked for two completely different objects — the
# title block and the three tables — but the pipeline talks to ONE client for
# both, in the same run. Merging the two shapes into a single default lets a
# test drive a whole `process_image()` with one fake: `validate_title_block()`
# reads only TITLE_BLOCK_KEYS and `structure_text_only()` reads only the four
# list keys, and each ignores the other's fields.
DEFAULT_STRUCT_PAYLOAD: dict[str, Any] = {
    # -- title block --
    "is_readable": True,
    "unreadable_reason": "",
    "drawing_number": SAMPLE_DRAWING_NUMBER,
    "sheet_number": "",
    # A letter code, never a bare digit: `validate_title_block()` rejects a
    # numeric revision that equals the sheet number, and a letter can never
    # trip that rule no matter what sheet number a test sets.
    "revision": "A2",
    "size": "A1",
    "scale": "1:50",
    "description": "COOLING WATER PIPING LAYOUT, UNIT 4",
    "item_number": ["02.M.02"],
    "contractor": "italianpiantic",
    # -- the three tables + free text --
    "bill_of_material": [
        {"ITEM": "1", "DESCRIPTION": "PIPE, SEAMLESS, 8\" SCH40",
         "QTY": "24", "MATERIAL": "ASTM A106 Gr.B", "REMARKS": ""},
        {"ITEM": "2", "DESCRIPTION": "ELBOW 90 DEG, 8\"",
         "QTY": "6", "MATERIAL": "ASTM A234 WPB", "REMARKS": "BW"},
    ],
    "revision_list": [
        {"revision": "A", "date": "1402/03/11",
         "description": "ISSUED FOR CONSTRUCTION", "by": "M.R."},
        {"revision": "A2", "date": "1403/08/02",
         "description": "8\" LINE ROUTING REVISED", "by": "S.K."},
    ],
    "reference_dwg": [
        {"drawing_number": "34-04-01-M-U4-502",
         "drawing_number_raw": "34-04-01-M-U4-502",
         "description": "PIPING PLAN — SHEET 2"},
        # Written the way reference tables really are: the shared prefix is
        # dashed away, and `expand_reference_rows()` has to rebuild it.
        {"drawing_number": "34-04-01-M-U4-503",
         "drawing_number_raw": "-------------503",
         "description": "PIPING PLAN — SHEET 3"},
    ],
    "other_texts": [
        "NOTES / یادداشت‌ها:",
        "1. ALL DIMENSIONS ARE IN MILLIMETERS UNLESS OTHERWISE NOTED.",
        "۲. کلیه جوش‌ها مطابق استاندارد ASME B31.3 انجام شود.",
    ],
}


def fake_ocr_client(text: str | None = None) -> FakeChatClient:
    """A chat client that answers like dots.mocr.

    With no argument it returns the canned title-block layout. Passing `text`
    wraps that string in a single Text element, so the caller's string comes out
    of the pipeline as `elements[0]["text"]` while the response stays valid
    layout JSON — which keeps `meta["parse_ok"]` true, the way a real successful
    OCR call behaves. To exercise the non-JSON degradation path instead, build
    the client directly: `FakeChatClient(["not json at all"])`.
    """
    if text is None:
        elements = DEFAULT_OCR_ELEMENTS
    else:
        elements = [{"bbox": [0, 0, 100, 40], "category": "Text", "text": text}]
    return FakeChatClient([json.dumps(elements, ensure_ascii=False)])


def refine_reply(payload: dict[str, Any] | None = None) -> str:
    """The answer stage 6c expects: the reference list, corrected.

    The refinement pass runs on every sheet that has references, so a scenario
    that does not answer it leaves the pass retrying its whole temperature
    schedule against a reply meant for some earlier stage. That inflates
    `call_count` by two and buries a warning in every result — neither of which
    is what the test under it was trying to say.

    Returns the references unchanged by default, which is the common real
    outcome: most rows are already right, and a pass that rewrote everything
    would have misunderstood its job.
    """
    body = ({"reference_dwg": DEFAULT_STRUCT_PAYLOAD["reference_dwg"]}
            if payload is None else payload)
    return json.dumps(body, ensure_ascii=False)


def fake_struct_client(payload: dict | None = None) -> FakeChatClient:
    """A chat client that answers like the structuring LLM.

    The default payload carries the title-block fields AND the three tables at
    once, so one client can serve both structuring calls of a single
    `process_image()` run. Passing `payload` replaces it wholesale — it is
    serialised verbatim, including a deliberately wrong shape, since the
    pipeline's coercion of non-list table values is worth testing too.
    """
    body = DEFAULT_STRUCT_PAYLOAD if payload is None else payload
    return FakeChatClient([json.dumps(body, ensure_ascii=False)])
