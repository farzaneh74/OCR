"""MOCK model server — one process that stands in for all four GPU services.

Every one of this system's model dependencies needs a GPU and is therefore
absent from CI, from developer laptops and from any machine that is not the
plant server:

    detection    services/detector        own FastAPI shape   /v1/detect
    OCR          dots.mocr on llama.cpp   OpenAI-compatible   /v1/chat/completions
    structuring  Qwen on vLLM             OpenAI-compatible   /v1/chat/completions
    embedding    services/embedding       own FastAPI shape   /v1/embeddings

They speak only three wire protocols between them, so one small FastAPI app can
impersonate all four. Point `DETECTOR_BASE_URL`, `OCR_BASE_URL`,
`STRUCT_BASE_URL` and `EMBEDDING_BASE_URL` at instances of this server — or use
`docker-compose.mock.yml`, which swaps the four containers in place — and the
entire stack runs with no GPU, no weights and no network.

WHAT THIS IS NOT: a model. Every answer is canned and seeded from a hash of the
request. It is wire-compatible, not intelligent, and `/health` and `/v1/models`
both say so in as many words, because a mock that is mistaken for the real
service in a deployed environment silently fills an archive with invented
drawing numbers.

Two rules shaped the code:

  * Deterministic. Same request in, same bytes out — always, in any process, on
    any machine. Pseudo-randomness is derived from BLAKE2b over the request
    rather than from `random`, whose stream is only guaranteed stable for a
    given seeding call sequence within one interpreter version. A flaky mock is
    worse than no mock.
  * Failure has to be reachable. The pipeline's retry ladder, its VLM fallback
    and its "the server was down, do not condemn the sheet" branch are the parts
    most worth testing and the hardest to trigger against a healthy service, so
    `MOCK_FAIL_MODE` (or the `X-Mock-Fail` header) can make any call time out,
    return malformed JSON, return nothing, or fail with a 500.

  * Problems on demand. A mock that is always right never fills the "set aside"
    and "needs review" worklists, so those pages cannot be looked at on a
    development stack. `MOCK_PROBLEMS` makes a share of sheets - chosen by
    their own content, so the same sheet always gets the same fate - come back
    with the faults a real model produces. Off unless asked for.

Role selection: `MOCK_ROLE=ocr|struct|embedding|detector|auto`, default `auto`,
in which one instance answers on every route and picks the response SHAPE from
the request itself — see `_answer_kind()`. That is deliberately content-based rather
than model-name-based, because the pipeline's VLM fallback calls the STRUCT
model with the OCR prompt and then parses the answer as OCR layout; a mock that
switched on the model name alone would hand it structured JSON and the fallback
path would never work.
"""
# NOTE: no `from __future__ import annotations` here, unlike the rest of the
# codebase. FastAPI resolves this module's pydantic models from its annotations
# at import time, and stringised annotations only resolve when the module is
# registered in sys.modules — which is true under uvicorn but not when a test
# loads this file directly by path. The typing below is written out explicitly
# (Optional/Union/List) so nothing is lost by leaving the import out.
import asyncio
import hashlib
import json
import os
import struct
from typing import Any, Dict, List, Optional, Sequence, Tuple, TypeVar, Union

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

T = TypeVar("T")

# Frozen clock for every `created` field. See `_completion()`.
_CREATED = 1700000000

MOCK_BANNER = ("MOCK MODEL SERVER — deterministic canned responses. "
               "This is NOT a real model and must never serve production traffic.")


# ═════════════════════════════════════════════════════════════════════════════
#                                  Configuration
# ═════════════════════════════════════════════════════════════════════════════
def _env(name: str, default: str) -> str:
    return os.getenv(name, default).strip()


# Model names default to the application's own defaults (app/core/config.py), so
# a request built from an unmodified .env is recognised without extra wiring.
ROLE = _env("MOCK_ROLE", "auto").lower()
OCR_MODEL_NAME = _env("MOCK_OCR_MODEL_NAME", "model")
STRUCT_MODEL_NAME = _env("MOCK_STRUCT_MODEL_NAME", "Arash-LLM")
EMBEDDING_MODEL_NAME = _env(
    "MOCK_EMBEDDING_MODEL_NAME", "jinaai/jina-embeddings-v5-omni-small-retrieval")

# The real service does not know its own width until it has embedded something
# once, and the weights are not available here to ask. The number below is
# therefore a CHOICE, not a measurement: the application sizes its Qdrant
# collection from whatever `/v1/models` reports, so any consistent value works
# — but a collection built against the mock will not accept vectors from the
# real model unless this matches it. Set MOCK_EMBEDDING_DIM if it does not.
EMBEDDING_DIM = int(_env("MOCK_EMBEDDING_DIM", "1024"))

# The checkpoint the detector role claims to be running. A path, like the real
# service reports, so `/health` output looks the same shape in both.
DETECTOR_MODEL_NAME = _env("MOCK_DETECTOR_MODEL_NAME", "/models/best-26s.pt")

# Canned detections, as FRACTIONS of the sheet — the mock never decodes the
# image (this container has no Pillow and no torch, which is the whole point of
# it), so it scales these against the width and height the request declares.
#
# These rectangles are the same ones `tests/fakes/models.py:DEFAULT_BOXES`
# serves in-process and `tests/fakes/sheets.py` draws on a synthetic sheet. All
# three must agree: the geometry puts the title block in the bottom-right
# corner, which is where `detect_rotation()` expects to find it, and a block
# anywhere else would make the pipeline rotate every sheet it is given.
DETECTOR_BOXES = [
    {"label": "title_block", "conf": 0.94, "box": [0.700, 0.780, 0.985, 0.970]},
    {"label": "text", "conf": 0.88, "box": [0.040, 0.050, 0.440, 0.370]},
    {"label": "text", "conf": 0.81, "box": [0.475, 0.100, 0.960, 0.460]},
]
DETECTOR_CLASS_NAMES = {0: "text", 1: "title_block"}

# How long a `timeout` failure stalls before answering. Comfortably longer than
# OCR_TIMEOUT_SECONDS (180) and STRUCT_TIMEOUT_SECONDS (240) so the CLIENT is
# the one that gives up — which is what the pipeline's error handling reads.
FAIL_TIMEOUT_SECONDS = float(_env("MOCK_FAIL_TIMEOUT_SECONDS", "600"))

FAIL_MODES = {"none", "timeout", "malformed", "empty", "http500",
              # Extras beyond the four required ones: `check_ocr_output()` has a
              # dedicated branch for each, and neither is reachable through the
              # other modes.
              "truncated", "repetition"}


class _MockState:
    """Mutable knobs. Env sets the defaults; `/__mock__/config` overrides them
    at runtime so an integration test can inject a failure into a running stack
    without restarting the container."""

    def __init__(self) -> None:
        self.fail_mode = _env("MOCK_FAIL_MODE", "none").lower()
        # 0 = fail every matching call. n > 0 = fail the next n calls, then
        # recover, which is how "retries succeed on the third attempt" is set up.
        self.fail_times = int(_env("MOCK_FAIL_TIMES", "0"))
        self.calls = 0
        self.failures = 0

    def next_failure(self, header_mode: Optional[str]) -> str:
        """Decide whether THIS call fails, and how. Per-request headers win over
        the configured mode so a single call can be poisoned in isolation."""
        mode = (header_mode or self.fail_mode or "none").lower()
        if mode in ("", "none"):
            return "none"
        if mode not in FAIL_MODES:
            return "none"
        if header_mode:
            self.failures += 1
            return mode
        if self.fail_times and self.failures >= self.fail_times:
            return "none"
        self.failures += 1
        return mode


STATE = _MockState()


# ═════════════════════════════════════════════════════════════════════════════
#                       Problems on demand (MOCK_PROBLEMS)
# ═════════════════════════════════════════════════════════════════════════════
# What each scenario makes the application do - the verdicts are the real
# pipeline's, not the mock's, so a scenario is only as good as the pipeline
# agreeing with it. Each was run through the backend's own pipeline against this
# server; change one here and do the same.
#
#   scope     scenario                  the sheet ends up            dashboard card
#   detector  no_title_block            SET ASIDE   (no_title_block)        کنار گذاشته شده
#   detector  conflicting_title_blocks  needs review (conflicting_title_blocks)  نیازمند بررسی
#   detector  detector_unavailable      PROCESSING ERROR (model_server_unavailable)  خطا در پردازش
#   title     unreadable_key            SET ASIDE   (title_block_unreadable)  کنار گذاشته شده
#   title     no_drawing_number         SET ASIDE   (no_drawing_number)      کنار گذاشته شده
#   title     off_standard              needs review (drawing_number_off_standard)  نیازمند بررسی
#   title     illegible_secondary       (title_block_fields_illegible — log only)
#   title     off_format_item           has warning (item_number_off_format)     هشداردارها
#   text      invalid_reference         has warning (reference_invalid)          هشداردارها
#   refine    items_added               (refine_items_added — log only)
#
# A sheet that rolls no problem in any scope files cleanly — نرمال. With
# MOCK_PROBLEMS=mixed the five cards (نرمال، نیازمند بررسی، هشداردارها، کنار
# گذاشته شده، خطا در پردازش) all fill from a single upload batch.
#
# detector_unavailable makes the mock answer /v1/detect with an HTTP 500 for the
# chosen sheets, deterministically by their image, on every attempt. The pipeline
# reads that as an unreachable model server, requeues the sheet a few times, and
# then sets it aside as `model_server_unavailable` — the خطا در پردازش bucket.
# On the dev stack keep the outage backoff short (see docker-compose.dev.yml) so
# these resolve in seconds rather than minutes.
PROBLEM_SCENARIOS: Dict[str, Tuple[str, ...]] = {
    "detector": ("no_title_block", "conflicting_title_blocks", "detector_unavailable"),
    "title": ("unreadable_key", "no_drawing_number", "off_standard",
              "illegible_secondary", "off_format_item"),
    "text": ("invalid_reference",),
    "refine": ("items_added",),
}
_ALL_SCENARIOS = {name for names in PROBLEM_SCENARIOS.values() for name in names}


def _enabled_scenarios(raw: str) -> frozenset:
    """`none` (default), `mixed` / `all`, or a comma list of scenario names."""
    raw = raw.strip().lower()
    if raw in ("", "none", "off", "0"):
        return frozenset()
    if raw in ("mixed", "all", "1", "on"):
        return frozenset(_ALL_SCENARIOS)
    names = {part.strip() for part in raw.split(",") if part.strip()}
    unknown = names - _ALL_SCENARIOS
    if unknown:
        raise SystemExit(f"MOCK_PROBLEMS: unknown scenario(s) {sorted(unknown)}; "
                         f"expected none, mixed, or any of {sorted(_ALL_SCENARIOS)}")
    return frozenset(names)


PROBLEMS = _enabled_scenarios(_env("MOCK_PROBLEMS", "none"))
# The share of sheets that get a problem, overall. Each scope with a scenario
# switched on rolls for its own share of it, so the sheets come back with a mix:
# some set aside, some needing review, the rest clean.
PROBLEM_RATE = min(1.0, max(0.0, float(_env("MOCK_PROBLEM_RATE", "0.5"))))


# One sheet makes several text-structuring calls (one per text region) and each
# is seeded by its own text, so each rolls on its own. Weighted down so a sheet
# is not almost certain to get the problem.
_SCOPE_WEIGHT = {"text": 0.35}


def _problem(seed: bytes, scope: str) -> Optional[str]:
    """The scenario this sheet gets in this scope, or None. Decided by the seed
    alone, so a retry - or a re-upload of the same file - gets the same answer."""
    options = [name for name in PROBLEM_SCENARIOS[scope] if name in PROBLEMS]
    if not options:
        return None
    scopes = sum(1 for names in PROBLEM_SCENARIOS.values()
                 if any(n in PROBLEMS for n in names))
    chance = PROBLEM_RATE / scopes * _SCOPE_WEIGHT.get(scope, 1.0)
    if _index(seed, f"problem:{scope}", 1000) >= int(chance * 1000):
        return None
    return _pick(seed, f"scenario:{scope}", options)


# ═════════════════════════════════════════════════════════════════════════════
#                                  Determinism
# ═════════════════════════════════════════════════════════════════════════════
def _seed(*parts: Union[str, bytes]) -> bytes:
    h = hashlib.blake2b(digest_size=32)
    for part in parts:
        data = part.encode("utf-8") if isinstance(part, str) else part
        # Length-prefixed so ("ab", "c") and ("a", "bc") are different seeds.
        h.update(len(data).to_bytes(8, "big"))
        h.update(data)
    return h.digest()


def _stream(seed: bytes, n_bytes: int) -> bytes:
    """A deterministic byte stream of any length, in counter mode.

    BLAKE2b rather than `random`: this has to produce the same bytes under every
    CPython release and on every platform, and the seed has to be an arbitrary
    hash rather than an int.
    """
    out = bytearray()
    counter = 0
    while len(out) < n_bytes:
        out += hashlib.blake2b(counter.to_bytes(8, "big"), key=seed[:64],
                               digest_size=64).digest()
        counter += 1
    return bytes(out[:n_bytes])


def _pick(seed: bytes, salt: str, options: Sequence[T]) -> T:
    return options[_index(seed, salt, len(options))]


def _index(seed: bytes, salt: str, modulus: int) -> int:
    raw = hashlib.blake2b(salt.encode("utf-8"), key=seed[:64],
                          digest_size=8).digest()
    return int.from_bytes(raw, "big") % max(1, modulus)


def _number(seed: bytes, salt: str, low: int, high: int) -> int:
    return low + _index(seed, salt, high - low + 1)


def unit_vector(seed: bytes, dim: int) -> List[float]:
    """A deterministic unit-norm vector derived from `seed`.

    Unit norm because the application compares vectors by cosine similarity;
    unnormalised mock vectors would still "work" but would score nothing like
    the real ones, and a test asserting on a similarity threshold would be
    testing the mock's magnitude rather than the code.

    Identical input text therefore yields an identical vector, which is the
    property retrieval tests need: two documents with the same text must be
    exact neighbours, and a re-index of unchanged data must not move anything.
    """
    raw = _stream(seed, dim * 4)
    # int32 -> [-1, 1): a symmetric distribution, so the vectors spread over the
    # whole sphere instead of clustering in one orthant.
    values = [v / 2147483648.0 for v in struct.unpack(f">{dim}i", raw)]
    norm = sum(v * v for v in values) ** 0.5
    if norm == 0.0:  # unreachable in practice; keeps the function total
        values[0], norm = 1.0, 1.0
    return [v / norm for v in values]


# ═════════════════════════════════════════════════════════════════════════════
#                     The drawing this request is "about"
# ═════════════════════════════════════════════════════════════════════════════
# Every canned answer is built from one derived identity so that the OCR text
# and the structured JSON for the SAME sheet agree with each other. They do
# agree in practice because the pipeline sends the same title-block crop to both
# the OCR model and the structuring model, so both requests hash to the same
# seed — an end-to-end run through the mock produces a coherent document rather
# than two unrelated halves.

# GS-Y-00 2.3.2: NN-NN-NN-A-XX-NNN. The "A" position is the only guaranteed
# alphabetic one; XX is alphanumeric and these are real sub-department codes
# from ENCLOSURE 2. Anything that fails `normalize_drawing_number()` would be
# filed as a dirty sheet and the mock would be untestable end to end.
_FIXED_CODE = "34"           # Engineering/Supply. 99 exists but only for units 17/21.
_DEPT_CODES = "ABCDEFIJKLMNOPRSTUVW"
_SUB_CODES = ["U4", "91", "10", "20", "54", "80", "A9", "3C", "3H", "BB", "PE", "D1"]

# Ordered by `revision_rank()`, not alphabetically: numbers first and by value
# ("0" and two-digit "12" are real), then the letters, each with its one-digit
# sub-series INSIDE it, so A1 and A2 sit between A and B. The revision table is
# built by slicing this ladder, and an unsorted list would produce a history
# that runs backwards. `validate_title_block()` re-prompts a numeric revision
# that equals a numeric sheet number - the classic "003 sheet number leaked into
# the empty REV box" failure - which is why the mock's sheet numbers below never
# collide with these as numbers.
_REVISIONS = ["0", "1", "12", "A", "A1", "A2", "B", "B1", "B5", "C", "C2", "D", "E"]
_SIZES = ["A0", "A1", "A2", "A3", "A4"]
_ALNUM_SHEETS = ["AC2", "C02", "B01", "E12"]
_SCALES = ["1:1", "1:5", "1:10", "1:20", "1:25", "1:50", "1:100", "N.T.S."]
_CONTRACTORS = ["italianpiantic", "italianpiantic", "italianpiantic",
                "MSC ENGINEERING DEPT.", "IRITEC"]
# Item numbers come from a FIXED pool, and that is the whole point of them.
#
# They used to be built per sheet as f"{unit}.{dept}.{1..99}" - 27 units x 20
# dept letters x 99 numbers, all derived from the sheet's own seed, so two
# sheets essentially never landed on the same code. Measured over 400 sheets:
# 789 distinct items, every one used once or twice. In the graph that is one
# Item node per document with a single HAS_ITEM edge, which shows nothing at
# all - "which drawings involve this equipment" is the question Item exists to
# answer, and it could not be asked.
#
# A pool this size against a few hundred sheets gives every item a healthy
# handful of documents, so HAS_ITEM actually fans in. `_CONTRACTORS` above has
# always worked this way, which is why contractors were the one node type that
# looked right in the graph.
#
# The format is unchanged - NN.X.NN, matching the archive's real item codes and
# the "02.M.02" the test suite pins.
# One pool PER DISCIPLINE, keyed off the sheet's own title below, so an item is
# something the drawing could plausibly carry: a cooling-water piping layout
# lists pumps and valves, an MCC single-line lists breakers and starters. A flat
# pool shared across all six disciplines put switchgear on furnace sections,
# which is worse than useless in a graph whose whole purpose is "which drawings
# involve this equipment".
#
# The dept letter matches the discipline (M mechanical, P process, S structural,
# E electrical, C civil, I instrumentation), which is also how the real archive
# codes them.
_ITEM_POOLS = {
    "piping": ["02.M.02", "02.M.07", "02.M.14", "11.M.06", "11.M.21"],
    "process": ["07.P.05", "07.P.18", "07.P.23", "19.P.01", "19.P.12"],
    "structural": ["13.S.04", "13.S.17", "13.S.29", "25.S.07", "25.S.19"],
    "electrical": ["04.E.01", "04.E.09", "04.E.22", "16.E.08", "16.E.25"],
    "civil": ["05.C.03", "05.C.11", "05.C.26", "21.C.03", "21.C.16"],
    "instrument": ["09.I.02", "09.I.13", "09.I.31", "27.I.02", "27.I.10"],
}

# (Persian title, English title, discipline). The third field is what selects
# the item pool above - it is not printed anywhere, it only decides which items
# a sheet with this title can plausibly reference.
_DESCRIPTIONS = [
    ("نقشه لوله‌کشی آب خنک‌کننده", "COOLING WATER PIPING LAYOUT", "piping"),
    ("چیدمان تجهیزات واحد اکسیژن", "OXYGEN PLANT EQUIPMENT ARRANGEMENT", "process"),
    ("مقطع طولی کوره بلند", "BLAST FURNACE LONGITUDINAL SECTION", "structural"),
    ("دیاگرام تک‌خطی تابلو برق", "SINGLE LINE DIAGRAM — MCC PANEL", "electrical"),
    ("جزئیات فونداسیون نوار نقاله", "CONVEYOR FOUNDATION DETAILS", "civil"),
    ("نقشه ابزار دقیق و کنترل", "INSTRUMENTATION AND CONTROL LAYOUT", "instrument"),
]


class SheetIdentity:
    """The canned facts about one imaginary drawing sheet."""

    __slots__ = ("seed", "unit", "section", "dept", "sub", "progressive",
                 "revision", "size", "scale", "fa_title", "en_title",
                 "contractor", "sheet_number", "item_numbers", "discipline")

    def __init__(self, seed: bytes) -> None:
        self.seed = seed
        self.unit = f"{_number(seed, 'unit', 1, 27):02d}"
        self.section = f"{_number(seed, 'section', 1, 40):02d}"
        self.dept = _pick(seed, "dept", _DEPT_CODES)
        self.sub = _pick(seed, "sub", _SUB_CODES)
        self.progressive = f"{_number(seed, 'progressive', 1, 999):03d}"
        self.revision = _pick(seed, "revision", _REVISIONS)
        self.size = _pick(seed, "size", _SIZES)
        self.scale = _pick(seed, "scale", _SCALES)
        self.fa_title, self.en_title, self.discipline = _pick(seed, "title", _DESCRIPTIONS)
        self.contractor = _pick(seed, "contractor", _CONTRACTORS)
        # Most sheets in this archive carry no sheet number at all, and the
        # pipeline has explicit "never invent one" logic; the mock has to
        # exercise the empty case far more often than the populated one.
        # Printed ones are mostly three digits, and sometimes letters and
        # digits mixed ("AC2", "C02") - kept exactly as printed, never padded.
        self.sheet_number = ("" if _index(seed, "has_sheet", 4)
                             else _pick(seed, "sheet_alnum", _ALNUM_SHEETS)
                             if not _index(seed, "sheet_kind", 3)
                             else f"{_number(seed, 'sheet', 20, 60):03d}")
        # Deduped: two draws from a 26-entry pool collide often enough to
        # matter, and a sheet listing the same item twice is not a thing. The
        # old per-sheet formula could produce duplicates too.
        items: List[str] = []
        for i in range(1 + _index(seed, "item_count", 3)):
            code = _pick(seed, f"item{i}", _ITEM_POOLS[self.discipline])
            if code not in items:
                items.append(code)
        self.item_numbers = items

    @property
    def core(self) -> str:
        return "-".join([_FIXED_CODE, self.unit, self.section, self.dept,
                         self.sub, self.progressive])

    @property
    def full_number(self) -> str:
        return f"{self.core}-{self.sheet_number}" if self.sheet_number else self.core

    @property
    def description(self) -> str:
        return f"{self.en_title} / {self.fa_title}"

    def sibling(self, offset: int) -> str:
        """Another sheet in the same series — what a reference table lists."""
        progressive = (int(self.progressive) + offset - 1) % 999 + 1
        return "-".join([_FIXED_CODE, self.unit, self.section, self.dept,
                         self.sub, f"{progressive:03d}"])


# ═════════════════════════════════════════════════════════════════════════════
#                            Canned OCR (dots.mocr)
# ═════════════════════════════════════════════════════════════════════════════
# DOTS_OCR_PROMPT asks for "a single JSON object" of layout elements with bbox /
# category / text, tables as HTML and everything else as Markdown. The pipeline
# accepts either a bare array or an object wrapping one (`_parse_ocr_payload`
# looks for "elements"/"layout"); a bare array is what dots.mocr actually emits,
# so that is what is returned here.
_PERSIAN_NOTES = [
    "کلیه ابعاد بر حسب میلی‌متر است مگر آنکه خلاف آن ذکر شده باشد.",
    "جوشکاری مطابق استاندارد ASME B31.3 انجام شود.",
    "قبل از اجرا، ابعاد در محل کنترل گردد.",
    "این نقشه بدون مهر تأیید فاقد اعتبار اجرایی است.",
]


def ocr_elements(identity: SheetIdentity) -> List[Dict[str, Any]]:
    """A plausible title-block reading for a Persian/Latin engineering drawing."""
    rev_rows = "".join(
        f"<tr><td>{code}</td><td>140{_number(identity.seed, 'y' + code, 0, 3)}/"
        f"{_number(identity.seed, 'm' + code, 1, 12):02d}/"
        f"{_number(identity.seed, 'd' + code, 1, 28):02d}</td>"
        f"<td>{text}</td><td>{initials}</td></tr>"
        for code, text, initials in _revision_history(identity)
    )
    return [
        {"bbox": [16, 10, 520, 54], "category": "Title",
         "text": "شرکت فولاد مبارکه اصفهان — MOBARAKEH STEEL COMPANY"},
        {"bbox": [16, 60, 520, 98], "category": "Text",
         "text": f"DWG. NO. / شماره نقشه: {identity.full_number}"},
        {"bbox": [16, 104, 520, 140], "category": "Text",
         "text": f"REV / بازنگری: {identity.revision}    "
                 f"SIZE / اندازه: {identity.size}    "
                 f"SCALE / مقیاس: {identity.scale}"},
        {"bbox": [16, 146, 520, 202], "category": "Text",
         "text": f"TITLE / عنوان: {identity.fa_title} — {identity.en_title}"},
        {"bbox": [16, 208, 520, 244], "category": "Text",
         "text": f"CONTRACTOR / پیمانکار: {identity.contractor}"},
        {"bbox": [16, 250, 520, 286], "category": "Text",
         "text": "ITEM NO / شماره آیتم: " + ", ".join(identity.item_numbers)},
        {"bbox": [16, 292, 520, 400], "category": "Table",
         "text": "<table><tr><th>REV</th><th>DATE</th><th>DESCRIPTION</th>"
                 f"<th>BY</th></tr>{rev_rows}</table>"},
        {"bbox": [16, 406, 520, 512], "category": "Table",
         "text": "<table><tr><th>REF. DWG. NO.</th><th>DESCRIPTION</th></tr>"
                 + "".join(
                     f"<tr><td>{number}</td><td>{text}</td></tr>"
                     for number, text in _reference_rows(identity))
                 + "</table>"},
        {"bbox": [16, 518, 520, 596], "category": "Text",
         "text": "NOTES / یادداشت‌ها:\n\n"
                 + "\n".join(f"{i + 1}. {note}" for i, note in
                             enumerate(_notes(identity)))},
        {"bbox": [16, 602, 520, 638], "category": "Page-footer",
         "text": f"DRAWN: {_pick(identity.seed, 'drawn', _INITIALS)}   "
                 f"CHECKED: {_pick(identity.seed, 'checked', _INITIALS)}   "
                 f"APPROVED: {_pick(identity.seed, 'approved', _INITIALS)}"},
    ]


_INITIALS = ["M.R.", "S.K.", "A.H.", "H.N.", "F.Z.", "R.T.", "B.M."]
_REV_DESCRIPTIONS = [
    "ISSUED FOR CONSTRUCTION — صدور جهت اجرا",
    "ISSUED FOR APPROVAL — صدور جهت تأیید",
    "LINE ROUTING REVISED — اصلاح مسیر خط",
    "AS BUILT — مطابق ساخت",
    "GENERAL NOTES UPDATED — به‌روزرسانی یادداشت‌ها",
]


def _revision_history(identity: SheetIdentity) -> List[Tuple[str, str, str]]:
    """The revision table, ending at the sheet's own current revision."""
    ladder = _REVISIONS[:_REVISIONS.index(identity.revision) + 1]
    ladder = ladder[-3:]  # tables on a real sheet show only the last few rows
    return [
        (code,
         _pick(identity.seed, "revtext" + code, _REV_DESCRIPTIONS),
         _pick(identity.seed, "revby" + code, _INITIALS))
        for code in ladder
    ]


def _reference_rows(identity: SheetIdentity) -> List[Tuple[str, str]]:
    rows = [(identity.sibling(1), identity.en_title + " — SHEET 2")]
    # Written the way real reference tables are: the shared prefix appears once
    # and later rows ditto it away. `expand_reference_rows()` exists to rebuild
    # them, and it is never exercised if the mock spells every row out in full.
    rows.append(("-------------" + identity.sibling(2).split("-")[-1],
                 identity.en_title + " — SHEET 3"))
    return rows


def _notes(identity: SheetIdentity) -> List[str]:
    count = 2 + _index(identity.seed, "note_count", 3)
    start = _index(identity.seed, "note_start", len(_PERSIAN_NOTES))
    return [_PERSIAN_NOTES[(start + i) % len(_PERSIAN_NOTES)] for i in range(count)]


# ═════════════════════════════════════════════════════════════════════════════
#                       Canned structuring (the vLLM role)
# ═════════════════════════════════════════════════════════════════════════════
_MATERIALS = ["ASTM A106 Gr.B", "ASTM A234 WPB", "ST-37", "AISI 316L",
              "ASTM A105", "GGG-40"]
_BOM_ITEMS = [
    'PIPE, SEAMLESS, 8" SCH40', 'ELBOW 90 DEG, 8"', 'GATE VALVE, 6", 150#',
    'FLANGE, WN, 8", 150#', "GASKET, SPIRAL WOUND", "STUD BOLT WITH 2 NUTS",
    "SUPPORT, TYPE S-3", "REDUCER, CONC., 8x6",
]


def title_block_payload(identity: SheetIdentity) -> Dict[str, Any]:
    """Exactly the ten keys TITLE_BLOCK_SYSTEM_PROMPT specifies.

    `drawing_number` carries the 12-character core ONLY — the prompt is explicit
    that the sheet number has its own field, and `validate_title_block()`
    reports a contradiction between the two as a validation problem that costs
    a retry.
    """
    payload = {
        "illegible_fields": [],
        "unreadable_reason": "",
        "drawing_number": identity.core,
        "sheet_number": identity.sheet_number,
        "revision": identity.revision,
        "size": identity.size,
        "scale": identity.scale,
        "description": identity.en_title,
        "item_number": list(identity.item_numbers),
        "contractor": identity.contractor,
    }
    problem = _problem(identity.seed, "title")
    if problem == "unreadable_key":
        # A key field printed but unreadable: the sheet is set aside.
        payload.update(revision="", illegible_fields=["revision"],
                       unreadable_reason="the revision cell is smudged")
    elif problem == "no_drawing_number":
        payload["drawing_number"] = ""
    elif problem == "off_standard":
        # Not the standard's twelve characters: filed by its own groups.
        payload["drawing_number"] = f"MSC-{identity.progressive}-X{identity.unit}"
    elif problem == "illegible_secondary":
        payload.update(scale="", illegible_fields=["scale"],
                       unreadable_reason="the scale is cut off at the edge of the scan")
    elif problem == "off_format_item":
        # An equipment tag, not an item number: nothing can repair it into the
        # archive's format, so it is kept as read and flagged.
        payload["item_number"] = [*payload["item_number"], "P-101A"]
    return payload


def text_structure_payload(identity: SheetIdentity) -> Dict[str, Any]:
    """The four keys TEXT_STRUCTURE_SYSTEM_PROMPT specifies.

    BOM column names are copied from the "source table" rather than forced into
    a fixed schema, because that is what the prompt demands and what
    `TextStructured.bill_of_material: list[dict[str, Any]]` is free-form for.
    """
    bom_rows = 2 + _index(identity.seed, "bom_count", 5)
    payload = {
        "bill_of_material": [
            {
                "ITEM": str(i + 1),
                "DESCRIPTION": _pick(identity.seed, f"bom{i}", _BOM_ITEMS),
                "QTY": str(_number(identity.seed, f"qty{i}", 1, 48)),
                "MATERIAL": _pick(identity.seed, f"mat{i}", _MATERIALS),
                "REMARKS": "" if _index(identity.seed, f"rem{i}", 2) else "BW",
            }
            for i in range(bom_rows)
        ],
        "revision_list": [
            {"revision": code,
             "date": f"140{_number(identity.seed, 'y' + code, 0, 3)}/"
                     f"{_number(identity.seed, 'm' + code, 1, 12):02d}/"
                     f"{_number(identity.seed, 'd' + code, 1, 28):02d}",
             "description": text,
             "by": initials}
            for code, text, initials in _revision_history(identity)
        ],
        "reference_dwg": [
            # `drawing_number` is the reconstruction, `drawing_number_raw` the
            # verbatim cell — the pair the prompt asks for and the pair
            # `expand_reference_rows()` reconciles.
            {"drawing_number": identity.sibling(1),
             "drawing_number_raw": identity.sibling(1),
             "description": identity.en_title + " — SHEET 2"},
            {"drawing_number": identity.sibling(2),
             "drawing_number_raw": "-------------" + identity.sibling(2).split("-")[-1],
             "description": identity.en_title + " — SHEET 3"},
        ],
        "other_texts": ["NOTES / یادداشت‌ها:"] + [
            f"{i + 1}. {note}" for i, note in enumerate(_notes(identity))
        ],
        # The fifth key the prompt asks for: item numbers seen outside the
        # title block, handed on to it as candidates.
        "item_number": [],
    }
    if _problem(identity.seed, "text") == "invalid_reference":
        payload["reference_dwg"].append(
            {"drawing_number": "SEE-NOTE-7", "drawing_number_raw": "SEE-NOTE-7",
             "description": "REFERENCE WITHOUT A DRAWING NUMBER"})
    return payload


def refine_payload(messages: Any) -> Dict[str, Any]:
    """The final correction pass, answered as a careful reviewer would answer a
    clean extraction: every section returned as it came in, nothing corrected.

    It used to get the text-structure payload - seeded from a different text,
    so a different sheet - and every mock run reported the "corrections" of
    references to drawings the sheet never named.
    """
    given: Dict[str, Any] = {}
    for message in messages or []:
        if isinstance(message, dict) and message.get("role") == "user"                 and isinstance(message.get("content"), str):
            try:
                given = json.loads(message["content"])
            except ValueError:
                given = {}
    items = list(given.get("item_number") or [])
    if _problem(_seed("refine", _message_text(messages)), "refine") == "items_added":
        items.append("08.M.08")
    return {
        "reference_dwg": given.get("reference_dwg") or [],
        "item_number": items,
        "bill_of_material": given.get("bill_of_material") or [],
        "bill_of_material_columns": given.get("bill_of_material_columns") or [],
        "revision_list": given.get("revision_list") or [],
        "other_texts_corrections": [],
        "notes": [],
    }


def title_recovery_payload(identity: SheetIdentity) -> Dict[str, Any]:
    """The title printed large on a cover sheet's body."""
    return {"title": identity.en_title}


# ═════════════════════════════════════════════════════════════════════════════
#                          Reading the incoming request
# ═════════════════════════════════════════════════════════════════════════════
# Both model roles receive OpenAI chat messages whose `content` is either a
# string or a list of {type: text|image_url} parts. Only two things are pulled
# out of them: the text (to decide what kind of answer to give) and the first
# image (to seed the answer).
def _message_text(messages: Any) -> str:
    chunks: List[str] = []
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if isinstance(content, str):
            chunks.append(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    chunks.append(part["text"])
    return "\n".join(chunks)


def _first_image(messages: Any) -> Optional[str]:
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if isinstance(part, dict) and part.get("type") == "image_url":
                url = (part.get("image_url") or {}).get("url")
                if isinstance(url, str):
                    return url
    return None


def _request_seed(messages: Any) -> bytes:
    """Seed the answer from the sheet image when there is one, from the prompt
    text otherwise.

    Seeding on the image and not on the whole request is what makes a re-prompt
    stable: `structure_title_block()` retries by APPENDING the rejected answer
    and a correction to the conversation, so a whole-request seed would invent a
    different drawing on every attempt. A real model at temperature 0 looking at
    the same crop would not.
    """
    image = _first_image(messages)
    if image:
        return _seed("image", image)
    return _seed("text", _message_text(messages))


# Markers taken from the prompts themselves (app/pipeline/core.py). Matching on
# prompt content rather than on the model name is what lets one instance serve
# both roles AND still answer the VLM-fallback call — which reaches the STRUCT
# model carrying the OCR prompt — with OCR-shaped layout.
_OCR_PROMPT_MARKER = "output the layout information"
_TITLE_PROMPT_MARKER = "specialized in reading title blocks"
_TEXT_PROMPT_MARKER = "json extraction engine for engineering"
_REFINE_PROMPT_MARKER = "correcting the structured data already extracted"
_RECOVERY_PROMPT_MARKER = "the title block's own title cell was blank"


def _answer_kind(messages: Any, model: str) -> str:
    """One of: "ocr", "title_block", "text_structure", "refine", "title_recovery"."""
    text = _message_text(messages).lower()
    if _OCR_PROMPT_MARKER in text:
        return "ocr"
    if _TITLE_PROMPT_MARKER in text:
        return "title_block"
    if _REFINE_PROMPT_MARKER in text:
        return "refine"
    if _RECOVERY_PROMPT_MARKER in text:
        return "title_recovery"
    if _TEXT_PROMPT_MARKER in text:
        return "text_structure"
    # Unrecognised prompt: fall back to the configured role, then to the model
    # name. Answering *something* well-formed beats a 400 — a caller probing the
    # endpoint by hand should still get a valid completion.
    if ROLE == "ocr" or model == OCR_MODEL_NAME:
        return "ocr"
    return "text_structure"


def _flatten_embedding_input(item: Any) -> str:
    """Collapse one embedding input — plain text or an interleaved multimodal
    block list — into the string the vector is derived from.

    Images are folded in as a hash of their base64 rather than the base64
    itself: the vector must change when the sheet changes, but a 7 MB data URI
    does not need to be re-hashed byte by byte at every layer.
    """
    if isinstance(item, str):
        return item
    if isinstance(item, list):
        parts: List[str] = []
        for block in item:
            if not isinstance(block, dict):
                parts.append(str(block))
                continue
            kind = block.get("type", "text")
            value = (block.get("value") or block.get("text")
                     or block.get("base64") or block.get("path") or "")
            if kind == "text":
                parts.append(f"text:{value}")
            else:
                digest = hashlib.blake2b(str(value).encode("utf-8"),
                                         digest_size=16).hexdigest()
                parts.append(f"{kind}:{digest}")
        return "\n".join(parts)
    return json.dumps(item, ensure_ascii=False, sort_keys=True)


# ═════════════════════════════════════════════════════════════════════════════
#                              Failure injection
# ═════════════════════════════════════════════════════════════════════════════
def _degenerate() -> str:
    """Output that trips `check_ocr_output()`'s repetition detector.

    A looping model is a real dots.mocr failure mode and the reason
    OCR_REPETITION_THRESHOLD exists; the shingle ratio of this string is far
    below 0.25.
    """
    return "SEE DETAIL A " * 400


async def _apply_chat_failure(mode: str, model: str) -> Optional[Any]:
    """Return a response that fails in `mode`, or None to answer normally."""
    if mode == "none":
        return None
    if mode == "timeout":
        # Never returns before the client's own timeout fires. The pipeline
        # classifies APITimeoutError as infrastructure and requeues the sheet
        # instead of condemning it — the branch this mode exists to reach.
        await asyncio.sleep(FAIL_TIMEOUT_SECONDS)
        return _completion("", model, finish_reason="stop")
    if mode == "http500":
        return JSONResponse(
            status_code=500,
            content={"error": {"message": f"{MOCK_BANNER} injected http500",
                               "type": "mock_failure"}})
    if mode == "malformed":
        # Valid HTTP, valid completion envelope, unparseable CONTENT: this is
        # what a real model does when it truncates mid-object, and it is the
        # only way to reach `_call_struct`'s json.JSONDecodeError path.
        return _completion('{"bill_of_material": [{"ITEM": "1",',
                           model, finish_reason="stop")
    if mode == "empty":
        return _completion("", model, finish_reason="stop")
    if mode == "truncated":
        return _completion('{"bill_of_material": []', model,
                           finish_reason="length")
    if mode == "repetition":
        return _completion(_degenerate(), model, finish_reason="stop")
    return None


# ═════════════════════════════════════════════════════════════════════════════
#                              Response envelopes
# ═════════════════════════════════════════════════════════════════════════════
def _completion(content: str, model: str, finish_reason: str = "stop",
                prompt_tokens: int = 0) -> Dict[str, Any]:
    """The OpenAI chat-completion shape the `openai` client parses.

    `system_fingerprint` is a real field of that schema and is used here to say
    what produced the answer, so a captured response is identifiable as a mock
    long after the fact.
    """
    return {
        "id": "chatcmpl-mock-" + hashlib.blake2b(
            content.encode("utf-8"), digest_size=8).hexdigest(),
        "object": "chat.completion",
        # Fixed, not time.time(): a timestamp is the one field that would make
        # two otherwise identical requests return different bytes, and "same
        # request, same response" is the whole contract of this server.
        "created": _CREATED,
        "model": model,
        "system_fingerprint": "mock-model-server",
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": content},
            "logprobs": None,
            "finish_reason": finish_reason,
        }],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": max(1, len(content) // 4),
            "total_tokens": prompt_tokens + max(1, len(content) // 4),
        },
    }


def _role_refusal(route: str) -> JSONResponse:
    return JSONResponse(
        status_code=503,
        content={"error": {
            "message": f"{MOCK_BANNER} This instance runs with MOCK_ROLE="
                       f"{ROLE!r} and does not serve {route}.",
            "type": "mock_role_mismatch"}})


def _serves_chat() -> bool:
    return ROLE in ("auto", "ocr", "struct")


def _serves_embeddings() -> bool:
    return ROLE in ("auto", "embedding")


def _serves_detection() -> bool:
    return ROLE in ("auto", "detector")


# ═════════════════════════════════════════════════════════════════════════════
#                                   The app
# ═════════════════════════════════════════════════════════════════════════════
app = FastAPI(
    title="MOCK model server (OCR / structuring / embedding)",
    description=MOCK_BANNER,
    version="1.0.0",
)


class EmbeddingRequest(BaseModel):
    """Mirrors `services/embedding/server.py` exactly, including the flexible
    input union — the mock is useless if it accepts a narrower shape than the
    real service."""

    input: Union[str, List[str], List[Dict[str, Any]], List[List[Dict[str, Any]]]]
    model: str = Field(default=EMBEDDING_MODEL_NAME)
    task: Optional[str] = Field(default="retrieval")
    prompt_name: Optional[str] = Field(default="query")


@app.post("/v1/chat/completions")
async def chat_completions(request: Request,
                           x_mock_fail: Optional[str] = Header(default=None)):
    if not _serves_chat():
        return _role_refusal("/v1/chat/completions")

    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={
            "error": {"message": f"{MOCK_BANNER} request body is not JSON",
                      "type": "invalid_request_error"}})

    STATE.calls += 1
    model = str(body.get("model") or OCR_MODEL_NAME)
    messages = body.get("messages") or []

    failure = await _apply_chat_failure(
        STATE.next_failure(x_mock_fail), model)
    if failure is not None:
        return failure if isinstance(failure, JSONResponse) else JSONResponse(
            content=failure)

    identity = SheetIdentity(_request_seed(messages))
    kind = _answer_kind(messages, model)
    if kind == "ocr":
        content = json.dumps(ocr_elements(identity), ensure_ascii=False)
    elif kind == "title_block":
        content = json.dumps(title_block_payload(identity), ensure_ascii=False)
    elif kind == "refine":
        content = json.dumps(refine_payload(messages), ensure_ascii=False)
    elif kind == "title_recovery":
        content = json.dumps(title_recovery_payload(identity), ensure_ascii=False)
    else:
        content = json.dumps(text_structure_payload(identity), ensure_ascii=False)

    return JSONResponse(content=_completion(
        content, model, prompt_tokens=max(1, len(_message_text(messages)) // 4)))


@app.post("/v1/embeddings")
async def embeddings(request: EmbeddingRequest,
                     x_mock_fail: Optional[str] = Header(default=None)):
    if not _serves_embeddings():
        return _role_refusal("/v1/embeddings")

    STATE.calls += 1
    mode = STATE.next_failure(x_mock_fail)
    if mode == "timeout":
        await asyncio.sleep(FAIL_TIMEOUT_SECONDS)
    elif mode == "http500":
        return JSONResponse(status_code=500, content={
            "detail": f"{MOCK_BANNER} injected http500"})
    elif mode == "malformed":
        # A truncated body: the client calls `.json()` on it and blows up, which
        # is how a half-written response from a dying container behaves.
        return PlainTextResponse('{"object": "list", "data": [',
                                 media_type="application/json")

    # Normalised exactly as the real service does, so batch/single/multimodal
    # inputs all map to the same number of vectors it would return.
    raw = request.input
    if isinstance(raw, str):
        items: List[Any] = [raw]
    elif isinstance(raw, list):
        if not raw:
            items = []
        elif isinstance(raw[0], dict):
            items = [raw]          # one interleaved multimodal document
        else:
            items = list(raw)
    else:
        items = [raw]

    if mode == "empty":
        # `_embed()` raises EmbeddingError on a vector-count mismatch; this is
        # the cheapest way to reach it.
        items = []

    data = []
    total_tokens = 0
    for index, item in enumerate(items):
        flat = _flatten_embedding_input(item)
        # `prompt_name` is part of the seed because the real model is
        # asymmetric: it embeds the same string differently as a query and as a
        # document, and code that mixes the two up should not pass its tests.
        vector = unit_vector(_seed(request.prompt_name or "", flat), EMBEDDING_DIM)
        total_tokens += max(1, len(flat) // 4)
        data.append({"object": "embedding", "embedding": vector, "index": index})

    return JSONResponse(content={
        "object": "list",
        "data": data,
        "model": request.model,
        "usage": {"prompt_tokens": total_tokens, "total_tokens": total_tokens},
    })


class DetectRequest(BaseModel):
    """Mirrors `services/detector/server.py`.

    `width`/`height` are the reason this role can exist at all: the real service
    reads the sheet's size off the decoded pixels, and this one has no image
    library to decode them with. The client sends both, the real service uses
    them to reject a truncated upload, and the mock uses them to place its
    canned boxes.
    """

    image: str
    width: int
    height: int
    conf: Optional[float] = Field(default=None)


@app.post("/v1/detect")
async def detect(request: DetectRequest,
                 x_mock_fail: Optional[str] = Header(default=None)):
    if not _serves_detection():
        return _role_refusal("/v1/detect")

    STATE.calls += 1
    mode = STATE.next_failure(x_mock_fail)
    if mode == "timeout":
        await asyncio.sleep(FAIL_TIMEOUT_SECONDS)
    elif mode == "http500":
        return JSONResponse(status_code=500, content={
            "detail": f"{MOCK_BANNER} injected http500"})
    elif mode == "malformed":
        return PlainTextResponse('{"detections": [',
                                 media_type="application/json")

    boxes = DETECTOR_BOXES
    problem = _problem(_seed("detect", request.image), "detector")
    if problem == "detector_unavailable":
        # A sheet picked, by its own image, to hit an "unreachable model server".
        # Deterministic, so every pipeline retry sees the same 500 and the sheet
        # is finally set aside as `model_server_unavailable` — the خطا در پردازش
        # card. This is a per-sheet companion to the global MOCK_FAIL_MODE=http500.
        return JSONResponse(status_code=500, content={
            "detail": f"{MOCK_BANNER} detector_unavailable scenario for this sheet"})
    if problem == "no_title_block":
        boxes = [b for b in boxes if b["label"] != "title_block"]
    elif problem == "conflicting_title_blocks":
        # A second block that does not overlap the first (bottom-left, smaller),
        # so the largest is read and a person is told the other was seen.
        boxes = [*boxes, {"label": "title_block", "conf": 0.90,
                          "box": [0.050, 0.780, 0.300, 0.970]}]
    if mode == "empty":
        # No boxes at all — which is what a sheet scanned upside down or with
        # the title block cropped off looks like, and drives the pipeline's
        # `no_title_block` dirty verdict. `truncated` and `repetition` are
        # properties of generated text and have no meaning here, so they fall
        # through as a normal answer.
        boxes = []

    w, h = max(1, request.width), max(1, request.height)
    detections = [{
        "label": b["label"],
        "box": [b["box"][0] * w, b["box"][1] * h, b["box"][2] * w, b["box"][3] * h],
        "conf": b["conf"],
    } for b in boxes]

    return JSONResponse(content={
        "detections": detections,
        "model": DETECTOR_MODEL_NAME,
        "names": {str(k): v for k, v in DETECTOR_CLASS_NAMES.items()},
        "mock": True,
    })


@app.get("/v1/models")
async def list_models():
    """Advertise the ids this instance answers to — and that it is a mock.

    Every entry carries `dimension`, not only the embedding one:
    `app/services/embeddings.py:probe_dimension()` reads `data[0]["dimension"]`
    without filtering by id, so the vector width must not depend on the order
    this list happens to be in.
    """
    entries = []
    if _serves_detection():
        entries.append(DETECTOR_MODEL_NAME)
    if _serves_embeddings():
        entries.append(EMBEDDING_MODEL_NAME)
    if _serves_chat():
        if ROLE in ("auto", "ocr"):
            entries.append(OCR_MODEL_NAME)
        if ROLE in ("auto", "struct"):
            entries.append(STRUCT_MODEL_NAME)
    return {
        "object": "list",
        "mock": True,
        "warning": MOCK_BANNER,
        "data": [{
            "id": model_id,
            "object": "model",
            "created": 0,
            "owned_by": "mock-model-server",
            "mock": True,
            "dimension": EMBEDDING_DIM,
        } for model_id in entries],
    }


@app.get("/health")
async def health():
    """Compose gates the worker on this endpoint, so it must stay cheap.

    It reports `mock: true` and the banner deliberately: an operator who curls a
    model container in a deployed environment has to be able to tell within one
    line that they are looking at a stand-in.
    """
    return {
        "status": "ok",
        "mock": True,
        "warning": MOCK_BANNER,
        "service": "mock-model-server",
        "role": ROLE,
        "dimension": EMBEDDING_DIM if _serves_embeddings() else None,
        "models": {"ocr": OCR_MODEL_NAME, "struct": STRUCT_MODEL_NAME,
                   "embedding": EMBEDDING_MODEL_NAME,
                   "detector": DETECTOR_MODEL_NAME},
        "names": DETECTOR_CLASS_NAMES if _serves_detection() else None,
        "fail_mode": STATE.fail_mode,
        "problems": sorted(PROBLEMS),
        "problem_rate": PROBLEM_RATE,
        "calls": STATE.calls,
    }


# ─── Test-control surface ────────────────────────────────────────────────────
# Failure injection through env alone would mean restarting a container to test
# a retry, which in compose means restarting everything that depends on it.
@app.get("/__mock__/config")
async def get_config():
    return {"role": ROLE, "fail_mode": STATE.fail_mode,
            "fail_times": STATE.fail_times, "calls": STATE.calls,
            "failures": STATE.failures, "fail_modes": sorted(FAIL_MODES),
            "embedding_dim": EMBEDDING_DIM}


class ConfigUpdate(BaseModel):
    fail_mode: Optional[str] = None
    fail_times: Optional[int] = None


@app.post("/__mock__/config")
async def set_config(update: ConfigUpdate):
    if update.fail_mode is not None:
        mode = update.fail_mode.lower()
        if mode not in FAIL_MODES:
            return JSONResponse(status_code=400, content={
                "detail": f"unknown fail_mode {mode!r}; "
                          f"expected one of {sorted(FAIL_MODES)}"})
        STATE.fail_mode = mode
        # A new mode starts a new budget, otherwise a previous run's failure
        # count would silently consume it.
        STATE.failures = 0
    if update.fail_times is not None:
        STATE.fail_times = max(0, int(update.fail_times))
        STATE.failures = 0
    return await get_config()


@app.post("/__mock__/reset")
async def reset():
    STATE.fail_mode = "none"
    STATE.fail_times = 0
    STATE.calls = 0
    STATE.failures = 0
    return await get_config()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="0.0.0.0", port=int(_env("MOCK_PORT", "8000")))

