"""Document processing pipeline — pipeline_v3 notebook, ported verbatim.

Everything below the "NOTEBOOK CODE" banner is the notebook's own code, copied
without modification. Only this header differs, and only in four ways, all of
them mechanical:

  1. The notebook's module-level constants are read from `app.core.config`
     instead of being literals. The defaults in `Settings` ARE the notebook's
     literals, so behaviour is identical out of the box.
  2. `_log` writes to the Celery/std logger instead of `print`, so the whole
     run — including every graph decision — shows up in the worker log.
  3. `ocr_client` and `struct_client` are lazy proxies. The notebook builds them
     at import time; doing that here would build them in the API process too,
     which never runs inference. The proxy builds the real object on first use,
     so the notebook code that references these names is untouched.
  4. The notebook calls an in-process ultralytics model. Here the detector is a
     separate container like the OCR and structuring servers, so `run_yolo`
     posts the sheet to it over HTTP and gets boxes back. The function keeps its
     name, its signature and its return shape — including the `crop` field,
     which is still built locally — so every caller below is unchanged. What it
     gains is a failure mode: a detector that is down raises
     `ModelServerUnavailable` and the sheet is requeued, exactly as for OCR.

One signature was widened: `process_image()` accepts an already-loaded PIL image
(the worker pulls bytes from MinIO and never has a local path). Passing only a
path behaves exactly as in the notebook.

And one container changed type: `process_image()` keeps its `stages` in a
`_TimedStages`, a dict that tells a listener when each stage's entry is first
written. Nothing in the notebook code reads the difference - it is a dict in
every respect - and without a listener it does nothing at all. The worker's
run recorder (`app/services/runs.py`) listens, which is how the monitoring
pages know what each stage of a run cost.
"""
from __future__ import annotations

import re
import json
import math
import contextvars
import base64
import logging
import unicodedata
from collections import Counter
from difflib import SequenceMatcher
from io import BytesIO
from functools import lru_cache
from pathlib import Path
from typing import Callable, Optional, Tuple, List, Dict, Any

from PIL import Image
from openai import OpenAI

from app.core.config import get_settings
from app.services.detection import DetectionError
from app.services.detection import detect as detect_regions
from app.pipeline.warnings import WarningCode, make_warning, undo_set

# Large-format A0 sheets at 300 dpi exceed Pillow's decompression-bomb guard.
# These are trusted internal scans, so the guard is disabled rather than tuned.
Image.MAX_IMAGE_PIXELS = None

_settings = get_settings()
logger = logging.getLogger("pipeline")

# ---- YOLO ----
# The weights path is not here any more: it belongs to the detector service,
# which is the only process that loads them. The confidence floor stays, because
# it is an application policy — it is sent with every request.
YOLO_CONF = _settings.yolo_conf

# The detector has exactly two classes; everything that is not the title block
# is a text region.
TITLE_BLOCK_LABEL = _settings.title_block_label

# ---- OCR: dots.mocr on llama.cpp (OpenAI-compatible) ----
OCR_BASE_URL = _settings.ocr_base_url
OCR_API_KEY = _settings.ocr_api_key
OCR_MODEL_NAME = _settings.ocr_model_name

# ---- Structuring LLM: Qwen3.6-35B-A3B on vLLM (OpenAI-compatible) ----
STRUCT_BASE_URL = _settings.struct_base_url
STRUCT_API_KEY = _settings.struct_api_key
STRUCT_MODEL_NAME = _settings.struct_model_name

DISABLE_THINKING = _settings.disable_thinking

# ---- OCR input budget ----
# dots.mocr: patch_size=14, merge_size=2  =>  1 image token = 28x28 = 784 px
OCR_PIXELS_PER_TOKEN = 28 * 28                              # 784
OCR_CTX_TOKENS = _settings.ocr_ctx_tokens                   # OCR model context limit
OCR_RESERVED_OUTPUT_TOKENS = _settings.ocr_reserved_output_tokens
OCR_RESERVED_PROMPT_TOKENS = _settings.ocr_reserved_prompt_tokens
MAX_IMAGE_TOKENS = OCR_CTX_TOKENS - OCR_RESERVED_OUTPUT_TOKENS - OCR_RESERVED_PROMPT_TOKENS
MAX_TILE_PIXELS = MAX_IMAGE_TOKENS * OCR_PIXELS_PER_TOKEN   # ~5.96 MP

# Below this downscale factor the text is likely unreadable => tiling required
MIN_SAFE_SCALE = _settings.min_safe_scale

# ---- Orientation ----
STRIP_WIDTH_RATIO = _settings.strip_width_ratio
ORIENT_MARGIN = _settings.orient_margin

# ---- How the title block is read: "image_only" (default) or "ocr_text" ----
TITLE_BLOCK_MODE = _settings.title_block_mode
CONTRACTOR_LOGO_DIR = _settings.contractor_logo_dir
TITLE_BLOCK_IMAGE_PAD_RATIO = _settings.title_block_image_pad_ratio

# ---- Title block padding ----
TITLE_BLOCK_PAD_RATIO = _settings.title_block_pad_ratio
TITLE_BLOCK_PAD_SHEET_RATIO = _settings.title_block_pad_sheet_ratio
TITLE_BLOCK_PAD_INWARD = _settings.title_block_pad_inward
TITLE_BLOCK_PAD_MAX_SHEET = _settings.title_block_pad_max_sheet

# ---- Title block neighbour bands ----
NEIGHBOR_BAND_DEPTH_RATIO = _settings.neighbor_band_depth_ratio
NEIGHBOR_BAND_MIN_RATIO = _settings.neighbor_band_min_ratio
NEIGHBOR_BAND_OVERLAP = _settings.neighbor_band_overlap
SEND_NEIGHBOR_IMAGES = _settings.send_neighbor_images

# ---- Text printed sideways ----
SIDE_STRIP_ROTATIONS = _settings.side_strip_rotation_list
SIDE_STRIP_BANDS = _settings.side_strip_band_list
ROTATED_TEXT_ASPECT = _settings.rotated_text_aspect

# ---- Detection sanity / "dirty sheet" rules ----
# ---- Reference refinement ----
EXTRACTION_REFINE_ENABLED = _settings.extraction_refine_enabled

DIRTY_ON_UNREADABLE_TITLE_BLOCK = _settings.dirty_on_unreadable_title_block
TITLE_BLOCK_OVERLAP_MIN = _settings.title_block_overlap_min

# ---- Error handling / timeouts ----
OCR_TIMEOUT_SECONDS = _settings.ocr_timeout_seconds
STRUCT_TIMEOUT_SECONDS = _settings.struct_timeout_seconds
OCR_TEMPERATURE_SCHEDULE = _settings.ocr_temperatures
STRUCT_TEMPERATURE_SCHEDULE = _settings.struct_temperatures
# One timeout per attempt, lengthening. See `struct_timeouts` in config.
STRUCT_TIMEOUT_SCHEDULE = _settings.struct_timeouts
OCR_REPETITION_THRESHOLD = _settings.ocr_repetition_threshold

# ---- Answer-length caps and streaming (guide §2.3) ----
STRUCT_MAX_OUTPUT_TOKENS = _settings.struct_max_output_tokens
OCR_STREAM_ENABLED = _settings.ocr_stream_enabled
OCR_STREAM_CHECK_EVERY_CHARS = _settings.ocr_stream_check_every_chars
OCR_STREAM_MIN_CHARS = _settings.ocr_stream_min_chars

# ---- Per-sheet parallelism (guide §4.1 / §4.2) ----
PIPELINE_PARALLEL_OCR = _settings.pipeline_parallel_ocr
OCR_PARALLEL = max(1, _settings.ocr_parallel)
PIPELINE_OVERLAP_LLM = _settings.pipeline_overlap_llm

# ---- Pre-flight model health (guide §2.5) ----
MODEL_HEALTH_TIMEOUT = _settings.model_health_timeout_seconds

# ---- VLM fallback when OCR gives up ----
OCR_VLM_FALLBACK_ENABLED = _settings.ocr_vlm_fallback_enabled
OCR_VLM_FALLBACK_TIMEOUT = _settings.ocr_vlm_fallback_timeout_seconds
OCR_VLM_FALLBACK_TEMPERATURE = _settings.ocr_vlm_fallback_temperature

# ---- Per-stage output ----
VERBOSE = _settings.pipeline_verbose
SAVE_DEBUG = _settings.pipeline_save_debug
DEBUG_DIR = Path(_settings.pipeline_debug_dir)


def _log(msg: str):
    if VERBOSE:
        logger.info(msg)


def _save_debug(img: "Image.Image", name: str, run_dir: Path):
    if not SAVE_DEBUG:
        return None
    run_dir.mkdir(parents=True, exist_ok=True)
    path = run_dir / name
    img.save(path)
    return str(path)


# Told the key of each stage as its entry in `stages` is first written - the
# moment that stage finished. Set by the worker's run recorder for the length
# of one run; unset everywhere else, which makes `_TimedStages` a plain dict.
_stage_listener: "contextvars.ContextVar[Optional[Callable[[str], None]]]" = (
    contextvars.ContextVar("pipeline_stage_listener", default=None))


class _TimedStages(dict):
    """`process_image`'s stage trace. A dict; see the header for why it is this one."""

    def __setitem__(self, key, value):
        listener = _stage_listener.get()
        if listener is not None and key not in self:
            try:
                listener(key)
            except Exception:  # noqa: BLE001 - timing must never break a run
                pass
        super().__setitem__(key, value)


class _Lazy:
    """Builds the wrapped object on first use, then behaves exactly like it.

    Keeps the notebook's module-level `ocr_client` / `struct_client` names
    working without opening connections in the API process, which imports this
    module for its pure helpers and never runs inference.
    """

    __slots__ = ("_factory", "_obj")

    def __init__(self, factory):
        self._factory = factory
        self._obj = None

    def _resolve(self):
        if self._obj is None:
            self._obj = self._factory()
        return self._obj

    def __getattr__(self, item):
        return getattr(self._resolve(), item)

    def __call__(self, *args, **kwargs):
        return self._resolve()(*args, **kwargs)


# max_retries=0: retry logic is handled explicitly below so that the temperature
# can be raised between attempts.
ocr_client = _Lazy(lambda: OpenAI(base_url=OCR_BASE_URL, api_key=OCR_API_KEY,
                                  timeout=OCR_TIMEOUT_SECONDS, max_retries=0))
struct_client = _Lazy(lambda: OpenAI(base_url=STRUCT_BASE_URL, api_key=STRUCT_API_KEY,
                                     timeout=STRUCT_TIMEOUT_SECONDS, max_retries=0))


# ═════════════════════════════════════════════════════════════════════════════
#                              NOTEBOOK CODE
# ═════════════════════════════════════════════════════════════════════════════

# ============================================================================
# MSC client drawing number:  NN-NN-NN-A-XX-NNN [-NNN]
# Source of truth: M.S.C. GENERAL SPECIFICATION GS-Y-00 Rev.E, para. 2.3.2 /
# 2.3.5 and ENCLOSURE 4.
#   NN  fixed code (34 = Engineering/Supply, 99 = Civil / Plant Units 17 & 21)
#   NN  plant unit number                              (numerical)
#   NN  section number                                 (numerical)
#   A   technologic (department) code                  (ALPHABETICAL, Table 1)
#   XX  sub-technologic (sub-department) code          (ALPHANUMERIC!)
#   NNN progressive number                             (numerical)
#   [-NNN] optional 3-digit sheet number, appended when present
# 12 alphanumeric characters (15 with the sheet number); dashes are separators
# and are not counted.
#
# IMPORTANT: GS-Y-00 2.3.5 defines XX as "two alphabetic AND/OR NUMERICAL
# letters". ENCLOSURE 2 lists real sub-department codes such as 10, 20, 54, 80,
# A9, 3C, 3H, BB, and the spec's own worked example is 34-13-02-U-91-001.
# So the two XX characters must NEVER be coerced to letters - doing so silently
# corrupts perfectly valid numbers. Only the single "A" position is guaranteed
# alphabetic.
# ============================================================================

# ("D", n) = n digits, ("A", n) = n letters, ("M", n) = n alphanumeric (as read)
DRAWING_NUMBER_SEGMENTS = [("D", 2), ("D", 2), ("D", 2), ("A", 1), ("M", 2), ("D", 3)]
# The sheet group as a REFERENCE cell carries it: three digits. Used only to
# align abbreviated reference rows; the sheet's own number is not held to it.
SHEET_SEGMENT = ("D", 3)

# The sheet number a title block prints is whatever the draughtsman wrote:
# "003", "3", "AC2", "C02". Letters and digits, kept exactly as read - never
# padded, never converted - up to the width of `documents.sheet_number`.
SHEET_NUMBER_MAX_LEN = 8
SHEET_NUMBER_RE = re.compile(rf"^[A-Z0-9]{{1,{SHEET_NUMBER_MAX_LEN}}}$")

# GS-Y-00 Table 1 - technologic (department) codes.
# The "A" position is ALWAYS one letter A-Z, but this archive contains documents
# that follow the SHAPE of the standard without using the standard's value lists,
# so an unlisted letter is perfectly normal. The list is therefore not used for
# validation at all by default; flip the flag on only if you want unlisted
# letters flagged for audit. It never rejects and never rewrites either way.
TECH_DEPT_CODES = set("ABCDEFIJKLMNOPRSTUVW")
NOTE_UNLISTED_DEPT_CODE = False

DRAWING_NUMBER_SEP = "-"
SHEET_NUMBER_SEP = "-"

DRAWING_NUMBER_CORE_LEN = sum(n for _, n in DRAWING_NUMBER_SEGMENTS)          # 12
DRAWING_NUMBER_FULL_LEN = DRAWING_NUMBER_CORE_LEN + SHEET_SEGMENT[1]         # 15

DRAWING_NUMBER_HUMAN_FORMAT = "NN-NN-NN-A-XX-NNN[-NNN]"

# OCR confusion tables, applied ONLY at positions whose type is already known -
# and only to ITEM numbers (`normalize_item_number`). A drawing number, the
# sheet's own or a reference, never has a character converted: see
# `normalize_drawing_number`.
_LETTER_TO_DIGIT = {"O": "0", "Q": "0", "D": "0", "I": "1", "L": "1",
                    "Z": "2", "E": "3", "A": "4", "S": "5", "G": "6",
                    "T": "7", "B": "8"}
_DIGIT_TO_LETTER = {"0": "O", "1": "I", "2": "Z", "3": "E", "4": "A",
                    "5": "S", "6": "G", "7": "T", "8": "B", "9": "G"}

_SEP_SPLIT_RE = re.compile(r"[\s\-\u2010-\u2015_/\\.,:;|]+")


def _coerce_segment(chunk: str, kind: str) -> Tuple[Optional[str], bool, List[str]]:
    """Force `chunk` to the character class `kind` using the OCR confusion tables.

    Returns (fixed_chunk | None, was_changed, notes).
    """
    out, changed, notes = [], False, []
    for ch in chunk:
        if kind == "M":
            # Alphanumeric by spec: whatever the OCR read stands, letter or digit.
            if ch.isalnum():
                out.append(ch)
                continue
            notes.append(f"{ch!r} is not alphanumeric")
            return None, changed, notes
        if kind == "D":
            if ch.isdigit():
                out.append(ch)
                continue
            rep = _LETTER_TO_DIGIT.get(ch)
        else:
            if ch.isalpha():
                out.append(ch)
                continue
            rep = _DIGIT_TO_LETTER.get(ch)
        if rep is None:
            notes.append(f"cannot coerce {ch!r} to type {kind}")
            return None, changed, notes
        notes.append(f"{ch}->{rep} ({kind})")
        out.append(rep)
        changed = True
    return "".join(out), changed, notes


def _fits_standard(parts: List[str]) -> bool:
    """Whether six groups are the standard's, character type and all.

    Nothing is converted: a letter where the standard wants a digit simply
    means the number does not follow the standard, and it is kept as printed.
    """
    if len(parts) != len(DRAWING_NUMBER_SEGMENTS):
        return False
    for part, (kind, n) in zip(parts, DRAWING_NUMBER_SEGMENTS):
        if len(part) != n or not part.isalnum():
            return False
        if kind == "D" and not part.isdigit():
            return False
        if kind == "A" and not part.isalpha():
            return False
    return True


_CORE_LENGTHS = [n for _, n in DRAWING_NUMBER_SEGMENTS]


def _has_standard_lengths(parts: List[str]) -> bool:
    return [len(p) for p in parts] == _CORE_LENGTHS


def _position_groups(groups: List[str]) -> List[str]:
    """Every number in the standard's groups, 2-2-2-1-2-3, whatever it holds.

    By the printed separators when they already cut those six groups - a
    seventh is the sheet, kept as printed ("...-501-AC2"). Otherwise by position
    over the run-together characters: the first two, the next two, ... and
    whatever is left after twelve as the seventh group. A short number simply
    has short or missing trailing groups ("ITP77B" is IT-P7-7B). No character is
    changed; the only thing decided is where the dashes go - so every number,
    standard or not, has a place in the tree at the same levels.
    """
    core = len(DRAWING_NUMBER_SEGMENTS)
    if len(groups) in (core, core + 1) and _has_standard_lengths(groups[:core]) \
            and (len(groups) == core or len(groups[core]) <= SHEET_NUMBER_MAX_LEN):
        return list(groups)

    flat = "".join(groups)
    parts, pos = [], 0
    for n in _CORE_LENGTHS:
        parts.append(flat[pos:pos + n])
        pos += n
    parts.append(flat[pos:])
    return [p for p in parts if p]


def _number_groups(raw: Any) -> List[str]:
    """The letter/digit runs of a number. Anything else between them is a
    separator - a character that is neither cannot be part of the number, and
    dropping it silently would join two groups into one."""
    text = unicodedata.normalize("NFKC", str(raw or "")).upper()
    return [g for g in re.split(r"[^A-Z0-9]+", text) if g]


def normalize_drawing_number(raw: Any) -> Tuple[str, str, List[str]]:
    """Put a drawing number's separators in place, and change nothing else.

    Every number is grouped by the standard's positions - see
    `_position_groups` - and returned as (normalized, status, notes):

      "ok"            the standard's six groups with the standard's kind of
                      character in each, NN-NN-NN-A-XX-NNN[-sheet]
      "off_standard"  grouped the same way, but not the standard's number: a
                      letter where a digit belongs, or not twelve characters
      "invalid"       no letter or digit at all - there is no number

    No character is ever turned into another - not a 4 into an A, not an O into
    a 0 - for the sheet's own number or for a reference. A misread character is
    the reading's to get right, and an operator's to correct; a repair that
    guesses rewrites numbers that were printed correctly.
    """
    groups = _number_groups(raw)
    if not groups:
        return "", "invalid", ["empty"]

    parts = _position_groups(groups)
    out = DRAWING_NUMBER_SEP.join(parts)
    core = parts[:len(DRAWING_NUMBER_SEGMENTS)]
    if _fits_standard(core):
        if NOTE_UNLISTED_DEPT_CODE and core[3] not in TECH_DEPT_CODES:
            return out, "ok", [f"department code {core[3]!r} is not in GS-Y-00 Table 1 "
                               f"(informational)"]
        return out, "ok", []
    why = ("a character is not of the kind the standard puts there"
           if _has_standard_lengths(core) else
           f"it is not {DRAWING_NUMBER_CORE_LEN} characters")
    return out, "off_standard", [
        f"does not follow {DRAWING_NUMBER_HUMAN_FORMAT} - {why}; grouped by its positions"]


def is_standard_number(value: Any) -> bool:
    return normalize_drawing_number(value)[1] == "ok"


def split_drawing_number(normalized: str, sheet: str = "") -> Tuple[str, str]:
    """Split a normalized number into (core, sheet). sheet is "" when absent.

    The seventh group is the sheet when the six before it are whole and it fits
    a sheet number; a longer one stays part of the core. A shorter number has
    no position that means "sheet" - unless it ends with the `sheet` it is
    known to carry, which is then taken off, so that joining the two again does
    not print the sheet twice.
    """
    if not normalized:
        return "", ""
    parts = normalized.split(DRAWING_NUMBER_SEP)
    core_len = len(DRAWING_NUMBER_SEGMENTS)
    if len(parts) == core_len + 1 and _has_standard_lengths(parts[:core_len]) \
            and len(parts[-1]) <= SHEET_NUMBER_MAX_LEN:
        return DRAWING_NUMBER_SEP.join(parts[:-1]), parts[-1]
    if sheet and len(parts) > 1 and parts[-1] == sheet:
        return DRAWING_NUMBER_SEP.join(parts[:-1]), sheet
    return normalized, ""


def join_drawing_number(core: str, sheet: str) -> str:
    """Rebuild the full number. An empty sheet number simply yields the core."""
    if not core:
        return ""
    return core + (SHEET_NUMBER_SEP + sheet if sheet else "")


def normalize_sheet_number(raw: Any) -> Tuple[str, str]:
    """Tidy a standalone sheet number WITHOUT changing what it says.

    THE SHEET NUMBER IS OPTIONAL: an empty/missing value is perfectly valid and
    returns ("", "ok") - it is never invented.

    It is also never corrected. Sheet numbers in this archive are not only
    digits - "AC2" and "C02" are real ones - and the old repair, which padded to
    three digits and read letters as the digits they resemble, turned both of
    those into "002" and filed two different sheets as one. Only case, spacing
    and separators around the value are tidied; every character is kept.

    What the model may wrap AROUND the value is removed, because it is not part
    of it: a leading "SHEET" / "SHT." / "SH." caption, and a trailing "OF 8" or
    "/8" total - "SHEET 3 OF 8" is sheet "3". A caption run into the value with
    no separator ("SH03") is left alone: there is no telling it from a sheet
    number that really begins with those letters.

    Returns (value, status) with status in {"ok", "invalid"}. An "invalid" value
    - punctuation inside it, or longer than SHEET_NUMBER_MAX_LEN - comes back as
    given, for the caller to report.
    """
    if raw is None:
        return "", "ok"
    s = unicodedata.normalize("NFKC", str(raw)).upper().strip()
    # A dash or a dot standing in an empty box is the same as nothing written.
    if not re.search(r"[A-Z0-9]", s):
        return "", "ok"
    s = _SHEET_CAPTION_RE.sub("", s)
    s = _SHEET_TOTAL_RE.sub("", s)
    s = re.sub(r"\s+", "", s).strip("-_./\\,:;|")
    if not s:
        return "", "ok"
    if SHEET_NUMBER_RE.match(s):
        return s, "ok"
    return s, "invalid"


# "SHEET 3", "SHT. 3", "SH-03", "SHEET NO. 3": a caption, then a separator.
_SHEET_CAPTION_RE = re.compile(r"^(?:SHEET|SHT|SH)\b\.?(?:\s*NO\b\.?)?\s*[:#\-]?\s*")
# "3 OF 8", "3/8": the total that follows the sheet's own number.
_SHEET_TOTAL_RE = re.compile(r"\s*(?:\bOF\s+|/\s*)[A-Z0-9]+\s*$")


# ============================================================================
# equipment_id: the Kobe Steel coding scheme.
#
# Item numbers on most of this archive are the dot-separated [UU].[L].NN.[S]
# shape taught in the title block prompt. A minority of sheets - the Kobe Steel
# ones - instead carry an "equipment" code in a completely different scheme,
# and for a long time its format was simply unknown, which is why nothing in
# code reshaped an item number: any pattern written on a guess would have
# silently mangled the very values it could not describe.
#
# The format is now known and closed:
#
#     [AAA-]XXNN[A]
#       AAA: optional prefix of ONE TO THREE letters, with a trailing dash
#       XX : required 2 letters
#       NN : required 2 digits
#       A  : optional single trailing letter
#
# All letters uppercase. The dash exists only to separate the optional prefix;
# a code without a prefix has no dash. So this is now worth enforcing, and -
# more useful than enforcing - worth REPAIRING by position, exactly the way
# drawing numbers are: a glyph in a letter run is a letter and a glyph in a
# digit run is a digit, whatever the OCR thought it saw.
# ============================================================================

EQUIPMENT_HUMAN_FORMAT = "[A-AAA-]XXNN[A]"
EQUIPMENT_SEP = "-"

# The canonical shape, for recognising a value that is already correct.
EQUIPMENT_RE = re.compile(r"^(?:[A-Z]{1,3}-)?[A-Z]{2}[0-9]{2}[A-Z]?$")


def looks_like_equipment_id(value: str) -> bool:
    """Is this value an equipment code we can make sense of?

    Delegates to the normaliser rather than re-deriving the rules. The two used
    to be written separately — a coarse length-and-character-class gate here, the
    real decision there — and they disagreed the moment the prefix became
    variable-length: "AB123456" passed the gate and was then rejected by the
    normaliser. One of them has to be the authority, and it should be the one
    that does the work.
    """
    return normalize_equipment_id(value)[1] != "invalid"


# The other item format: dot-separated groups, [UU].[L].NN.[S]. Taught to the
# model in the prompt and deliberately NOT enforced — the sheets carry codes
# this shape cannot describe, and mangling them would be worse than storing
# them as read. It is used only to decide whether a value is worth warning
# about.
ITEM_DOT_RE = re.compile(r"^[A-Z0-9]+(?:\.[A-Z0-9]+)+$")


def item_number_conforms(value: Any) -> bool:
    """Does this item number match either known format?

    A value matching neither is still kept — a missing item number is
    recoverable by re-reading the sheet, a silently dropped one is not — but the
    sheet earns a warning so somebody can look at it. That is the whole purpose
    of this predicate: it decides what to SAY, never what to store.
    """
    text = unicodedata.normalize("NFKC", str(value or "")).strip().upper()
    if not text:
        return False
    if ITEM_DOT_RE.match(text):
        return True
    return EQUIPMENT_RE.match(text) is not None


def _same_drawing(a: Any, b: Any) -> bool:
    """Do these two references name the same drawing?

    Compared on alphanumerics alone, so "34-04-01-M-U4-501" and "340401MU4501"
    are one drawing however either was punctuated.
    """
    def strip(value: Any) -> str:
        return re.sub(r"[^A-Z0-9]", "", str(value or "").upper())

    left, right = strip(a), strip(b)
    return bool(left) and left == right


def drop_self_references(rows: List[dict], full_number: Any,
                         core_number: Any = None) -> Tuple[List[dict], List[str]]:
    """Remove rows where a sheet lists itself among its own references.

    Seen in real output. A sheet cannot reference itself: the row is an
    extraction artefact, and left in place it becomes a self-loop in the graph —
    `UPSERT_DOCUMENT` MERGEs the reference target, so the target resolves to the
    document itself and the sheet ends up pointing at nothing but itself.

    Nothing upstream could have caught it. References are read at stage 5, and
    the sheet's own drawing number is not known until stage 6, so this is the
    first point at which the comparison can be made at all.

    Returns (kept, removed) so the caller can say what it dropped rather than
    dropping it silently.
    """
    kept, removed = [], []
    for row in rows or []:
        number = row.get("drawing_number") if isinstance(row, dict) else None
        if _same_drawing(number, full_number) or (
                core_number and _same_drawing(number, core_number)):
            removed.append(str(number))
            continue
        kept.append(row)
    return kept, removed


def _fits_equipment_body(chunk: str) -> bool:
    """Could `chunk` be the XXNN[A] body, allowing for OCR confusion?

    Shape only, not correctness: a character is acceptable in a letter position
    if it is a letter OR a digit the confusion table can turn into one, and the
    same in reverse for a digit position. That is what lets the splitter tell
    "AB12" apart from a prefix that happens to be the same length, without
    pre-judging which characters need repairing.
    """
    if len(chunk) not in (4, 5):
        return False
    positions = [(chunk[0:2], "A"), (chunk[2:4], "D"), (chunk[4:5], "A")]
    for part, kind in positions:
        for ch in part:
            if kind == "D" and not (ch.isdigit() or ch in _LETTER_TO_DIGIT):
                return False
            if kind == "A" and not (ch.isalpha() or ch in _DIGIT_TO_LETTER):
                return False
    return True


def normalize_equipment_id(raw: Any) -> Tuple[str, str, List[str]]:
    """Normalise one equipment code to EQUIPMENT_HUMAN_FORMAT.

    Returns (value, status, notes) with status one of:
      "ok"       - already canonical
      "repaired" - character confusions fixed by position
      "invalid"  - not an equipment code; `value` comes back as given

    Splitting is by separator first and by length second, because both spellings
    occur on the sheets: "KS-AB12" and "KSAB12" are the same code. A bare
    six-character token is read as prefix + body, which is the only reading that
    fits the format.
    """
    text = unicodedata.normalize("NFKC", str(raw or "")).strip().upper()
    if not text:
        return "", "invalid", ["empty"]
    # A dot is the signature of the other item format ("02.M.02"). The two
    # schemes must never be able to consume each other's values, and this is
    # the cheapest possible way to say so.
    if "." in text:
        return str(raw), "invalid", ["contains a dot; that is the item format"]

    tokens = [t for t in _SEP_SPLIT_RE.split(text) if t]
    prefix, body, notes = "", "", []

    if len(tokens) == 2 and 1 <= len(tokens[0]) <= 3:
        prefix, body = tokens[0], tokens[1]
    elif len(tokens) == 1:
        # No dash, so the prefix — if there is one — is run together with the
        # body. The body is always 4 or 5 characters, so whatever precedes the
        # last 4 or 5 is the prefix. Prefer the 4-character reading: "ABAB12"
        # is a 2-letter prefix on "AB12", not a 1-letter prefix on "BAB12",
        # because the body's own shape (2 letters then 2 digits) only fits one
        # of those.
        body = tokens[0]
        for body_len in (4, 5):
            head, tail = body[:-body_len], body[-body_len:]
            if len(head) <= 3 and _fits_equipment_body(tail):
                prefix, body = head, tail
                break
    else:
        return str(raw), "invalid", [f"{len(tokens)} groups, expected 1 or 2"]

    if len(body) not in (4, 5):
        return str(raw), "invalid", [f"body {body!r} is {len(body)} chars, expected 4 or 5"]

    # Each run is coerced to the class its POSITION demands, never the other
    # way round: prefix and XX are letters, NN is digits, the tail is a letter.
    # This is the same rule the drawing number uses, with this format's own
    # positions.
    changed = False
    fixed: dict[str, str] = {}
    for name, chunk, kind in (("prefix", prefix, "A"),
                              ("head", body[0:2], "A"),
                              ("mid", body[2:4], "D"),
                              ("tail", body[4:5], "A")):
        if not chunk:
            fixed[name] = ""
            continue
        # Repair, not reinterpretation. A run is only coerced when it already
        # contains at least one character of the class its position calls for,
        # so a damaged "AB1Z" is fixed to "AB12" while an all-letter run in a
        # digit position is refused outright rather than being converted
        # wholesale into digits that were never on the sheet.
        wanted = str.isdigit if kind == "D" else str.isalpha
        if not any(wanted(c) for c in chunk):
            return str(raw), "invalid", notes + [
                f"{name} {chunk!r} has no character of type {kind}"]
        value, was_changed, sub = _coerce_segment(chunk, kind)
        if value is None:
            return str(raw), "invalid", notes + sub
        changed |= was_changed
        notes += sub
        fixed[name] = value

    head = fixed["prefix"] + EQUIPMENT_SEP if fixed["prefix"] else ""
    value = head + fixed["head"] + fixed["mid"] + fixed["tail"]

    if not EQUIPMENT_RE.match(value):
        return str(raw), "invalid", notes + [
            f"{value!r} still does not match {EQUIPMENT_HUMAN_FORMAT}"]
    return value, ("repaired" if changed else "ok"), notes


# ============================================================================
# item_number: the two formats, and the one function that decides between them.
#
# For a long time nothing in code reshaped an item number at all. The reason was
# sound - the equipment codes above share this field, and a regex written for
# one scheme would silently mangle the other - but the caution cost more than it
# saved:
#
#   * a sheet printing "02V02" was stored exactly so and flagged off-format
#     forever, when the dots it is missing are the one thing about it that is
#     not in doubt;
#   * and a short value could fall THROUGH the item format into the equipment
#     repair. "2V02" reads as an equipment body, whose head run is then coerced
#     to letters, and the archive gained a "ZV02" that was never on any sheet -
#     stored as if it were correct, with nothing said about it.
#
# So the decision is written down here, as an ORDER rather than as a pattern.
# Each step is reached only when the ones above it have declined, and that order
# is the whole design: it is what stops the two schemes consuming each other's
# values. Nothing here invents or loses a character - the output is always the
# input with its separators moved - and a value no step can place comes back
# exactly as it came.
# ============================================================================

# One run of one character class. The prompt already states this rule as the
# fallback for a value fitting neither template: "insert '.' at the natural
# boundaries between digit runs and letter runs". This is that sentence.
_ITEM_RUN_RE = re.compile(r"[A-Z]+|[0-9]+")

# A longer run is ambiguous and is left alone: "02M0212" could be [02][M][02][12]
# or [02][M][0212], and only the sheet knows which. Guessing would put a number
# in the archive that nobody printed, which is the failure this whole function
# exists to prevent.
_ITEM_RUN_MAX_LEN = 2
_ITEM_RUN_COUNT = (2, 4)


def _is_equipment_shaped(text: str) -> bool:
    """Should `text` be offered to the equipment repair at all?

    Equipment codes are letters first: an optional letter prefix, then the
    required XX. A value that starts with a digit is an item number whatever
    else is true of it, and must never reach a repair whose positional rules
    would coerce those leading digits into letters.
    """
    core = "".join(ch for ch in text if ch.isalnum())
    return 4 <= len(core) <= 6 and core[0].isalpha() and core[1].isalpha()


def normalize_item_number(raw: Any) -> Tuple[str, str, List[str]]:
    """Put one item number into whichever of the two formats it belongs to.

    Returns (value, status, notes) with status one of:
      "ok"       - already canonical
      "repaired" - regrouped, with every character it arrived with
      "invalid"  - neither format fits; `value` comes back exactly as given

    Every caller stores an "invalid" value anyway. The status decides what the
    sheet is TOLD, never what the archive keeps.
    """
    text = unicodedata.normalize("NFKC", str(raw or "")).strip().upper()
    if not text:
        return "", "invalid", ["empty"]

    def verdict(value: str, note: str) -> Tuple[str, str, List[str]]:
        unchanged = value == str(raw or "").strip()
        return value, ("ok" if unchanged else "repaired"), ([] if unchanged else [note])

    # 1. Already an equipment code. First, because "AB12" would satisfy the run
    #    rules below just as happily, and a dashed "KS-AB12" must not have its
    #    dash rewritten as a dot.
    if EQUIPMENT_RE.match(text):
        return verdict(text, "already an equipment code")

    # 2. Already carries dots, so it is already the item format - including the
    #    shapes step 4 refuses, like the four-digit tail of "02.M.0212". A value
    #    that has already said where its own groups end is not improved by a
    #    second opinion about it.
    if ITEM_DOT_RE.match(text):
        return verdict(text, "already the item format")

    # 3. Equipment-shaped and dot-less: the Kobe Steel repair gets it.
    if _is_equipment_shaped(text):
        value, status, notes = normalize_equipment_id(text)
        if status != "invalid":
            return value, status, notes

    # 4. Insert the dots. Every separator is a group boundary and so is every
    #    change of character class; that is the entire rule.
    parts = [p for p in _SEP_SPLIT_RE.split(text) if p]
    runs: List[str] = []
    for part in parts:
        found = _ITEM_RUN_RE.findall(part)
        if "".join(found) != part:
            # Something that is neither a letter nor a digit survived the split.
            # Not ours to regroup.
            return str(raw), "invalid", [f"{part!r} is not letters and digits"]
        runs += found

    low, high = _ITEM_RUN_COUNT
    if not low <= len(runs) <= high:
        return str(raw), "invalid", [f"{len(runs)} group(s), expected {low} to {high}"]
    if any(len(run) > _ITEM_RUN_MAX_LEN for run in runs):
        return str(raw), "invalid", ["a group is too long to place confidently"]
    if not any(run.isdigit() for run in runs):
        return str(raw), "invalid", ["no digit group"]

    value = ".".join(runs)
    if not ITEM_DOT_RE.match(value):
        return str(raw), "invalid", [f"{value!r} is still not the item format"]
    return verdict(value, "grouped by character class")


def normalize_item_numbers(values: Any) -> Tuple[List[str], List[str]]:
    """Normalise a whole item list. Returns (items, repairs).

    `repairs` holds one "as read -> as stored" line per value the repair
    changed, which is what the sheet's warning is built from. Nothing is ever
    dropped: a value neither format fits is kept exactly as it came.
    """
    items: List[str] = []
    repairs: List[str] = []
    for value in clean_item_numbers(values):
        fixed, status, _notes = normalize_item_number(value)
        if status == "invalid":
            items.append(value)
            continue
        items.append(fixed)
        # Compared, not asked. `normalize_equipment_id` calls "KSAB12" -> "KS-AB12"
        # an "ok" because it coerced no character, which is true of the repair and
        # false of the value: the archive got a different string than the sheet
        # showed, and that is the only thing the operator needs told.
        if fixed != value:
            repairs.append(f"{value} -> {fixed}")
    # Cleaned twice, because the repair can send two values that arrived
    # different to the same place: "02V02" and "02.V.02" are one item number,
    # and the list must not carry it twice.
    return clean_item_numbers(items), repairs


# ============================================================================
# reference_dwg tables usually list many drawings that share a long prefix.
# Only the first row is written out in full; the rest use ditto marks, dashes,
# or simply omit the shared head. These are expanded deterministically here
# rather than being left to the LLM.
# ============================================================================

# Normalised through the SAME pipeline _tokenize_reference applies to the cell,
# because a token that survives normalisation differently can never match. NFKC
# decomposes U+2033 DOUBLE PRIME into two U+2032 PRIME, so the double-prime
# member below was unreachable - a reference row dittoed with it was reported
# invalid and the reference silently lost.
_DITTO_TOKENS = {
    unicodedata.normalize("NFKC", _t).upper()
    for _t in {'"', "''", "\u2033", "\u201d", ",,", "DO", "DITTO", "SAME",
                 "IDEM", "*", "\u2022", "\u2014", "\u2013"}
}


def _tokenize_reference(raw: Any) -> List[str]:
    """Split a reference cell into its written segments, dropping ditto marks."""
    s = unicodedata.normalize("NFKC", str(raw or "")).upper().strip()
    toks = [t for t in _SEP_SPLIT_RE.split(s) if t]
    return [t for t in toks if t not in _DITTO_TOKENS]


def _fits_kind(token: str, kind: str) -> bool:
    """Whether a written token could belong in a slot of this character class.

    "D" is digits only and "A" is a single letter, so those two genuinely
    discriminate between alignments. "M" is the alphanumeric sub-technologic
    group, which accepts anything a token can be — it scores, but it never
    breaks a tie on its own.
    """
    if kind == "D":
        return token.isdigit()
    if kind == "A":
        return token.isalpha()
    return token.isalnum()


def _align_tokens(tokens: List[str]) -> Optional[Tuple[int, List[Tuple[str, int]]]]:
    """Right-align written tokens onto the drawing-number slots.

    Omitted leading segments are the shared prefix; whichever alignment fits the
    slots best wins. Returns (offset, segments) or None.

    Scoring counts BOTH the slot length and its character class. Length alone
    could not tell a ("D", 2) digit slot from an ("M", 2) alphanumeric one, so a
    row abbreviated to two tokens could align a position off and still win —
    which put the unit number where the sub-technologic code belonged and
    produced a confidently wrong reference. A token that is all digits now
    prefers a digit slot, and a lone letter prefers the department slot.
    """
    best = None
    for extra in (0, 1):   # with or without a trailing sheet number
        segments = list(DRAWING_NUMBER_SEGMENTS) + ([SHEET_SEGMENT] if extra else [])
        if len(tokens) > len(segments):
            continue
        offset = len(segments) - len(tokens)
        score = 0
        for i, t in enumerate(tokens):
            kind, n = segments[offset + i]
            if len(t) == n:
                score += 1
            if _fits_kind(t, kind):
                score += 1
        if best is None or score > best[0]:
            best = (score, offset, segments)
    if best is None:
        return None
    return best[1], best[2]


def _prefix_groups(normalized: str) -> List[str]:
    """The six standard groups of a standard number, for the rows below it to
    inherit as their shared prefix."""
    core, _ = split_drawing_number(normalized)
    flat, parts, pos = re.sub(r"[^A-Z0-9]", "", core), [], 0
    for _, n in DRAWING_NUMBER_SEGMENTS:
        parts.append(flat[pos:pos + n])
        pos += n
    return parts


def expand_reference_rows(rows: List[dict], source: str = "raw") -> List[dict]:
    """Resolve shared prefixes / ditto marks and put every reference's
    separators in place.

    `source` names the cell a row is read from. The pipeline reads the printed
    cell ("raw"). An operator's save reads the number they see and may have
    corrected ("number"): rebuilding it from the printed cell threw away every
    correction - theirs and the final pass's - on every save.

    No character of a reference is ever converted, and every reference is
    grouped by the standard's positions like any drawing number. A row shorter
    than a full number is an abbreviation: it inherits the leading groups of
    the full number above it, the written characters staying exactly as
    written. A row that is still short is kept as it is, and reported.
    """
    resolved: List[dict] = []
    prev_core: Optional[List[str]] = None

    for row in rows:
        if not isinstance(row, dict):
            row = {"drawing_number": str(row), "description": ""}
        raw = row.get("drawing_number_raw") or row.get("drawing_number") or ""
        cell = (row.get("drawing_number") or raw) if source == "number" else raw
        tokens = _tokenize_reference(cell)

        # 1) A complete number: its separators, nothing else. This is the common
        #    case and it must not go through prefix expansion - "340401 MU4501"
        #    is a full number that merely lost its separators, not an
        #    abbreviated row inheriting a shared prefix.
        normalized, status, notes = normalize_drawing_number(cell)
        written = sum(len(t) for t in _number_groups(cell))

        # 2) Shorter than a full number: an abbreviated row. The groups it
        #    omits are the shared prefix of the full number above it; the
        #    written ones stay exactly as written. Taken when the two make a
        #    full number, standard or not ("8O8" under 34-05-25-K-PE-805 is
        #    34-05-25-K-PE-8O8 - a misread, perhaps, but not ours to fix).
        if written < DRAWING_NUMBER_CORE_LEN:
            parts: Optional[List[str]] = None
            if not tokens:
                parts = list(prev_core) if prev_core else None
            elif prev_core:
                aligned = _align_tokens(tokens)
                if aligned is not None:
                    offset, segments = aligned
                    slots: List[Optional[str]] = [None] * len(segments)
                    for i, t in enumerate(tokens):
                        slots[offset + i] = t
                    for i in range(len(segments)):
                        if slots[i] is None and i < len(prev_core):
                            slots[i] = prev_core[i]
                    if offset > 0 and all(x is not None for x in slots):
                        parts = [x for x in slots if x is not None]
            if parts:
                expanded = normalize_drawing_number(DRAWING_NUMBER_SEP.join(parts))
                if _flat(expanded[0]) and len(_flat(expanded[0])) in (
                        DRAWING_NUMBER_CORE_LEN, DRAWING_NUMBER_FULL_LEN):
                    normalized, status, notes = expanded
            elif not tokens and not normalized:
                notes = ["unresolvable reference"]

        if normalized and len(_flat(normalized)) >= DRAWING_NUMBER_CORE_LEN:
            prev_core = _prefix_groups(normalized)

        out = dict(row)
        out["drawing_number_raw"] = str(raw)
        out["drawing_number"] = normalized or str(cell)
        out["drawing_number_status"] = status
        out.pop("drawing_number_notes", None)
        if notes and status != "ok":
            out["drawing_number_notes"] = notes
        out.setdefault("description", "")
        resolved.append(out)

    return resolved


def dedupe_reference_rows(rows: List[dict]) -> List[dict]:
    """Collapse rows that resolved to the same drawing number.

    Reference tables repeat the same drawing constantly - once per zone it
    appears in, once per discipline that cares about it, written out in one row
    and dittoed in the next, or simply typed twice - and every one of those rows
    survives prefix expansion as its own entry.
    `app/services/graph.py` already de-duplicated before writing edges, but only
    there: the stored `text_structured`, the document page and the Qdrant payload
    all kept the copies, so the same sheet was listed four times to an operator
    who then had to read all four to see they were identical.

    Deliberately SEPARATE from `expand_reference_rows`, which stays a pure
    expansion: a ditto row resolving to the number above it is expansion working
    correctly, and the tests for it index the result positionally. Collapsing is
    a different decision, taken by the caller once expansion has settled what
    each row actually points at.

    Keyed on the RESOLVED number rather than the raw cell, because resolving the
    shared prefix is exactly what reveals that `"806"` and
    `"34-05-25-K-PE-806"` are one drawing. A row still shorter than a full
    number has no trustworthy key - two "502" fragments with no prefix to
    inherit may be two drawings - so it passes through untouched.

    First occurrence keeps its position. A later duplicate contributes only its
    description, and only when the winner has none, so a bare repeat cannot
    overwrite the row that actually carried the title.
    """
    out: List[dict] = []
    first_seen: Dict[str, int] = {}

    for row in rows:
        number = str(row.get("drawing_number") or "")
        # A complete number is a key, standard or not; a fragment that could
        # not be completed is not - two "502"s may be two drawings.
        if not number or row.get("drawing_number_status") == "invalid" \
                or len(_flat(number)) < DRAWING_NUMBER_CORE_LEN:
            out.append(row)
            continue

        at = first_seen.get(number)
        if at is None:
            first_seen[number] = len(out)
            out.append(row)
            continue

        kept = out[at]
        if not str(kept.get("description") or "").strip():
            description = str(row.get("description") or "").strip()
            if description:
                kept["description"] = description

    return out


# ============================================================================
# item_number: tidying only. The reshaping is `normalize_item_number` above,
# and it is deliberately NOT done here - this function is called on candidate
# lists and on merges, where the job is to keep the list clean and leave every
# value alone. One repair, run once, at one point in the pipeline.
# ============================================================================

def clean_item_numbers(values: Any) -> List[str]:
    """Trim, drop empties and de-duplicate, preserving order. Nothing else."""
    if not isinstance(values, list):
        values = [values] if values else []
    out, seen = [], set()
    for v in values:
        text = str(v or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
    return out


# How many candidates are worth carrying into the title block prompt. A sheet
# with more distinct item numbers than this is either enormous or the model has
# started reading a table it should not; either way, truncating bounds the
# prompt rather than letting one bad region inflate every request.
ITEM_CANDIDATE_LIMIT = 40


def clean_item_candidates(values: Any) -> Tuple[List[str], List[str]]:
    """Tidy the item numbers the text pass reported. Returns (kept, dropped).

    The prompt already forbids bare integers, because the 1, 2, 3... counter in
    the first column of a material list looks exactly like an item number and is
    the single most likely thing to pollute the archive's most important field.
    This repeats the rule in code, because a prompt is a request and a filter is
    a guarantee.

    Deliberately nothing else: `clean_item_numbers` explains why no regex may
    reshape these values, and the same reasoning applies here. A candidate that
    is not obviously a row index is passed through untouched for the title block
    pass to judge against the image.
    """
    kept, dropped = [], []
    for value in clean_item_numbers(values):
        # A row index: "1", "07", "42". A real item number carries a group
        # separator or a letter, never a bare one- or two-digit count.
        if value.isdigit() and len(value) <= 2:
            dropped.append(value)
            continue
        kept.append(value)
    return kept[:ITEM_CANDIDATE_LIMIT], dropped


# ============================================================================
# contractor: one firm, one spelling.
#
# The set of firms on a plant this size is small and closed, and the model does
# not know that. It reads a hand-lettered name off a scan and writes its best
# transcription, so one company arrives as "Italimpianti", "ITALIMPIANTI",
# "italimpiantic" and "ITALIMPIANTIC" - and the graph, which MERGEs a
# :Contractor on the name itself, then holds four firms where there is one.
#
# Feeding the archive's own spellings back into the prompt was the first answer,
# and on its own it is not enough: it ASKS, and a model that reads a trailing
# flourish as a "C" answers honestly. So the spelling is also decided here, on
# the way in, against the names the archive already uses.
#
# Advisory stays advisory. A name matching nothing known is stored exactly as
# read, because the first sheet of a genuinely new contractor must still be able
# to name it - forcing it onto the nearest existing firm is a worse failure than
# a typo. And every substitution earns a warning, so the one case this gets
# wrong is a case an operator can see and undo.
# ============================================================================

def contractor_display(name: Any) -> str:
    """The form a contractor is STORED in: lower case, single spaces.

    One firm arrived as "ITALIMPIANTI", "Italimpianti" and "italimpianti", and
    every listing, the graph's :Contractor nodes and the filters counted those
    as three companies. Case says nothing about which firm it is, so it is
    removed from the stored value itself rather than only from the comparison.
    Persian names are unaffected - they have no case.
    """
    return " ".join(unicodedata.normalize("NFKC", str(name or "")).lower().split())


# Words that say what KIND of company it is, never WHICH one: "Italimpianti
# S.p.A." and "Italimpianti" are one firm. Dropped from the comparison key only
# when they follow the name, never when they are the name.
_CONTRACTOR_LEGAL_FORMS = frozenset({
    "SPA", "SRL", "SA", "AG", "GMBH", "LTD", "LIMITED", "INC", "CO", "CORP",
    "CORPORATION", "COMPANY", "PLC", "LLC", "BV", "NV",
})


def _contractor_words(name: Any) -> List[str]:
    """The name's words, upper case, with dotted abbreviations closed up.

    "S.p.A." and "S. P. A." both become the one word "SPA": dots are dropped
    first, and a run of single letters left standing apart is read as one
    abbreviation rather than as several words.
    """
    text = unicodedata.normalize("NFKC", str(name or "")).upper().replace(".", "")
    words: List[str] = []
    in_run = False
    for word in re.findall(r"[^\W_]+", text):
        if len(word) == 1 and in_run:
            words[-1] += word
        else:
            words.append(word)
            in_run = len(word) == 1
    return words


def contractor_key(name: Any) -> str:
    """The form two spellings of one firm agree on: case, spacing,
    punctuation and trailing legal form removed.

    Letters are matched with a Unicode word pattern rather than an ASCII range -
    some sheets carry the name in Persian, and a filter that dropped those
    characters would key every Persian contractor to the empty string, which is
    one firm called nothing.
    """
    words = _contractor_words(name)
    kept = [w for i, w in enumerate(words) if i == 0 or w not in _CONTRACTOR_LEGAL_FORMS]
    return "".join(kept)


# How alike two keys must be before they are called the same firm. High on
# purpose: this decision WRITES, and two real contractors merged into one is a
# worse error than one firm listed twice. "ITALIMPIANTI" against "ITALIMPIANTIC"
# is 0.96; two genuinely different firms are nowhere near.
CONTRACTOR_SIMILARITY = 0.88

# A known name found whole inside a longer reading is the same firm with more
# written after it - "ITALIMPIANTI" in "ITALIMPIANTIGENOVA". Only for keys long
# enough that finding one inside another cannot be a coincidence.
CONTRACTOR_CONTAINMENT_MIN = 6


def contractor_match(key: str, other: str) -> Optional[str]:
    """How two contractor keys are the same firm, or None when they are not.

    "exact"     the same key: the spellings differ only in case, spacing,
                punctuation or legal form - a tidy-up, not a judgement
    "contains"  the shorter key appears whole inside the longer one
    "similar"   a close misreading, SequenceMatcher >= CONTRACTOR_SIMILARITY
    """
    if not key or not other:
        return None
    if key == other:
        return "exact"
    short, long_ = sorted((key, other), key=len)
    if len(short) >= CONTRACTOR_CONTAINMENT_MIN and short in long_:
        return "contains"
    if SequenceMatcher(None, key, other).ratio() >= CONTRACTOR_SIMILARITY:
        return "similar"
    return None


def canonical_contractor(name: Any,
                         known: Optional[List[str]] = None) -> Tuple[str, Optional[str]]:
    """Resolve `name` to the spelling the archive already uses.

    Returns (value, matched). `value` is always in the stored form (see
    `contractor_display`). `matched` is the known name when resolving it took a
    judgement - a containment or a close misreading - and None when the name was
    only tidied (case, spacing, punctuation, legal form) or matched nothing
    known, in which case it is kept as read. The judgement is the part an
    operator should be told about; the tidying is not.
    """
    text = contractor_display(name)
    key = contractor_key(text)
    if not key:
        return text, None

    best, best_rank, best_ratio = None, 0, 0.0
    for candidate in known or []:
        shown = contractor_display(candidate)
        how = contractor_match(key, contractor_key(shown))
        if how == "exact":
            return shown, None
        if how is None:
            continue
        # A containment is a firmer answer than a resemblance; among equals,
        # the closer spelling wins.
        rank = 2 if how == "contains" else 1
        ratio = SequenceMatcher(None, key, contractor_key(shown)).ratio()
        if (rank, ratio) > (best_rank, best_ratio):
            best, best_rank, best_ratio = shown, rank, ratio

    if best is not None and best != text:
        return best, best
    return text, None


# ─── Reference logos ─────────────────────────────────────────────────────────
# On smaller sheets the contractor is a mark, not a spelled-out name, and the
# model has no way to know what an unfamiliar monogram stands for. Showing it
# the mark alongside the firm it belongs to is the one thing that turns an
# unreadable logo into a name.
#
# The directory IS the configuration: drop `italimpianti.png` in and the model
# is told "this mark belongs to italimpianti". The filename carries the label,
# so adding a contractor is copying a file, not editing code — and the label is
# then resolved against the archive's own spellings by the prompt, because the
# filename is a hint about which FIRM it is, never the spelling to store.
#
# Read once and cached: this runs on every sheet of an 800k-sheet import.

def _logo_label(path: Path) -> str:
    """`italimpianti.png` -> `italimpianti`, `kobe-steel.png` -> `kobe steel`."""
    return path.stem.replace("_", " ").replace("-", " ").strip()


@lru_cache(maxsize=1)
def contractor_logos() -> List[Tuple[str, "Image.Image"]]:
    """(label, image) for every logo on disk, sorted for a stable prompt.

    A missing directory, an unreadable file or no files at all are all normal:
    the prompt simply carries no reference logos and everything else works
    exactly as before. This is a hint, never a dependency.
    """
    directory = Path(CONTRACTOR_LOGO_DIR)
    if not directory.is_dir():
        return []

    logos: List[Tuple[str, "Image.Image"]] = []
    for path in sorted(directory.iterdir()):
        if path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
            continue
        try:
            with Image.open(path) as handle:
                logos.append((_logo_label(path), handle.convert("RGB")))
        except Exception as exc:
            _log(f"[logo] could not read {path.name}: {type(exc).__name__}: {exc}")
    if logos:
        _log(f"[logo] {len(logos)} reference logo(s): "
             f"{', '.join(name for name, _ in logos)}")
    return logos


def pil_to_base64(img: Image.Image, fmt="PNG") -> str:
    buf = BytesIO()
    img.save(buf, format=fmt)
    return base64.b64encode(buf.getvalue()).decode("utf-8")


def crop_with_padding(image: Image.Image, box,
                      padding_ratio: float = 0.0,
                      sheet_ratio: float = 0.0,
                      inward_boost: float = 1.0,
                      max_sheet_ratio: float = 1.0) -> Image.Image:
    """Crop `box` after expanding it.

    box             : [x1, y1, x2, y2] in pixels
    padding_ratio   : padding as a fraction of the box's own width/height
    sheet_ratio     : minimum padding as a fraction of the full sheet size. This
                      is the floor that fixes the old formula: a title block that
                      is only a few percent of an A0 sheet gets almost no useful
                      context from a box-relative ratio alone.
    inward_boost    : multiplier applied to the sides facing the sheet centre.
                      Title blocks sit on an edge, so nearly all the surrounding
                      content (item numbers, notes, tables) lies inward.
    max_sheet_ratio : hard cap on padding, as a fraction of the sheet size.
    """
    x1, y1, x2, y2 = (float(v) for v in box)
    W, H = image.size

    pad_x = max((x2 - x1) * padding_ratio, W * sheet_ratio)
    pad_y = max((y2 - y1) * padding_ratio, H * sheet_ratio)
    pad_x = min(pad_x, W * max_sheet_ratio)
    pad_y = min(pad_y, H * max_sheet_ratio)

    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    left   = pad_x * (inward_boost if cx > W / 2 else 1.0)
    right  = pad_x * (inward_boost if cx <= W / 2 else 1.0)
    top    = pad_y * (inward_boost if cy > H / 2 else 1.0)
    bottom = pad_y * (inward_boost if cy <= H / 2 else 1.0)

    nx1 = max(0, int(x1 - left))
    ny1 = max(0, int(y1 - top))
    nx2 = min(W, int(x2 + right))
    ny2 = min(H, int(y2 + bottom))

    return image.crop((nx1, ny1, nx2, ny2))


def estimate_image_tokens(w: int, h: int) -> int:
    """Estimate dots.mocr image token count (1 token = 28x28 px)."""
    return max(1, round(w / 28)) * max(1, round(h / 28))


def fit_for_ocr(image: Image.Image, max_pixels: int = MAX_TILE_PIXELS):
    """Downscale the image to the pixel budget if needed.

    Returns: (image, meta). meta["needs_tiling"] means the downscale was severe
    enough to risk legibility.
    """
    w, h = image.size
    px = w * h

    if px <= max_pixels:
        meta = {
            "resized": False,
            "scale": 1.0,
            "orig_size": [w, h],
            "sent_size": [w, h],
            "orig_megapixels": round(px / 1e6, 2),
            "est_image_tokens": estimate_image_tokens(w, h),
            "needs_tiling": False,
        }
        return image, meta

    beta = math.sqrt(px / max_pixels)
    nw = max(1, int(w / beta))
    nh = max(1, int(h / beta))
    out = image.resize((nw, nh), Image.LANCZOS)
    scale = 1.0 / beta

    meta = {
        "resized": True,
        "scale": round(scale, 3),
        "orig_size": [w, h],
        "sent_size": [nw, nh],
        "orig_megapixels": round(px / 1e6, 2),
        "est_image_tokens": estimate_image_tokens(nw, nh),
        # Past this point downscaling is not enough; horizontal tiling is required
        "needs_tiling": scale < MIN_SAFE_SCALE,
    }
    return out, meta


def crop_for_detection(image: Image.Image, label: str, box) -> Image.Image:
    """Apply the label-appropriate padding policy and crop."""
    if label == TITLE_BLOCK_LABEL:
        return crop_with_padding(
            image, box,
            padding_ratio=TITLE_BLOCK_PAD_RATIO,
            sheet_ratio=TITLE_BLOCK_PAD_SHEET_RATIO,
            inward_boost=TITLE_BLOCK_PAD_INWARD,
            max_sheet_ratio=TITLE_BLOCK_PAD_MAX_SHEET,
        )
    return crop_with_padding(image, box)


def run_yolo(image: Image.Image, with_crops: bool = True,
             stage: str = "region detection") -> List[dict]:
    """Input: PIL Image (not a file path). Returns list of detection dicts.

    with_crops=False skips cropping. The orientation probe only needs the boxes,
    and on an A0 sheet building crops that are immediately discarded is pure
    wasted memory and time.

    The detection itself happens in the detector container; only the cropping is
    local, because a crop is consumed by OCR a few lines later and the
    full-resolution sheet is already here. `stage` names the caller in the error
    raised when that container is unreachable — the pipeline runs two passes and
    "which one failed" is the first thing an operator asks.
    """
    try:
        found = detect_regions(image, conf=YOLO_CONF)
    except DetectionError as exc:
        # An unreachable detector is an outage, not an unreadable sheet: raise
        # so the task is retried instead of filing the drawing as dirty.
        raise ModelServerUnavailable(
            f"detector server unreachable — {stage}: {exc}") from exc

    detections = []
    for d in found:
        label = d["label"]
        xyxy = d["box"]

        detections.append({
            "label": label,
            "box": xyxy,
            "conf": d["conf"],
            "crop": crop_for_detection(image, label, xyxy) if with_crops else None,
        })

    return detections


# ============================================================================
# Title block selection.
# A sheet has exactly ONE title block. Multiple detections are assumed to be
# duplicates of the same block, so the largest one is kept. If a detection does
# not overlap the largest one, the detector is contradicting itself and the
# sheet is classified as dirty and skipped.
# ============================================================================

def box_area(box) -> float:
    x1, y1, x2, y2 = box
    return max(0.0, x2 - x1) * max(0.0, y2 - y1)


def intersection_over_smaller(a, b) -> float:
    """IoS instead of IoU: a small duplicate fully inside a large box scores ~1,
    which IoU would wrongly report as a near-miss."""
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    iw = max(0.0, min(ax2, bx2) - max(ax1, bx1))
    ih = max(0.0, min(ay2, by2) - max(ay1, by1))
    inter = iw * ih
    smaller = min(box_area(a), box_area(b))
    if smaller <= 0:
        return 0.0
    return inter / smaller


def select_title_block(detections: List[dict]) -> Tuple[Optional[dict], str, dict]:
    """Return (title_block_detection | None, status, info).

    status: "ok"          exactly one consistent title block
            "none"        no title block detected            -> dirty sheet
            "no_overlap"  contradictory detections           -> dirty sheet
    """
    tbs = [d for d in detections if d["label"] == TITLE_BLOCK_LABEL]
    info = {"candidates": len(tbs)}

    if not tbs:
        return None, "none", info

    main = max(tbs, key=lambda d: box_area(d["box"]))
    info["selected_box"] = [round(v, 1) for v in main["box"]]
    info["selected_conf"] = round(main["conf"], 3)

    overlaps = []
    for d in tbs:
        if d is main:
            continue
        ios = intersection_over_smaller(main["box"], d["box"])
        overlaps.append(round(ios, 3))
        if ios < TITLE_BLOCK_OVERLAP_MIN:
            info["overlaps"] = overlaps
            info["rejected_box"] = [round(v, 1) for v in d["box"]]
            return main, "no_overlap", info

    info["overlaps"] = overlaps
    return main, "ok", info


def extract_title_neighbors(image: Image.Image, tb_box) -> List[dict]:
    """Crop the two regions that can hold title-block satellite fields.

    Assumes the sheet is already oriented, i.e. the title block is at the bottom
    (bottom-right on large sheets, full-width bottom strip on small ones). The
    only free space adjacent to it is therefore ABOVE it and LEFT of it.
    A band is skipped when there is not enough free space in that direction,
    which is what makes small bottom-strip sheets produce only the "above" band.
    """
    W, H = image.size
    x1, y1, x2, y2 = (float(v) for v in tb_box)

    depth_x = W * NEIGHBOR_BAND_DEPTH_RATIO
    depth_y = H * NEIGHBOR_BAND_DEPTH_RATIO
    ov_x = W * NEIGHBOR_BAND_OVERLAP
    ov_y = H * NEIGHBOR_BAND_OVERLAP

    bands: List[dict] = []

    # --- band ABOVE the title block, spanning its width ---
    if y1 >= H * NEIGHBOR_BAND_MIN_RATIO:
        box = [max(0.0, x1 - ov_x), max(0.0, y1 - depth_y),
               min(W, x2 + ov_x), min(H, y1 + ov_y)]
        bands.append({"name": "above",
                      "description": "the region directly ABOVE the title block",
                      "box": box})

    # --- band LEFT of the title block, spanning its height ---
    if x1 >= W * NEIGHBOR_BAND_MIN_RATIO:
        box = [max(0.0, x1 - depth_x), max(0.0, y1 - ov_y),
               min(W, x1 + ov_x), min(H, y2 + ov_y)]
        bands.append({"name": "left",
                      "description": "the region directly LEFT of the title block",
                      "box": box})

    for b in bands:
        bx1, by1, bx2, by2 = (int(v) for v in b["box"])
        b["crop"] = image.crop((bx1, by1, bx2, by2))
        b["box"] = [round(v, 1) for v in b["box"]]

    return bands


def _apply_rot_norm(cx, cy, w_ratio, h_ratio, k):
    """Apply k clockwise 90-degree image rotations to normalized coordinates."""
    for _ in range(k):
        cx, cy = 1.0 - cy, cx
        w_ratio, h_ratio = h_ratio, w_ratio
    return cx, cy, w_ratio, h_ratio


def _orientation_score(cx, cy, w_ratio):
    """Higher score (closer to zero) = more likely the correct orientation."""
    if w_ratio >= STRIP_WIDTH_RATIO:
        # Small sheet: title_block is a bottom strip => only bottom-ness matters
        return -((cy - 1.0) ** 2)
    # Large sheet: title_block sits in the bottom-right corner
    return -((cx - 1.0) ** 2 + (cy - 1.0) ** 2)


def detect_rotation(image: Image.Image, detections: list):
    """Returns (k, info); k = number of required clockwise 90-degree rotations."""
    # Largest box, not highest confidence: consistent with select_title_block().
    tb, status, sel_info = select_title_block(detections)
    if tb is None:
        return 0, {"ok": False, "reason": "no_title_block", "k": 0,
                   "ambiguous": True, "selection": sel_info}

    W, H = image.size
    x1, y1, x2, y2 = tb["box"]

    cx0 = ((x1 + x2) / 2) / W
    cy0 = ((y1 + y2) / 2) / H
    wr0 = (x2 - x1) / W
    hr0 = (y2 - y1) / H

    scores = []
    for k in range(4):
        cx, cy, wr, _ = _apply_rot_norm(cx0, cy0, wr0, hr0, k)
        scores.append((_orientation_score(cx, cy, wr), k))

    scores.sort(reverse=True)
    best_score, best_k = scores[0]
    second_score = scores[1][0]

    info = {
        "ok": True,
        "k": best_k,
        "rotated_degrees_cw": 90 * best_k,
        "ambiguous": (best_score - second_score) < ORIENT_MARGIN,
        "title_block_conf": round(tb["conf"], 3),
        "title_block_selection": status,
        "selection": sel_info,
        "is_bottom_strip": wr0 >= STRIP_WIDTH_RATIO,
        "title_block_center_before": [round(cx0, 3), round(cy0, 3)],
        "scores": {k: round(s, 4) for s, k in scores},
    }
    return best_k, info


def auto_orient(image: Image.Image):
    """First YOLO pass on the raw image -> decide rotation -> corrected image."""
    probe = run_yolo(image, with_crops=False, stage="orientation probe")
    k, info = detect_rotation(image, probe)
    if k:
        image = image.rotate(-90 * k, expand=True)   # PIL: positive = counter-clockwise
    info["probe_detections"] = [
        {"label": d["label"], "conf": round(d["conf"], 3)} for d in probe
    ]
    info["size_after"] = list(image.size)
    return image, info


DOTS_OCR_PROMPT = """Please output the layout information from the PDF image, including each layout element's bbox, its category, and the corresponding text content within the bbox.
1. Bbox format: [x1, y1, x2, y2]
2. Layout Categories: The possible categories are ['Caption', 'Footnote', 'Formula', 'List-item', 'Page-footer', 'Page-header', 'Picture', 'Section-header', 'Table', 'Text', 'Title'].
3. Text Extraction & Formatting Rules:
    - Picture: For the 'Picture' category, the text field should be omitted.
    - Formula: Format its text as LaTeX.
    - Table: Format its text as HTML.
    - All Others (Text, Title, etc.): Format their text as Markdown.
4. Constraints:
    - The output text must be the original text from the image, with no translation.
    - All layout elements must be sorted according to human reading order.
5. Final Output: The entire output must be a single JSON object.
"""


# ============================================================================
# Revision codes
# ============================================================================
# This archive numbers revisions with numbers or letters, and the order is:
#
#     "" (first issue) < 0 < 1 < ... < 99 < A < A0 ... A9 < B < ... < Z
#
# Numbers start at 0 and run past 9 - "0", "3", "12" and "13" are all real
# codes - and they compare as numbers. Every letter outranks every number. A
# drawing re-issued inside one letter series carries the letter followed by ONE
# digit, "A2", "B5", which sorts inside its own letter. Anything else is not a
# revision code we can order, and an unorderable code is worse than an empty one
# - it would silently claim a position in the version history. So it is dropped,
# and the validator reports it rather than letting the drop pass unnoticed.
REVISION_CODE_RE = re.compile(r"^(?:[0-9]{1,2}|[A-Z][0-9]?)$")

REVISION_CODE_HUMAN_FORMAT = (
    'a number from "0" to "99" ("0", "3", "12"), one uppercase letter ("A"), or '
    'an uppercase letter followed by one digit ("A2", "B5")'
)


def _as_text(raw: Any) -> str:
    """`str(raw)`, except that None is "".

    `str(raw or "")` - the idiom this replaces - also turns the JSON number 0
    into "", which is how a revision "0" answered as a number vanished.
    """
    return "" if raw is None else str(raw)


def normalize_revision_code(raw: Any) -> str:
    """Canonical revision code, or "" when there is none / it is unusable.

    The single definition used by the pipeline validator, the ingest path and
    operator corrections alike - the three used to disagree. Canonical means
    upper case with separators removed; the characters themselves are never
    changed, and "05" stays "05".
    """
    code = re.sub(r"[^A-Z0-9]", "", _as_text(raw).upper())
    return code if REVISION_CODE_RE.match(code) else ""


# The numbers take 0..99. The letters come after them, each followed by room
# for its own ten sub-series: "A" = 100, "A0".."A9" = 101..110, "B" = 111, ...
_REVISION_LETTER_BASE = 100
_REVISION_LETTER_STEP = 11


def revision_rank(code: Any) -> int:
    """Sortable rank for a revision code:

        "" < 0 < 1 ... < 99 < A < A0..A9 < B < ... < Z

    Numbers are compared as numbers, so "12" sorts above "9". Every letter
    outranks every number. A letter followed by a digit is a sub-series *inside*
    its letter, so "A2" sorts after "A" and before "B".

    Stored in `revisions.revision_rank`; migration 0005 recomputed the column
    with this very function, so a change here needs a migration of its own.
    """
    code = normalize_revision_code(code)
    if not code:
        return -1
    if code.isdigit():
        return int(code)
    base = _REVISION_LETTER_BASE + (ord(code[0]) - ord("A")) * _REVISION_LETTER_STEP
    return base + (1 + int(code[1]) if len(code) > 1 else 0)


def _extract_json_from_response(raw: str):
    """Some models wrap JSON in ```json ... ``` fences; strip them before parsing."""
    raw = raw.strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```[a-zA-Z]*\n", "", raw)
        raw = re.sub(r"\n```$", "", raw)
    return json.loads(raw)


def _repetition_ratio(text: str, n: int = 40) -> float:
    """Ratio of unique n-char shingles. A low value means the model is looping."""
    s = re.sub(r"\s+", " ", text).strip()
    if len(s) < n * 4:
        return 1.0
    step = max(1, n // 2)
    shingles = [s[i:i + n] for i in range(0, len(s) - n + 1, step)]
    if not shingles:
        return 1.0
    return len(set(shingles)) / len(shingles)


def check_ocr_output(raw: str, finish_reason: Optional[str]) -> Optional[str]:
    """Return a failure reason, or None if the output looks usable."""
    if not raw or not raw.strip():
        return "empty_output"
    if finish_reason == "length":
        return "truncated_output"
    ratio = _repetition_ratio(raw)
    if ratio < OCR_REPETITION_THRESHOLD:
        return f"degenerate_repetition(ratio={ratio:.2f})"
    return None


def _parse_ocr_payload(raw_content: str) -> Tuple[List[dict], bool]:
    """Turn a raw OCR/VLM answer into a list of layout elements.

    Shared by the OCR path and the fallback so both degrade the same way: text
    that is not JSON becomes one Text element rather than being discarded.
    """
    try:
        parsed = _extract_json_from_response(raw_content)
        parse_ok = True
    except (json.JSONDecodeError, TypeError):
        return [{"bbox": None, "category": "Text", "text": raw_content}], False

    if isinstance(parsed, dict):
        parsed = parsed.get("elements") or parsed.get("layout") or [parsed]
    if not isinstance(parsed, list):
        parsed = [parsed]
    return parsed, parse_ok


def _vlm_fallback_ocr(b64: str, tag: str,
                      ocr_error: str) -> Tuple[Optional[List[dict]], Optional[str]]:
    """Read a crop with the structuring VLM after OCR has exhausted its retries.

    Returns (elements, None) on success, (None, reason) otherwise. `reason` is
    None when the fallback was deliberately not attempted.

    An infrastructure failure is excluded on purpose: "the OCR server was not
    there" is a transient condition the task should be requeued for, not a
    reason to process an entire batch through the weaker reader.
    """
    if not OCR_VLM_FALLBACK_ENABLED:
        return None, None
    if _is_infrastructure_failure(ocr_error):
        _log(f"    [ocr:{tag}] skipping VLM fallback - OCR failure looks like "
             f"infrastructure ({ocr_error})")
        return None, None

    _log(f"    [ocr:{tag}] OCR gave up ({ocr_error}) - falling back to the VLM")
    try:
        response = struct_client.chat.completions.create(
            model=STRUCT_MODEL_NAME,
            messages=[{
                "role": "user",
                "content": [
                    {"type": "text", "text": DOTS_OCR_PROMPT},
                    {"type": "image_url",
                     "image_url": {"url": f"data:image/png;base64,{b64}"}},
                ],
            }],
            temperature=OCR_VLM_FALLBACK_TEMPERATURE,
            max_tokens=OCR_RESERVED_OUTPUT_TOKENS,
            timeout=OCR_VLM_FALLBACK_TIMEOUT,
            extra_body=_struct_extra_body(),
        )
    except Exception as exc:
        reason = f"{type(exc).__name__}: {exc}"[:300]
        _log(f"    [ocr:{tag}] VLM fallback failed - {reason}")
        return None, reason

    choice = response.choices[0]
    raw_content = (choice.message.content or "").strip()
    problem = check_ocr_output(raw_content, getattr(choice, "finish_reason", None))
    if problem:
        _log(f"    [ocr:{tag}] VLM fallback rejected - {problem}")
        return None, problem

    elements, _ = _parse_ocr_payload(raw_content)
    _log(f"    [ocr:{tag}] VLM fallback succeeded - {len(elements)} element(s)")
    return elements, None


def _usage_dict(usage) -> Optional[dict]:
    if usage is None:
        return None
    return {"prompt_tokens": getattr(usage, "prompt_tokens", None),
            "completion_tokens": getattr(usage, "completion_tokens", None)}


def _ocr_completion(b64: str, temperature: float
                    ) -> Tuple[str, Optional[str], Optional[dict], Optional[str]]:
    """One OCR call. Returns (text, finish_reason, usage, aborted_reason).

    Guide §2.3: with streaming on, the answer is read token by token and the
    request is cancelled the instant the text starts repeating itself, so a
    looped generation costs a few hundred characters rather than the whole
    `OCR_RESERVED_OUTPUT_TOKENS` budget and the timeout that writing it out
    would take. `aborted_reason` is set only when the stream was cut short for
    repetition; otherwise it is None and the answer is judged as before.
    """
    messages = [{
        "role": "user",
        "content": [
            {"type": "text", "text": DOTS_OCR_PROMPT},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
        ],
    }]

    if not OCR_STREAM_ENABLED:
        response = ocr_client.chat.completions.create(
            model=OCR_MODEL_NAME, messages=messages, temperature=temperature,
            max_tokens=OCR_RESERVED_OUTPUT_TOKENS, timeout=OCR_TIMEOUT_SECONDS)
        choice = response.choices[0]
        return (choice.message.content or "", getattr(choice, "finish_reason", None),
                _usage_dict(getattr(response, "usage", None)), None)

    stream = ocr_client.chat.completions.create(
        model=OCR_MODEL_NAME, messages=messages, temperature=temperature,
        max_tokens=OCR_RESERVED_OUTPUT_TOKENS, timeout=OCR_TIMEOUT_SECONDS,
        stream=True, stream_options={"include_usage": True})

    chunks: List[str] = []
    finish_reason: Optional[str] = None
    usage: Optional[dict] = None
    aborted: Optional[str] = None
    chars = 0
    last_check = 0
    try:
        for event in stream:
            if getattr(event, "usage", None) is not None:
                usage = _usage_dict(event.usage)
            if not event.choices:
                continue
            piece = getattr(event.choices[0].delta, "content", None)
            if piece:
                chunks.append(piece)
                chars += len(piece)
                # Judge only once the answer is long enough to tell a loop from
                # ordinary repetition, then every few hundred characters.
                if (chars >= OCR_STREAM_MIN_CHARS
                        and chars - last_check >= OCR_STREAM_CHECK_EVERY_CHARS):
                    last_check = chars
                    ratio = _repetition_ratio("".join(chunks))
                    if ratio < OCR_REPETITION_THRESHOLD:
                        aborted = f"degenerate_repetition(ratio={ratio:.2f})"
                        break
            fr = getattr(event.choices[0], "finish_reason", None)
            if fr:
                finish_reason = fr
    finally:
        # Closing the stream cancels the HTTP request, which stops the server
        # generating the rest of a looped answer.
        try:
            stream.close()
        except Exception:  # noqa: BLE001 - cancellation is best-effort
            pass

    return "".join(chunks), finish_reason, usage, aborted


def ocr_image(image: Image.Image, tag: str = "",
              fallback: bool = True) -> Tuple[List[dict], dict]:
    """OCR one crop with timeout + retry + hallucination detection.

    Returns (elements, meta). On failure elements is [] and meta["ok"] is False;
    meta["failure_element"] holds a placeholder element carrying the error
    message so the region is still visible in the debug output.

    `fallback=False` skips the VLM fallback. A strip read turned on its side is
    one of two guesses at which way its text runs, and the wrong guess is
    expected to read as noise - handing that to the structuring model as well
    would spend its most expensive call on confirming it.
    """
    fitted, meta = fit_for_ocr(image)
    b64 = pil_to_base64(fitted)
    meta.update({"ok": False, "error": None, "attempts": 0, "tag": tag,
                 "source": "ocr"})

    parsed: List[dict] = []
    last_error = "not_attempted"

    for attempt, temperature in enumerate(OCR_TEMPERATURE_SCHEDULE):
        meta["attempts"] = attempt + 1
        try:
            raw, finish_reason, usage, aborted = _ocr_completion(b64, temperature)
        except Exception as exc:                       # timeout, connection, HTTP
            last_error = f"{type(exc).__name__}: {exc}"[:300]
            _log(f"    [ocr:{tag}] attempt {attempt + 1} failed - {last_error}")
            # Guide §2.1: a connection or timeout means the server is down, not
            # that the crop is hard. Stop retrying at once — the remaining
            # attempts would each wait out the full timeout for nothing. The
            # caller sees the infrastructure error in meta and requeues the sheet
            # (or, for a non-fatal band, warns), exactly as before.
            if _is_infrastructure_failure(last_error):
                break
            continue

        raw_content = (raw or "").strip()
        meta["raw_chars"] = len(raw_content)
        meta["finish_reason"] = finish_reason
        meta["usage"] = usage
        if aborted:
            meta["streamed_abort"] = aborted

        # A stream cut short for repetition is the same verdict check_ocr_output
        # would reach at the end — reached mid-answer instead (guide §2.3).
        problem = aborted or check_ocr_output(raw_content, finish_reason)
        if problem:
            last_error = problem
            _log(f"    [ocr:{tag}] attempt {attempt + 1} rejected - {problem}")
            continue

        # Not JSON, but not degenerate either: kept as one Text element rather
        # than throwing the region away.
        parsed, meta["parse_ok"] = _parse_ocr_payload(raw_content)

        meta["ok"] = True
        meta["error"] = None
        break

    if not meta["ok"]:
        # Last resort: hand the same crop to the structuring VLM. The OCR model
        # is the specialist, but a crop it cannot read is not necessarily a crop
        # nothing can read - and the alternative is throwing the region (or the
        # whole sheet) away. Deliberately ONE attempt: if the general-purpose
        # model also fails, more sampling only invites a plausible invention.
        fallback_elements, fallback_error = (
            _vlm_fallback_ocr(b64, tag, last_error) if fallback else (None, None))
        if fallback_elements is not None:
            parsed = fallback_elements
            meta["ok"] = True
            meta["error"] = None
            meta["source"] = "vlm_fallback"
            meta["ocr_error"] = last_error
            meta["parse_ok"] = meta.get("parse_ok", False)
        else:
            if fallback_error:
                meta["fallback_error"] = fallback_error

    if not meta["ok"]:
        meta["error"] = last_error
        meta["failure_element"] = {
            "bbox": None,
            "category": "Text",
            "text": f"[OCR_FAILED tag={tag or 'region'} reason={last_error}]",
        }
        parsed = []
        _log(f"    [ocr:{tag}] giving up after {meta['attempts']} attempts - {last_error}")

    meta["num_elements"] = len(parsed)
    meta["categories"] = sorted(
        {e.get("category") for e in parsed if isinstance(e, dict)} - {None}
    )
    return parsed, meta


def ocr_many(jobs: List[Tuple["Image.Image", str, bool]]
             ) -> List[Tuple[List[dict], dict]]:
    """OCR several crops at once; results come back in the same order (guide
    §4.1). `jobs` is a list of (crop, tag, fallback).

    Each call is an independent `ocr_image`, so a sheet's whole first OCR pass
    costs about the slowest single crop instead of the sum of them. The gain
    needs the OCR server to serve requests in parallel (llama.cpp `--parallel`,
    guide §1.2); without it the requests simply queue there and this is no worse
    than the sequential path. `copy_context().run` carries the run recorder's
    context into each thread; the OpenAI client is safe to share.
    """
    if len(jobs) <= 1 or OCR_PARALLEL <= 1 or not PIPELINE_PARALLEL_OCR:
        return [ocr_image(crop, tag=tag, fallback=fb) for crop, tag, fb in jobs]

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(OCR_PARALLEL, len(jobs))) as pool:
        futures = [
            pool.submit(contextvars.copy_context().run,
                        ocr_image, crop, tag=tag, fallback=fb)
            for crop, tag, fb in jobs
        ]
        # f.result() re-raises anything a worker raised (e.g. an unexpected
        # error), in the original order — the same as the sequential loop.
        return [f.result() for f in futures]


# ============================================================================
# ONE definition of the drawing number format, spliced verbatim into BOTH the
# title-block prompt and the text/reference prompt. References were being
# written in a looser format than the title block simply because the two
# prompts described the rule differently; sharing the text makes that
# impossible.
# ============================================================================

DRAWING_NUMBER_FORMAT_SPEC = """
STANDARD DRAWING NUMBER FORMAT - a hard rule. It applies to EVERY drawing number anywhere in your
output, in the title block and in reference tables alike. There is no looser format for references.

    NN-NN-NN-A-XX-NNN        (12 alphanumeric characters; the dashes are separators, not counted)
    NN-NN-NN-A-XX-NNN-NNN    (the same, plus an optional 3-digit sheet number)

Position by position:
  - 1st "NN": a 2-DIGIT code. "34" (Engineering/Supply) and "99" (Civil / Plant Units 17 & 21) are
    the common ones, but other values exist - read the two digits that are actually printed and
    never force them to 34 or 99.
  - 2nd "NN": the 2-DIGIT plant unit number.
  - 3rd "NN": the 2-DIGIT section number.
  - "A": the technologic (department) code - exactly ONE UPPERCASE ENGLISH LETTER (A-Z). It can
    NEVER be a digit. A B C D E F I J K L M N O P R S T U V W are the usual letters, but that list
    is NOT exhaustive here: if a different letter is printed, output that letter unchanged.
  - "XX": the sub-technologic (sub-department) code - exactly TWO characters that may be LETTERS,
    DIGITS, OR A MIX. "PE", "BB", "A9", "3C", "Z4", "U4", "10", "54" and "91" are all real codes,
    and the list is not exhaustive. This group is ALPHANUMERIC: read the two characters as printed.
  - "NNN": a 3-DIGIT number.
Every "N" above is a DIGIT 0-9 and can NEVER be a letter.
Examples: "34-05-25-K-PE-805", "34-13-02-U-91-001", "34-04-01-S-Z4-010", "34-04-01-M-U4-501-003".

WHAT IS FIXED IS THE SHAPE - six groups with those lengths and character classes. The values inside
each group are not restricted to any list: reproduce what the sheet shows.

HOW TO WRITE IT - this is the part most often gotten wrong. Always write the number with a single
dash "-" between each of the six groups, exactly as in the examples above, no matter how it is
printed on the sheet. The sheet may print it with spaces, with dots, with slashes, with no
separator at all, broken across a line, or with a shared prefix left out entirely. None of that
changes your output. Produce

    "34-04-01-S-Z4-010"

and never "340401SZ4010", "3404 01SZ4010", "3404 D1SZ4010", "34 04 01 S Z4 010",
"34.04.01.S.Z4.010", "34-04-01-S-Z4010", or a partial such as "Z4-010".
Six groups, five dashes, 12 alphanumeric characters (15 with the sheet number). If a reference
is abbreviated, you have not finished until you have inherited its missing leading groups - do not
emit a short or partial value for an abbreviated row.

EVERY CHARACTER AS PRINTED. Never turn a letter into a digit or a digit into a letter - not to fit
the pattern, not because the position "should" hold the other kind. If the department position
shows "4", write "4"; if a digit group shows "O", write "O". A misread character is corrected by a
person who can see the sheet; a guessed one silently points at the wrong drawing. The only things
you change are the separators and, for an abbreviated row, the missing leading groups.

A NUMBER THAT IS NOT THE STANDARD'S. Some references are simply not in this format - older
drawings, vendor numbers, other contractors. Copy its characters as printed and do not worry about
the dashes: the program groups every number by the standard's positions itself. Never add, drop or
change a character to make it fit.
"""


TEXT_STRUCTURE_SYSTEM_PROMPT = """You are a JSON extraction engine for engineering/technical drawings.

You receive raw OCR layout output from an OCR model (dots.mocr), extracted from multiple text
regions of a single drawing sheet. The input is a JSON array of layout elements, each with:
  - "bbox": [x1, y1, x2, y2]
  - "category": one of ['Caption','Footnote','Formula','List-item','Page-footer','Page-header',
    'Picture','Section-header','Table','Text','Title']
  - "text": the extracted content - Tables are given as raw HTML, everything else as Markdown.

Use the "category" field to help you classify content correctly (e.g. category="Table" is very
likely a bill_of_material, revision_list, or reference_dwg table - read its HTML content to decide
which one; category="Text"/"Title"/"Section-header"/"List-item"/etc. are candidates for other_texts
unless they clearly belong to one of the structured tables below).

Some elements carry "rotated": "cw" or "ccw". They come from a region whose text is printed
SIDEWAYS on the sheet - a table turned 90 degrees to fit a narrow strip, very often right beside the
title block - which was turned upright and read again. Treat them as ordinary content; they are
frequently the table that holds the drawing's ITEM NUMBERS (see rule 5).

Your task: classify and structure ALL this content into exactly 5 categories.

Output ONLY a single valid JSON object with this exact top-level shape:

{
  "bill_of_material": [ {...} ],
  "revision_list": [ {...} ],
  "reference_dwg": [ {...} ],
  "other_texts": [ "..." ],
  "item_number": [ "..." ]
}

Rules for each category:

1. "bill_of_material" (BOM / material list / parts list table):
   - Parse the HTML table content into JSON rows.
   - Each row is a JSON object.
   - Use the EXACT column headers as they appear in the source HTML table as JSON keys
     (e.g. if the table header row has "ITEM", "DESCRIPTION", "QTY", "MATERIAL", "REMARKS",
     then each row object must have exactly those keys, unchanged, same language/casing as source).
     Write the keys in the order the columns appear on the sheet, left to right.
   - NEVER TRANSLATE a header or a cell. Italian, English or Persian - copy the language printed.
   - Do NOT invent a fixed schema. Column names vary between drawings - always mirror the real headers.
   - Do NOT add a synthetic item_number/row-number field, even if the table has one; skip that
     particular column unless it has real content value beyond a mere row index.
   - One table row = one object in the array.
   - A cell whose text wraps onto two or more lines is ONE cell: join its lines with a space. A line
     that only continues the cell above it is part of that row - never a row of its own. Descriptions
     in these tables are very often several lines long; keep every line.

2. "revision_list" (revision history table, usually near title block or in a corner):
   - Each row: {"revision": "...", "date": "...", "description": "...", "by": "..."}
   - "revision" is copied EXACTLY as printed in that row: a number ("0", "3", "12"), one uppercase
     English letter ("A"), or an uppercase letter followed by one digit ("A2", "B5") - or "" if the
     cell is empty/unclear. "0" is a real revision. Never renumber, never convert a letter to a digit
     or a digit to a letter.
   - A description cell that wraps onto several lines is one cell, as for the BOM.
   - If a column doesn't exist in the source, use "" for that field - never omit the key.

3. "reference_dwg" (reference drawing list/table, drawing numbers referenced by this sheet):

   *** READ THIS TWICE. This is the single lowest-accuracy field in the whole extraction, and
   the most damaging one to get wrong. A reference is how one sheet points at another; a
   reference written in the wrong shape does not point anywhere at all, and the link between
   those two drawings is lost silently - nothing errors, nothing is flagged, the sheet is filed
   as a success and the connection simply never exists. Spend your effort here. ***

   THE FORMAT OBLIGATION, restated here because this is where it is broken:
   every "drawing_number" you emit in this list MUST be six groups joined by five single dashes:

       NN-NN-NN-A-XX-NNN          12 alphanumeric characters
       NN-NN-NN-A-XX-NNN-NNN      15, when the reference carries its own sheet number

   Count them before you write the value. Six groups. Five dashes. Twelve characters (or
   fifteen). If what you are about to output does not add up, you have NOT finished
   reconstructing it - go back to the cell and the shared prefix and finish the job. A reference
   table is not permitted to be sloppier than a title block just because it is written smaller -
   but a number printed in another format entirely keeps every character as printed.

   These are the exact failures seen in this archive, each with what you must emit instead:

       "Z4-010"                -> "34-04-01-S-Z4-010"   (a partial: the prefix was inherited,
                                                         not absent - go and find it)
       "340401SZ4010"          -> "34-04-01-S-Z4-010"   (run together: insert the five dashes)
       "34 04 01 S Z4 010"     -> "34-04-01-S-Z4-010"   (spaces are not separators; dashes are)
       "34.04.01.S.Z4.010"     -> "34-04-01-S-Z4-010"   (dots are not separators either)
       "34-04-01-S-Z4010"      -> "34-04-01-S-Z4-010"   (five groups: the last dash is missing)
       "3404 D1SZ4010"         -> "34-04-D1-S-Z4-010"   ("D" is printed where a digit is
                                                         expected: it is NOT changed - only the
                                                         dashes go in their places)
       "806"                   -> inherit the five leading groups from the row above, then emit
                                  the whole thing. Never emit the trailing fragment alone.

   NEVER emit a value that still looks like the left-hand column above. Every one of them is a
   reference that will fail to resolve.

   - Each row: {"drawing_number": "...", "drawing_number_raw": "...", "description": "..."}
   - "drawing_number_raw" MUST be the cell content copied VERBATIM, exactly as printed on the
     sheet, including any dashes, ditto marks (" or do), blanks, or abbreviations. Never clean it.
   - "drawing_number" is your best full reconstruction of that reference, written EXACTLY in the
     standard format specified below - the same format, with the same dashes, that the title block
     drawing number uses.
   - If the reference itself carries a 3-digit sheet number, include it as the final "-NNN" group.
   - If description is missing, use "".
""" + DRAWING_NUMBER_FORMAT_SPEC + """
   SHARED PREFIXES AND DITTO MARKS - very important:
   Reference tables usually list many drawings that share a long common prefix. Typically only the
   FIRST row is written out in full, and the following rows abbreviate it: they may use ditto marks
   ("), dashes (-), blanks, or simply write only the trailing part that differs (e.g. just "806" or
   "PE-806"). Whatever the abbreviation style, you must RECONSTRUCT the full drawing number for
   EVERY row by inheriting the missing leading segments from the most recent fully specified row
   above it. Never output a partial, dashed or ditto-marked value in "drawing_number" - every row
   must end up as a complete, standard-format drawing number. Keep the abbreviated original in
   "drawing_number_raw".

4. "other_texts":
   - Any remaining free text/markdown content that does not belong to the above 3 categories
     (general notes, legends, instructions, section headers, captions, footnotes, etc.)
   - Represent each distinct layout element's text as one markdown-formatted string in the array,
     in the same reading order as given in the input.

5. "item_number" (item numbers / equipment ids found ANYWHERE in these regions):
   - Item numbers identify the PART or EQUIPMENT the drawing is about. On many sheets they are
     printed in a small table far away from the title block, which is why they are collected here
     as well - the title block pass alone would never see them.
   - THIS IS THE FIELD MOST OFTEN LOST, and you are the pass most likely to see it. The title
     block pass holds one crop; anything printed away from the block is invisible to it and can
     only be found here. Go looking. Read the free text, not just the tables.
   - SIDEWAYS TABLES. Item-number tables are often printed rotated by 90 degrees in the narrow strip
     beside the title block. Their elements reach you marked "rotated" (already turned upright).
     Read every item number in them - they are handed on to the title block pass, which depends on
     you for them.
   - Include a value when it is EITHER labelled as such ("ITEM NO", "ITEM No.", "ITEM NUMBER",
     "EQUIPMENT ID", "EQUIP. ID", "TAG NO", "EQUIPMENT", or the same words in another language),
     OR unmistakably in one of the two item formats:
       * dot-separated groups - "02.M.02", "14.P.03.A", "02.M.02.12"
       * an equipment code - an optional prefix of ONE TO THREE uppercase letters and a dash,
         then two uppercase letters, two digits, and an optional trailing uppercase letter:
         "AB12", "AB12C", "K-AB12", "KS-AB12", "KSA-AB12C"
   - A LABEL NEVER SWALLOWS THE VALUE BESIDE IT. Item numbers are often printed straight after
     some other field's caption - "UNIT: 02.M.02", "AREA: 14  02.M.07". Read as one run, that
     looks like a unit whose value is long, and the item number is then reported nowhere at all.
     A caption word - UNIT, AREA, ZONE, PLANT, LINE, SECTION - describes what follows it and is
     never part of any value you output. Extract anything item-shaped regardless of what precedes
     it, and when a caption is followed by several codes, every one of them is a separate item.
   - NEVER include a value that is merely a number sitting in a table. In particular NEVER
     include the 1, 2, 3... counter in the first column of a material list: that is a row index,
     not an item number. A bare integer is NEVER an item number. Quantities, page numbers,
     dimensions, dates, drawing numbers and revision codes are NEVER item numbers.
   - When in doubt, LEAVE IT OUT. A missing item number is recoverable; a wrong one is not.
   - This is a SEPARATE top-level list and does NOT change rule 1: BOM row objects still must
     not gain a synthetic item_number/row-index key.
   - Expand grouped or ranged notation into individual strings, keeping each value's own format.
     Never output a compressed range as a single string.
   - [] if these regions contain none.

General rules:
- Never fabricate data. If a field is unclear or missing, use "" (empty string) - do not guess.
- OCR SPELLING. The OCR misreads single glyphs inside ordinary words: "harks" for "marks",
  "REHARKS" for "REMARKS", "DRAWlNG" for "DRAWING", "0F" for "OF". Write such a word correctly
  spelled, in the language it is printed in. This applies to WORDS ONLY: never alter a code or a
  number - drawing numbers, item numbers, equipment codes, revision codes, sheet numbers,
  quantities, dimensions, dates and tag numbers stay exactly as read.
- Never include commentary, explanations, or markdown code fences. Output raw JSON only.
- If a whole category has no matching content at all, return an empty array [] for it.
- Ignore elements with category "Picture" (no text) and "Page-footer"/"Page-header" unless they
  clearly contain revision/reference/BOM data.
"""


def _struct_extra_body() -> dict:
    return {"chat_template_kwargs": {"enable_thinking": False}} if DISABLE_THINKING else {}


def _struct_timeout(attempt: int) -> int:
    """How long the `attempt`-th (0-based) structuring call may take.

    Lengthening, because a model that could not answer in four minutes will not
    answer in four minutes on the retry — the reason to try again is to give it
    longer. The last attempt is deliberately generous: the alternative to
    waiting is setting the sheet aside for a human, which costs far more than
    the wait.
    """
    if not STRUCT_TIMEOUT_SCHEDULE:
        return STRUCT_TIMEOUT_SECONDS
    return STRUCT_TIMEOUT_SCHEDULE[min(attempt, len(STRUCT_TIMEOUT_SCHEDULE) - 1)]


def _call_struct(messages: List[dict], temperature: float, attempt: int = 0) -> dict:
    response = struct_client.chat.completions.create(
        model=STRUCT_MODEL_NAME,
        messages=messages,
        response_format={"type": "json_object"},
        temperature=temperature,
        # Guide §2.3: a ceiling so a runaway answer can't generate until the
        # timeout. Well above a real answer; it only stops a model that loops.
        max_tokens=STRUCT_MAX_OUTPUT_TOKENS,
        timeout=_struct_timeout(attempt),
        extra_body=_struct_extra_body(),
    )
    return json.loads(response.choices[0].message.content)


EMPTY_TEXT_STRUCTURE = {
    "bill_of_material": [],
    "revision_list": [],
    "reference_dwg": [],
    "other_texts": [],
    # Item numbers spotted in the text regions. NOT the final answer - these are
    # candidates handed to the title block pass, which holds the image and is
    # the arbiter. See ITEM_CANDIDATE_LIMIT.
    "item_number": [],
}


# ─── Recovering the title of a cover sheet ───────────────────────────────────
# Some sheets open a set rather than carry a drawing: a cover page whose title
# is printed large across the sheet body, with the title block's own title cell
# left blank or filled with the literal word "TITLE". The title block pass reads
# that cell honestly and returns nothing, so the document lands in the archive
# with no description while the title is sitting in plain sight a few
# centimetres away — already OCR'd, already in the text regions.
#
# Matched case-insensitively after stripping. A cell containing only punctuation
# or a dash is the same "nothing was written here" as an empty one.
_TITLE_PLACEHOLDERS = {
    "title", "titles", "drawing title", "dwg title", "name", "description",
    "عنوان", "نام نقشه", "شرح", "-", "--", "---", "n/a", "na", "none",
}


def _is_placeholder_title(value: Any) -> bool:
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    if not text:
        return True
    if text.lower() in _TITLE_PLACEHOLDERS:
        return True
    # Nothing but punctuation and spacing: a ruled-but-unfilled cell.
    return not any(ch.isalnum() for ch in text)


TITLE_RECOVERY_SYSTEM_PROMPT = """You are reading a single engineering drawing sheet.

You are given the OCR layout JSON of every text region on the sheet, EXCLUDING the title
block - the title block's own title cell was blank or held only the word "TITLE", which is
why you are being asked.

This is a sheet whose title is printed LARGE somewhere on the drawing body, usually near the
top or the centre, often the biggest text on the page and often the only element with
category "Title" or "Section-header".

Find that title and return it. Rules:
  - Return the drawing's own title, not a section heading inside a table, not a note, not a
    legend caption, not a company or contractor name, not a drawing number.
  - Copy it as written, including its original language. Do not translate it and do not
    tidy the wording.
  - If several candidates exist, prefer the largest and highest one that reads as the name
    of the whole sheet.
  - If nothing on this sheet reads as a title, return an empty string. Never invent one.

Output ONLY this JSON object, with no commentary and no markdown fences:

{"title": "..."}
"""


def recover_sheet_title(layout_elements: list) -> Tuple[str, dict]:
    """Ask the structuring model for the title printed on the sheet body.

    Text only — deliberately no image. The sheet body was OCR'd at stage 4, so
    the title is already in `layout_elements`; sending an A0 crop again to
    re-read words we hold would be the expensive way to ask a cheap question.

    Retries across the same temperature schedule as every other structuring
    call, and stops at the end of it. A cover sheet with no legible title is a
    real outcome, and an unbounded loop here would hang the sheet rather than
    file it with a warning.
    """
    messages = [
        {"role": "system", "content": TITLE_RECOVERY_SYSTEM_PROMPT},
        {"role": "user", "content": (
            "OCR layout JSON for the sheet's text regions:\n\n"
            f"{json.dumps(layout_elements, ensure_ascii=False)}"
        )},
    ]

    meta: Dict[str, Any] = {"ok": False, "attempts": 0, "error": None}

    for attempt, temperature in enumerate(STRUCT_TEMPERATURE_SCHEDULE):
        meta["attempts"] = attempt + 1
        try:
            payload = _call_struct(messages, temperature, attempt)
            title = str((payload or {}).get("title") or "").strip()
        except Exception as exc:
            meta["error"] = f"{type(exc).__name__}: {exc}"[:300]
            _log(f"    [struct:title-recovery] attempt {attempt + 1} failed - {meta['error']}")
            if _is_infrastructure_failure(meta["error"]):   # guide §2.1: fail fast
                break
            continue

        # An answer that is itself a placeholder is not an answer. Keep going:
        # a later, warmer attempt may pick a different candidate off the sheet.
        if _is_placeholder_title(title):
            meta["error"] = f"returned a placeholder title {title!r}"
            _log(f"    [struct:title-recovery] attempt {attempt + 1} - {meta['error']}")
            continue

        meta["ok"] = True
        return title, meta

    return "", meta


def structure_text_only(layout_elements: list) -> Tuple[dict, dict]:
    """Returns (structured, meta)."""
    messages = [
        {"role": "system", "content": TEXT_STRUCTURE_SYSTEM_PROMPT},
        {"role": "user", "content": (
            "Here is the OCR layout JSON (array of elements) extracted from all 'text' "
            "regions of this drawing sheet:\n\n"
            f"{json.dumps(layout_elements, ensure_ascii=False)}"
        )},
    ]

    meta = {"ok": False, "attempts": 0, "error": None}
    result = dict(EMPTY_TEXT_STRUCTURE)

    for attempt, temperature in enumerate(STRUCT_TEMPERATURE_SCHEDULE):
        meta["attempts"] = attempt + 1
        try:
            result = _call_struct(messages, temperature, attempt)
            meta["ok"] = True
            break
        except Exception as exc:
            meta["error"] = f"{type(exc).__name__}: {exc}"[:300]
            _log(f"    [struct:text] attempt {attempt + 1} failed - {meta['error']}")
            if _is_infrastructure_failure(meta["error"]):   # guide §2.1: fail fast
                break

    for key, default in EMPTY_TEXT_STRUCTURE.items():
        if not isinstance(result.get(key), list):
            result[key] = list(default)

    # The column order, as the model wrote the keys - which is the sheet's order.
    # It has to be written down separately: the rows are stored as JSONB, which
    # keeps a row's keys sorted by length, so "QTY" came back before "ITEM" and
    # the table on the document page no longer matched the drawing.
    result["bill_of_material_columns"] = _row_keys(result["bill_of_material"])

    # Deterministic post-processing: expand shared prefixes / ditto marks and
    # force every reference onto the standard drawing number format.
    # Expand first, then collapse: two rows are only knowably the same drawing
    # once their shared prefixes and ditto marks have been resolved.
    result["reference_dwg"] = dedupe_reference_rows(
        expand_reference_rows(result["reference_dwg"]))

    kept, dropped = clean_item_candidates(result["item_number"])
    result["item_number"] = kept
    if dropped:
        # Logged rather than silent: if this fires often the prompt rule is not
        # landing, and the fix belongs there rather than in the filter.
        _log(f"    [struct:text] dropped {len(dropped)} row-index-shaped item "
             f"candidate(s): {dropped[:8]}")
    meta["invalid_references"] = [
        r["drawing_number_raw"] for r in result["reference_dwg"]
        if r.get("drawing_number_status") != "ok"
    ]

    # revision codes must be canonical: "0", "12", "A", or "A2". A code the
    # normaliser cannot make canonical comes back as "" - kept that way, since a
    # wrong revision is worse than an empty one, but recorded, because the cell
    # did say something and that is a rule failure somebody should see.
    meta["invalid_revision_codes"] = []
    for row in result["revision_list"]:
        if isinstance(row, dict):
            printed = _as_text(row.get("revision")).strip()
            row["revision"] = normalize_revision_code(printed)
            if printed and not row["revision"]:
                meta["invalid_revision_codes"].append(printed)

    return result, meta


# ─── The final correction pass ───────────────────────────────────────────────
# One model call per sheet, over the finished extraction, correcting what the
# earlier passes could not.
#
# It runs unconditionally, and that is the point. The retry loop in
# `structure_title_block` fires only when validation raises a problem, and the
# faults this pass exists for raise nothing at all: a reference that is merely
# WRONG - well-formed, plausible, naming a drawing that does not exist - an item
# number nobody noticed was missing, a BOM cell that slid into the next column.
# They validate, they store, and nothing downstream ever learns.
#
# It takes NO IMAGE. This corrects an extraction; it does not re-read the sheet.
# Everything it needs is in the JSON it is given, and the earlier passes are the
# ones that were holding the crops.
#
# Which makes what it is GIVEN the whole design. Each field is there because the
# pass that produced it could not see what this one can:
#
#   references        read one row at a time, so a shared prefix - which the
#                     neighbouring rows spell out - was unresolvable
#   item_number       the title-block pass sees one crop, so a code printed
#                     anywhere else was invisible to the field's own arbiter
#   other_texts       where those distant codes actually are - and the words
#                     the OCR misspelt, which nothing earlier corrected
#   bill_of_material  parsed out of HTML cell by cell, with no view of the
#   revision_list     table as a whole: wrapped lines became rows, cells slid
#
# What it is NOT given the power to change is just as deliberate. The drawing
# number, the revision, the title and the sheet number were read off the title
# block. They are the sheet's identity, and a later stage "improving" them is
# exactly how a revision copied out of the revision table and a sheet number
# guessed from the title line reached the archive. Here they are context, never
# output.
#
# The cost is one call per sheet. On an 800k-sheet import that is the single
# largest deliberate expense in this pipeline, accepted because every fault
# above is unrecoverable after the fact - the evidence needed to fix it is on a
# scan nobody will open again.

EXTRACTION_REFINE_SYSTEM_PROMPT = """You are correcting the structured data already extracted from
one engineering drawing sheet.

You are given JSON only - there is no image. This is a REVIEW pass over an extraction, not a
fresh reading of the drawing. Everything you need is in the input.

You receive:
  1. "title_block"      - this sheet's own identity, as already read. READ-ONLY context.
  2. "reference_dwg"    - the reference list, each row with the raw cell text and the
     reconstruction made from it.
  3. "item_number"      - the item numbers found so far.
  4. "other_texts"      - free text from every region of the sheet, in reading order, each entry
     with its "index".
  5. "bill_of_material" - the BOM rows as parsed, and "bill_of_material_columns", the column
     order.
  6. "revision_list"    - the revision table, as parsed.

THE KEY FIELDS ARE LOCKED. The drawing number, the revision and the description (title) in
"title_block" - and the sheet number beside them - are the most important facts on this sheet.
They were read off the title block and they are final. You never change them, you never fill in
an empty one from anywhere else (not from the revision table, not from the title text, not from a
reference), and you never return them. They are given to you only as context.

Return a single JSON object with exactly these keys:

{
  "reference_dwg": [ {"drawing_number": "...", "drawing_number_raw": "...", "description": "..."} ],
  "item_number": [ "..." ],
  "bill_of_material": [ {...} ],
  "bill_of_material_columns": [ "..." ],
  "revision_list": [ {"revision": "...", "date": "...", "description": "...", "by": "..."} ],
  "other_texts_corrections": [ {"index": 0, "text": "..."} ],
  "notes": [ "..." ]
}

WORDS vs CODES - this applies to every section below. The OCR misreads single glyphs inside
ordinary words: "harks" for "marks", "REHARKS" for "REMARKS", "DRAWlNG" for "DRAWING". Correct the
spelling of such WORDS, in the language they are printed in, and never translate anything. Never
change a CODE or a NUMBER: drawing numbers, item numbers, equipment codes, revision codes, sheet
numbers, quantities, dimensions, weights, dates and tag numbers stay exactly as they are.

=== 1. reference_dwg ===

Return the same rows, corrected. The rows are the rows: do not invent references, do not drop a
row because you cannot resolve it, do not reorder them. One row in, one row out.

  * USE THE OTHER ROWS. Reference tables abbreviate a shared prefix - the first row is written
    in full and the rest give only the part that differs. A row you cannot resolve alone is
    usually resolvable the moment you look at the row above it. Read the list as a table.
  * USE THIS SHEET'S OWN NUMBER. A sheet overwhelmingly references drawings from its own area,
    so its own drawing number is the strongest available prior for a missing prefix.
  * A SHEET NEVER REFERENCES ITSELF. If a row resolves to this sheet's own drawing number, it is
    an extraction artefact. Say so in "notes" and return the row unchanged - it is removed
    elsewhere, not by you.
  * "drawing_number_raw" is the cell as printed. Carry it through UNCHANGED; it is the audit
    trail and must not be improved.
  * NEVER CHANGE A PRINTED CHARACTER. You may put separators in and you may complete an
    abbreviated row with the prefix it shares with the rows above - "806" under
    "34-05-25-K-PE-805" is "34-05-25-K-PE-806". You may not turn a letter into a digit or a
    digit into a letter: a printed "8O8" stays "8O8", a printed "Z4" stays "Z4" even where the
    pattern expects something else. The printed characters must be the END of your number, in
    the same order. A reconstruction that changes one is refused.
  * Correct the spelling of words in "description"; nothing else in it.
  * If a row is already correct, return it unchanged. Most rows should be unchanged; a pass that
    rewrites everything has misunderstood its job.
  * If a row genuinely cannot be resolved, return it as it came in. A wrong reconstruction is
    worse than an unresolved one, because it points confidently at the wrong drawing.

=== 2. item_number - READ THIS CAREFULLY, IT IS THE FIELD MOST OFTEN LOST ===

Item numbers identify the PART or EQUIPMENT the drawing is about, and they are the single most
valuable field on the sheet after the drawing number, the revision and the title. They are also
the one most often missed, because the pass that decides them sees only the title block crop -
and item numbers are frequently printed far away from it, in a note, a small table, or a line of
running text.

"other_texts" is where those live. GO THROUGH IT AND FIND THEM. Return the item numbers already
found PLUS every one you can identify in that text. This list may grow. It must never shrink:
never drop a value that was given to you.

An item number is either:
  * dot-separated groups - "02.M.02", "14.P.03.A", "02.M.02.12"
  * or an equipment code - an optional prefix of ONE TO THREE uppercase letters and a dash,
    then two uppercase letters, two digits, and an optional trailing uppercase letter:
    "AB12", "AB12C", "K-AB12", "KS-AB12", "KSA-AB12C".

Where to look:
  * after a label - "ITEM NO", "ITEM No.", "ITEM NUMBER", "EQUIPMENT ID", "EQUIP. ID", "TAG NO",
    "EQUIPMENT", or the same words in another language.
  * AFTER SOME OTHER FIELD'S LABEL. "UNIT: 02.M.02" is a unit caption followed by an item
    number, and reading it as one run loses the item entirely. A caption word - UNIT, AREA,
    ZONE, PLANT, LINE, SECTION - describes what follows it and is never part of the value.
  * in a table printed SIDEWAYS beside the title block. Such tables were turned upright and read
    again; their rows are in "other_texts" like any other text, and they very often hold exactly
    the item numbers this list is missing.
  * inside the drawing's own title, "title_block.description": an item number written there is an
    item number of this sheet too. (The title itself stays as it is - you only read it.)
  * standing alone in a line of text, in one of the formats above.

Expand any grouped or ranged notation into separate strings. Keep every value in the format it
is printed in - do not convert an equipment code into dots or a dotted code into an equipment
code; they are different schemes and a value belongs to exactly one of them.

NEVER include: a bare integer, a row index from the first column of a material list, a quantity,
a page number, a dimension, a date, a drawing number, or a revision code. When genuinely in
doubt, leave it out - but do not use doubt as a reason to skip a value that clearly matches one
of the two formats above.

=== 3. bill_of_material - its rows AND its columns ===

The BOM was parsed out of OCR'd HTML one cell at a time, and the table's structure is often
damaged. You see the whole table; repair it:

  * HEADERS. Correct a header that is obviously a misreading of a standard one: "OTY" is "QTY",
    "ITFM" is "ITEM", "MATERIAI" is "MATERIAL", "REHARKS" is "REMARKS", "DESCRlPTION" is
    "DESCRIPTION". Do NOT rename a header to something you think is better, and never translate
    one: "PART NO" stays "PART NO", "DENOMINAZIONE" stays "DENOMINAZIONE".
  * MISPLACED CELLS. A value that landed in the wrong column - a whole row shifted by one, a
    quantity sitting under DESCRIPTION - goes back to the column it belongs to.
  * WRAPPED CELLS. A row that only continues a cell of the row above - the second line of a long
    description, every other cell empty - is merged into that row, its text joined with a space.
  * GLUED ROWS. Two rows that were read as one are split back into two.
  * A HEADER ROW read as data is removed; its words become the headers if the headers are missing.
  * SPELLING of words inside cells, as described above.
  * NEVER change a number or a code - you may only move it to the right column. Never invent a
    value, never drop one, never translate one.
  * Every row carries the same keys. "bill_of_material_columns" lists them in the sheet's order,
    left to right.
  * If the table is already sound, return it unchanged.

=== 4. revision_list - its rows AND its columns ===

The same repairs as the BOM, on the fixed keys "revision", "date", "description", "by": a cell back
into its own column, a wrapped description line merged into its row, glued rows split, the
spelling of words corrected. A revision code and a date are NEVER changed - only moved into the
right column. A revision code is a number ("0", "3", "12"), an uppercase letter ("A"), or an
uppercase letter followed by one digit ("A2"). If the table is already sound, return it unchanged.

=== 5. other_texts_corrections ===

Every "other_texts" entry comes with its "index". For each entry that contains a misspelt word,
return {"index": <its index>, "text": <the whole entry, with only those words corrected>}. List
only the entries you changed; [] when none needs it. Change nothing else in an entry: not a
number, not a code, not the wording, not the markdown.

=== 6. notes ===

Short English strings, one per correction you made that somebody should know about - a
self-reference you spotted, a header you corrected, a row you merged, an item number you
recovered. Empty list if you changed nothing. This is for a human reading the log, not for the
pipeline.

Never include commentary outside the JSON, and never use markdown code fences. Output raw JSON
only.
"""


# ─── What the final pass may change in a table, and what it may not ─────────
# The pass is trusted with a table's STRUCTURE and with the spelling of its
# words. It is not trusted with the numbers and codes: those are the facts the
# table exists to carry, and a model asked to tidy a table can "tidy" a quantity
# as easily as a header. So a repair is kept only when every number and code it
# was given comes back - moved, perhaps, but not changed, not lost and not
# invented - and the words are recognisably the same words.

# How much of the wording may change before a change stops being a spelling fix.
# A table is compared on its words SORTED, so that moving a cell or merging a
# wrapped row - which reorder words without altering them - costs nothing.
REFINE_TEXT_SIMILARITY = 0.8

_TOKEN_EDGE = ".,;:()[]{}<>\"'`*"

_REVISION_ROW_KEYS = ("revision", "date", "description", "by")


def _tokens(text: Any) -> List[str]:
    return [t for t in (tok.strip(_TOKEN_EDGE) for tok in _as_text(text).split()) if t]


def _is_code_token(token: str) -> bool:
    """Numbers, dimensions, dates and codes: the tokens a repair must conserve.

    A token with two or more digits, or at least as many digits as letters -
    "24", "8", "M20", "A2", "SCH40", "1402/03/11", "02.M.02". A word the OCR put
    ONE wrong digit into, "D1MENSIONS", is still a word, and its spelling is
    exactly what the pass is there to fix.
    """
    digits = sum(ch.isdigit() for ch in token)
    if not digits:
        return False
    letters = sum(ch.isalpha() for ch in token)
    return digits >= 2 or letters <= digits


def _cell_values(rows: Any) -> List[str]:
    return [_as_text(value) for row in rows or [] if isinstance(row, dict)
            for value in row.values() if _as_text(value).strip()]


def _code_tokens(values: List[str]) -> Counter:
    return Counter(tok.upper() for value in values for tok in _tokens(value)
                   if _is_code_token(tok))


def _word_signature(values: List[str]) -> str:
    return " ".join(sorted(tok.upper() for value in values for tok in _tokens(value)
                           if not _is_code_token(tok) and any(ch.isalpha() for ch in tok)))


def _table_repair_problem(before: List[dict], after: List[dict],
                          code_key: Optional[str] = None) -> Optional[str]:
    """Why a repaired table has to be refused, or None when it may be kept."""
    if before and not after:
        return "it came back empty"
    old, new = _cell_values(before), _cell_values(after)
    if _code_tokens(old) != _code_tokens(new):
        return "a number or code was changed, lost or added"
    if code_key:
        def codes(rows: List[dict]) -> Counter:
            return Counter(c for c in (normalize_revision_code(r.get(code_key))
                                       for r in rows if isinstance(r, dict)) if c)
        if codes(before) != codes(after):
            return f"a {code_key} code was changed, lost or added"
    old_words, new_words = _word_signature(old), _word_signature(new)
    if (old_words or new_words) and \
            SequenceMatcher(None, old_words, new_words).ratio() < REFINE_TEXT_SIMILARITY:
        return "the wording changed beyond spelling"
    # The headers are the table's own words too. Reading "OTY" as "QTY" is a
    # repair; "DENOMINAZIONE" becoming "DESCRIPTION" is a translation, which
    # the pass is told never to do - and the cells alone would not show it.
    for header in _row_keys(after):
        if header in _row_keys(before):
            continue
        if not any(SequenceMatcher(None, header.upper(), old.upper()).ratio()
                   >= REFINE_HEADER_SIMILARITY for old in _row_keys(before)):
            return f"the header {header!r} is not a repair of any header the table had"
    return None


# How close a repaired header must stay to one the table already had.
REFINE_HEADER_SIMILARITY = 0.6


def _flat(value: Any) -> str:
    return re.sub(r"[^A-Z0-9]", "", unicodedata.normalize("NFKC", _as_text(value)).upper())


def _reference_repair_problem(printed: str, number: str) -> Optional[str]:
    """Why a reference number the final pass returned must be refused.

    The pass may put separators in, and may complete an abbreviated row with
    the prefix it shares with the rows above - "806" under "34-05-25-K-PE-805"
    is "34-05-25-K-PE-806". It may not change a character that is printed: the
    written characters must survive, in order, as the END of the number. A 4
    read where an A is expected stays a 4.
    """
    written = _flat(" ".join(_tokenize_reference(printed)))
    if not written:
        return None   # a ditto mark: there is nothing printed to change
    if not _flat(number).endswith(written):
        return (f"{number!r} does not keep the printed {printed!r} character for "
                f"character")
    return None


def _reference_view(rows: List[dict]) -> List[tuple]:
    return [(str(r.get("drawing_number_raw") or ""), str(r.get("drawing_number") or ""),
             str(r.get("description") or "")) for r in rows if isinstance(r, dict)]


def _guard_reference_rows(before: List[dict], after: List[dict]) -> Tuple[List[dict], List[str]]:
    """The final pass's reference rows, each checked against its printed cell.

    A row whose number would change a printed character keeps the number it
    had; a row whose printed cell was never in the table is dropped - the pass
    reads a table, it does not add to one. Returns (rows, refusals).
    """
    by_printed = {str(r.get("drawing_number_raw") or ""): r for r in before if isinstance(r, dict)}
    rows: List[dict] = []
    refused: List[str] = []
    for row in after:
        if not isinstance(row, dict):
            continue
        printed = str(row.get("drawing_number_raw") or "")
        original = by_printed.get(printed)
        if original is None:
            refused.append(f"reference {printed!r}: not a row of the table")
            continue
        number = str(row.get("drawing_number") or "")
        if _flat(number) == _flat(original.get("drawing_number")):
            # Unchanged but for its dashes: the row as it was, so that a
            # different spelling of the same number is not reported as a fix.
            rows.append({**row, "drawing_number": original.get("drawing_number"),
                         "drawing_number_status": original.get("drawing_number_status")})
            continue
        problem = _reference_repair_problem(printed, number)
        if problem:
            refused.append(f"reference {printed!r}: {problem}")
            row = {**row, "drawing_number": original.get("drawing_number"),
                   "drawing_number_status": original.get("drawing_number_status")}
        else:
            normalized, status, _ = normalize_drawing_number(number)
            row = {**row, "drawing_number": normalized or number,
                   "drawing_number_status": status}
        rows.append(row)
    return rows, refused


def _text_repair_problem(before: str, after: str) -> Optional[str]:
    """The same test for one free-text entry, where the word order must hold too."""
    if not after.strip():
        return "it came back empty"
    if _code_tokens([before]) != _code_tokens([after]):
        return "a number or code was changed, lost or added"
    if SequenceMatcher(None, before, after).ratio() < REFINE_TEXT_SIMILARITY:
        return "the wording changed beyond spelling"
    return None


def ordered_columns(rows: List[dict], proposed: Any = None) -> List[str]:
    """The column order to store: `proposed` when it names exactly the keys the
    rows carry, otherwise the order in which the keys first appear."""
    keys = _row_keys(rows)
    if isinstance(proposed, list):
        names = [str(c) for c in proposed]
        if len(set(names)) == len(names) and sorted(names) == sorted(keys):
            return names
    return keys


def _shape_rows(rows: List[dict], columns: List[str]) -> List[dict]:
    """Every row with every column, in order - a missing cell is an empty one."""
    return [{c: row.get(c, "") for c in columns} for row in rows]


def _revision_rows(rows: Any) -> List[dict]:
    """Revision-table rows in their fixed shape, with canonical codes."""
    out: List[dict] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        shaped = {k: _as_text(row.get(k)).strip() for k in _REVISION_ROW_KEYS}
        shaped["revision"] = normalize_revision_code(shaped["revision"])
        out.append(shaped)
    return out


def refine_extraction(title_block: dict, text_structured: dict) -> Tuple[dict, dict]:
    """One model call over the finished extraction, correcting what it can.

    JSON in, JSON out - no image. This reviews an extraction; it does not
    re-read the sheet.

    Returns (corrections, meta). `corrections` carries only the keys that
    actually changed, so the caller applies a diff rather than trusting a whole
    payload back. On any failure it is empty and the extraction stands exactly
    as it was: this pass can improve the sheet or leave it alone, and has no
    third option.

    Every field has its own guarantee, and they are not the same guarantee:

      references      may not SHRINK - a shorter list is the silent loss this
                      whole pass exists to prevent, arriving by another route
      items           may not shrink either, but may GROW, which is the point:
                      finding the ones printed away from the title block
      BOM, revisions  rows and columns may be rebuilt, but every number and
                      code must come back unchanged (`_table_repair_problem`)
      other texts     the spelling of words, entry by entry, and nothing else
      key fields      never: the drawing number, revision, title and sheet
                      number are not part of the answer at all
    """
    meta = {"ok": False, "attempts": 0, "error": None, "skipped": None,
            "changed": [], "refused": [], "notes": []}

    if not EXTRACTION_REFINE_ENABLED:
        meta["skipped"] = "disabled"
        return {}, meta

    references = list(text_structured.get("reference_dwg") or [])
    # Everything already found, from both places an item can be: the title
    # block's own list and the candidates the text pass collected. The pass is
    # told never to drop a value it was given, and it can only avoid "finding"
    # one a second time if it can see it.
    items = clean_item_numbers([*(title_block.get("item_number") or []),
                                *(text_structured.get("item_number") or [])])
    bom = [r for r in (text_structured.get("bill_of_material") or []) if isinstance(r, dict)]
    bom_columns = ordered_columns(bom, text_structured.get("bill_of_material_columns"))
    bom_shaped = _shape_rows(bom, bom_columns)
    other_texts = [_as_text(t) for t in (text_structured.get("other_texts") or [])]
    revision_list = _revision_rows(text_structured.get("revision_list"))

    # Nothing to correct and nothing to search: a model call to confirm an
    # empty sheet is a call spent on nothing. `other_texts` counts, because it
    # is where a missed item number - or a misspelt word - would be.
    if not any((references, items, bom, other_texts, revision_list)):
        meta["skipped"] = "nothing to refine"
        meta["ok"] = True
        return {}, meta

    identity = {k: title_block.get(k, "") for k in
                ("drawing_number", "drawing_number_core", "sheet_number",
                 "description", "revision")}

    payload = {
        "title_block": identity,
        "reference_dwg": references,
        "item_number": items,
        "other_texts": [{"index": i, "text": t} for i, t in enumerate(other_texts)],
        "bill_of_material": bom_shaped,
        "bill_of_material_columns": bom_columns,
        "revision_list": revision_list,
    }
    messages = [
        {"role": "system", "content": EXTRACTION_REFINE_SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False, indent=2)},
    ]

    for attempt, temperature in enumerate(STRUCT_TEMPERATURE_SCHEDULE):
        meta["attempts"] = attempt + 1
        try:
            raw = _call_struct(messages, temperature, attempt)
        except Exception as exc:
            meta["error"] = f"{type(exc).__name__}: {exc}"[:300]
            _log(f"    [refine] attempt {attempt + 1} failed - {meta['error']}")
            if _is_infrastructure_failure(meta["error"]):   # guide §2.1: fail fast
                break
            continue
        if not isinstance(raw, dict):
            meta["error"] = "response was not a JSON object"
            continue

        corrections: dict = {}
        changed: List[str] = []
        refused: List[str] = []

        # ---- references ----
        rows = raw.get("reference_dwg")
        if isinstance(rows, list) and references:
            # The rule is about the MODEL's answer, so it is checked before any
            # normalisation of ours. Checking after de-duplication would reject
            # the pass's best work: when two abbreviated rows both resolve to
            # the same drawing, collapsing them is correct and the shorter list
            # that results is a success, not a loss.
            if len(rows) < len(references):
                meta["error"] = (f"returned {len(rows)} reference(s) for "
                                 f"{len(references)}; refusing to lose references")
                _log(f"    [refine] {meta['error']}")
                continue
            # De-duplicated but NOT re-expanded. `expand_reference_rows`
            # rebuilds a number from its RAW cell by inheriting the prefix
            # above it - right when OCR text is all there is, and actively
            # harmful here: a row just resolved to "...-M-U4-503" comes back
            # out as "...-M-Z4-503", rebuilt from the very tail it was fixing.
            rows, kept_back = _guard_reference_rows(references, rows)
            refused += kept_back
            rows = dedupe_reference_rows(rows)
            # Compared on what a reader sees: the status the guard derives for
            # every row is bookkeeping, not a correction.
            if _reference_view(rows) != _reference_view(references):
                corrections["reference_dwg"] = rows
                changed.append(f"references({len(rows)})")

        # ---- item numbers ----
        new_items = raw.get("item_number")
        if isinstance(new_items, list):
            merged = clean_item_numbers([*items, *[_as_text(v) for v in new_items]])
            # Growing is the point; shrinking is never accepted. Merging rather
            # than replacing means a model that silently omits half the list
            # cannot cost us the half it omitted.
            if len(merged) > len(items):
                corrections["item_number"] = merged
                changed.append(f"items(+{len(merged) - len(items)})")

        # ---- bill of material: rows and columns ----
        new_bom = raw.get("bill_of_material")
        if isinstance(new_bom, list) and bom:
            new_bom = [r for r in new_bom if isinstance(r, dict)]
            new_columns = ordered_columns(new_bom, raw.get("bill_of_material_columns"))
            new_bom = _shape_rows(new_bom, new_columns)
            problem = _table_repair_problem(bom_shaped, new_bom)
            if problem:
                refused.append(f"bill of material: {problem}")
            elif new_bom != bom_shaped or new_columns != bom_columns:
                corrections["bill_of_material"] = new_bom
                corrections["bill_of_material_columns"] = new_columns
                changed.append(f"bom({len(bom)}->{len(new_bom)} rows)")

        # ---- revision table: rows and columns ----
        new_revisions = raw.get("revision_list")
        if isinstance(new_revisions, list) and revision_list:
            new_revisions = _revision_rows(new_revisions)
            problem = _table_repair_problem(revision_list, new_revisions, code_key="revision")
            if problem:
                refused.append(f"revision table: {problem}")
            elif new_revisions != revision_list:
                corrections["revision_list"] = new_revisions
                changed.append(f"revision_list({len(revision_list)}->{len(new_revisions)} rows)")

        # ---- free text: the spelling of words, entry by entry ----
        fixes = raw.get("other_texts_corrections")
        if isinstance(fixes, list) and other_texts:
            fixed = list(other_texts)
            for fix in fixes:
                if not isinstance(fix, dict):
                    continue
                index, text = fix.get("index"), fix.get("text")
                if isinstance(index, bool) or not isinstance(index, int) \
                        or not 0 <= index < len(other_texts) \
                        or not isinstance(text, str) or text == other_texts[index]:
                    continue
                problem = _text_repair_problem(other_texts[index], text)
                if problem:
                    refused.append(f"other_texts[{index}]: {problem}")
                    continue
                fixed[index] = text
            count = sum(1 for before, after in zip(other_texts, fixed) if before != after)
            if count:
                corrections["other_texts"] = fixed
                changed.append(f"texts({count})")

        for reason in refused:
            _log(f"    [refine] refused a repair - {reason}")
        notes = raw.get("notes")
        meta["notes"] = [str(n) for n in notes][:10] if isinstance(notes, list) else []
        meta["changed"] = changed
        meta["refused"] = refused
        meta["ok"] = True
        meta["error"] = None
        return corrections, meta

    return {}, meta


def apply_refine_corrections(title_block: dict, text_structured: dict,
                             corrections: dict) -> List[dict]:
    """Apply the final pass's diff in place and say what it changed.

    A change to what a reader sees is a warning: the final model altered the
    sheet's content, and "the model changed this" is precisely what an operator
    is asked to check against the scan. Spelling fixes in the free text are the
    one exception - info, because a notes block with "marks" spelled right is
    not something anybody needs to sign off. The params carry the before and
    after so the panel can show the change rather than just announce one.

    Nothing here writes the drawing number, the revision, the title or the
    sheet number. The pass is not asked for them, and a key in `corrections`
    naming one of them would simply be ignored.
    """
    warnings: List[dict] = []

    if "reference_dwg" in corrections:
        before = list(text_structured.get("reference_dwg") or [])
        after = corrections["reference_dwg"]
        text_structured["reference_dwg"] = after
        # Judged on what a reader sees - the number and the description of each
        # row, and how many rows there are. The pass's rows are re-deduplicated
        # on the way in, which can differ from the originals in bookkeeping keys
        # alone; that is not a change anybody needs to review.
        changes = _reference_changes(before, after)
        if changes or len(before) != len(after):
            warnings.append(make_warning(
                WarningCode.REFINE_REFERENCES_CORRECTED,
                f"the final pass corrected the reference list "
                f"({len(before)} row(s) -> {len(after)}): "
                + "; ".join(f"{c['raw']!r}: {c['before']!r} -> {c['after']!r}"
                            for c in changes),
                before_count=len(before), after_count=len(after), changes=changes,
                undo=[undo_set("text_structured", "reference_dwg", before, after)]))

    if "item_number" in corrections:
        known = clean_item_numbers([*(title_block.get("item_number") or []),
                                    *(text_structured.get("item_number") or [])])
        # Compared as they will be stored: "02.M.02" is not a new item on a
        # sheet that printed "02M02" - the repair makes them one - and calling
        # it one would let rejecting the "addition" remove the printed item.
        stored = {_stored_item(v) for v in known}
        added = [v for v in corrections["item_number"]
                 if v not in known and _stored_item(v) not in stored]
        # Into BOTH lists. The title block's is the one the document, the graph
        # and search are built from; an item found here used to be stored in
        # the text structure alone, and so reached none of them.
        text_structured["item_number"] = clean_item_numbers(
            [*(text_structured.get("item_number") or []), *added])
        title_block["item_number"] = clean_item_numbers(
            [*(title_block.get("item_number") or []), *added])
        if added:
            warnings.append(make_warning(
                WarningCode.REFINE_ITEMS_ADDED,
                f"the final pass found item number(s) the earlier passes missed: "
                f"{', '.join(added)}", added=added,
                undo=[{"op": "remove_items", "values": list(added)}]))

    if "bill_of_material" in corrections:
        before_rows = [r for r in (text_structured.get("bill_of_material") or [])
                       if isinstance(r, dict)]
        before_stored = text_structured.get("bill_of_material")
        before_columns = text_structured.get("bill_of_material_columns")
        before_headers = ordered_columns(before_rows, before_columns)
        after_rows = corrections["bill_of_material"]
        after_headers = list(corrections.get("bill_of_material_columns")
                             or _row_keys(after_rows))
        text_structured["bill_of_material"] = after_rows
        text_structured["bill_of_material_columns"] = after_headers
        warnings.append(make_warning(
            WarningCode.REFINE_BOM_CORRECTED,
            f"the final pass corrected the bill of material: {len(before_rows)} row(s) "
            f"-> {len(after_rows)}, headers {before_headers} -> {after_headers}",
            before_headers=before_headers, after_headers=after_headers,
            before_rows=len(before_rows), after_rows=len(after_rows),
            undo=[undo_set("text_structured", "bill_of_material", before_stored, after_rows),
                  undo_set("text_structured", "bill_of_material_columns",
                           before_columns, after_headers)]))

    if "revision_list" in corrections:
        before_stored = text_structured.get("revision_list")
        before_rows = list(before_stored or [])
        after_rows = corrections["revision_list"]
        text_structured["revision_list"] = after_rows
        warnings.append(make_warning(
            WarningCode.REFINE_REVISION_LIST_CORRECTED,
            f"the final pass corrected the revision table: {len(before_rows)} row(s) "
            f"-> {len(after_rows)}",
            before_rows=len(before_rows), after_rows=len(after_rows),
            undo=[undo_set("text_structured", "revision_list", before_stored, after_rows)]))

    if "other_texts" in corrections:
        before = [_as_text(t) for t in (text_structured.get("other_texts") or [])]
        after = corrections["other_texts"]
        changes = [{"index": i, "before": old, "after": new}
                   for i, (old, new) in enumerate(zip(before, after)) if old != new]
        text_structured["other_texts"] = after
        warnings.append(make_warning(
            WarningCode.REFINE_TEXTS_CORRECTED,
            f"the final pass corrected the spelling of {len(changes)} free-text "
            f"block(s)", changes=changes))

    return warnings


def _stored_item(value: str) -> str:
    """An item number as the repair will store it."""
    fixed, status, _ = normalize_item_number(value)
    return value if status == "invalid" else fixed


def _reference_changes(before: list, after: list) -> List[dict]:
    """Rows whose number or description the final pass changed, matched by the
    printed cell, which the pass is told to carry through unchanged."""
    old = {str(r.get("drawing_number_raw") or ""): r for r in before if isinstance(r, dict)}
    changes: List[dict] = []
    for row in after:
        if not isinstance(row, dict):
            continue
        raw = str(row.get("drawing_number_raw") or "")
        prior = old.get(raw) or {}
        was = (str(prior.get("drawing_number") or ""), str(prior.get("description") or ""))
        now = (str(row.get("drawing_number") or ""), str(row.get("description") or ""))
        if was != now:
            changes.append({"raw": raw, "before": was[0], "after": now[0],
                            "description_before": was[1], "description_after": now[1]})
    return changes


def _row_keys(rows: Any) -> List[str]:
    keys: List[str] = []
    for row in rows or []:
        if isinstance(row, dict):
            keys.extend(k for k in row if k not in keys)
    return keys


def repair_item_numbers(title_block: dict, text_structured: dict) -> List[dict]:
    """Put every item number that will be stored into its own format.

    One choke point, run late on purpose. It used to live inside
    `validate_title_block`, where it could only ever see the title block's own
    list - the items the final correction pass recovers are merged into
    `text_structured`, and those went to the archive unrepaired. Running here
    also means `final_rule_checks` judges what was actually stored, so a value
    this repaired is no longer reported as off-format.

    Returns the warning, if anything changed. Nothing is dropped: a value
    neither format fits is left exactly as read and flagged by the rule check
    immediately after.
    """
    repairs: List[str] = []
    printed: set = set()
    for holder in (title_block, text_structured):
        if not isinstance(holder, dict) or "item_number" not in holder:
            continue
        printed |= set(clean_item_numbers(holder.get("item_number")))
        items, changed = normalize_item_numbers(holder.get("item_number"))
        holder["item_number"] = items
        repairs += [r for r in changed if r not in repairs]

    if not repairs:
        return []
    _log(f"[rules] item number(s) repaired: {', '.join(repairs)}")
    # Each pair says whether the repaired form was ALSO printed as such: "02V02"
    # and "02.V.02" on one sheet collapse into one item, and taking the repair
    # back must restore "02V02" without losing the "02.V.02" that was there.
    pairs = [[before, after, after in printed]
             for before, after in (r.split(" -> ", 1) for r in repairs if " -> " in r)]
    return [make_warning(
        WarningCode.ITEM_NUMBER_REPAIRED,
        f"item number(s) rewritten into the standard format: {', '.join(repairs)}",
        repairs=repairs,
        undo=[{"op": "replace_items", "pairs": pairs}])]


def canonicalize_contractor(title_block: dict,
                            known: Optional[List[str]] = None) -> List[dict]:
    """Store the contractor under the spelling the archive already uses.

    The model's own answer is not lost - the whole raw title block is kept in
    the run's stage data - so an operator who decides this really was a new firm
    can put the name back, and the warning is what tells them it happened.
    """
    if not isinstance(title_block, dict):
        return []
    before = str(title_block.get("contractor") or "").strip()
    value, matched = canonical_contractor(before, known)
    # Always stored in the one form - lower case, single spaces - whether or not
    # it matched anything. That part is a tidy-up and says nothing.
    title_block["contractor"] = value
    if not matched:
        return []
    _log(f"[rules] contractor {before!r} read as the known {value!r}")
    return [make_warning(
        WarningCode.CONTRACTOR_CANONICALIZED,
        f"contractor {before!r} matched the known spelling {value!r} and was "
        f"stored under it", **{"from": before, "to": value},
        # Undone to the model's own reading as tidied, not its raw casing: the
        # archive stores every firm in the one form.
        undo=[undo_set("title_block", "contractor", contractor_display(before), value)])]


# Fed back to the title block pass when it answers with no drawing number. The
# number is the one field a sheet cannot be filed without, so before the sheet
# is set aside the model is sent back to look for it, and only for it.
DRAWING_NUMBER_MISSING_PROBLEM = (
    '"drawing_number" is empty. Every title block prints the sheet\'s drawing number - look '
    'again, everywhere in the block: the box captioned DWG No / DRAWING No / DOC No / NUMBER / '
    'N. DISEGNO / CLIENT DWG No, the largest code in the block, the line beside or under the '
    'title, a number printed turned 90 degrees along the edge. Copy it character by character '
    'exactly as printed. If it is printed but you cannot read it, leave it "" and name '
    '"drawing_number" in "illegible_fields". Leave it "" without that only if the block really '
    'prints no number at all.')


def title_block_notes(title_block: dict) -> List[str]:
    """What is worth a second look in a title block, without being wrong.

    Reported as part of the title block warning, never fed back to the model:
    a reading that might be right must not be argued out of it.
    """
    notes: List[str] = []
    rev = str(title_block.get("revision") or "")
    sheet = str(title_block.get("sheet_number") or "")
    # The classic failure: a sheet number such as "003" printed next to the
    # drawing number gets stripped and its last digit lands in the empty REV
    # box. Only two NUMBERS can be confused this way - "A2" never, and neither
    # can a sheet number such as "AC2".
    if rev.isdigit() and sheet.isdigit() and int(rev) == int(sheet):
        notes.append(f'the revision {rev!r} equals the sheet number {sheet!r} - check that the '
                     f'REV box really prints it')
    return notes


def final_rule_checks(title_block: dict, text_structured: dict, *,
                      title_problems: List[str] = (),
                      title_attempts: Optional[int] = None,
                      extra_items: List[str] = (),
                      invalid_revision_codes: List[str] = ()) -> List[dict]:
    """The rules the archive enforces, judged on the output as it will be stored.

    Each is a warning: a rule that does not pass is something a person can
    settle by looking at the scan. Run once, after the final correction pass,
    so a value that pass repaired is not reported as broken.

    `title_problems` are the title block validator's own verdict on its last
    attempt, kept because the validator blanks a value it refuses (a size of
    "841x594" is stored as ""), and re-validating the stored block would then
    find nothing wrong. The block is still re-validated, to catch a conflict a
    later correction introduced.
    """
    warnings: List[dict] = []

    problems = list(title_problems or [])
    if title_block.get("is_readable", True):
        _, now = validate_title_block(title_block)
        problems += [p for p in now if p not in problems]
        problems += [n for n in title_block_notes(title_block) if n not in problems]
    if problems:
        warnings.append(make_warning(
            WarningCode.TITLE_BLOCK_INVALID,
            f"title block still invalid after {title_attempts} attempts: {problems}",
            problems=problems))

    # The sheet's own number is filed as printed. One that is not the
    # standard's is filed by its own groups, and somebody should know.
    if title_block.get("drawing_number_status") == "off_standard":
        number = str(title_block.get("drawing_number") or "")
        warnings.append(make_warning(
            WarningCode.DRAWING_NUMBER_OFF_STANDARD,
            f"the drawing number {number!r} does not follow {DRAWING_NUMBER_HUMAN_FORMAT}; "
            f"it was filed by its own groups, exactly as printed", number=number))

    items = list(title_block.get("item_number") or [])
    items += [v for v in extra_items or [] if v not in items]
    odd = [v for v in items if not item_number_conforms(v)]
    if odd:
        warnings.append(make_warning(
            WarningCode.ITEM_NUMBER_OFF_FORMAT,
            f"item number(s) in neither the dot format nor {EQUIPMENT_HUMAN_FORMAT}, "
            f"kept as read: {', '.join(odd)}", items=odd))

    # The status is re-derived when a row does not carry one. Rows handed back
    # by the final pass are de-duplicated but not re-expanded, so they arrive
    # without it - and trusting its absence would let every reference that pass
    # touched through unchecked.
    invalid_refs = [
        str(r.get("drawing_number_raw") or r.get("drawing_number") or "")
        for r in (text_structured.get("reference_dwg") or [])
        if isinstance(r, dict) and (
            r.get("drawing_number_status")
            or normalize_drawing_number(r.get("drawing_number"))[1]) != "ok"
    ]
    if invalid_refs:
        warnings.append(make_warning(
            WarningCode.REFERENCE_INVALID,
            f"reference(s) that could not be reconciled with "
            f"{DRAWING_NUMBER_HUMAN_FORMAT}, kept as read: {', '.join(invalid_refs)}",
            references=invalid_refs))

    if invalid_revision_codes:
        codes = list(invalid_revision_codes)
        warnings.append(make_warning(
            WarningCode.REVISION_LIST_CODE_INVALID,
            f"revision table code(s) not in the form {REVISION_CODE_HUMAN_FORMAT}, "
            f"left blank: {', '.join(codes)}", codes=codes))

    return warnings


# The sheet's own drawing number is the one field a sheet cannot be filed
# without, and nothing after the title block pass touches it: no letter/digit
# repair, no final-pass correction, nothing read from the file name. So the
# whole burden is on this reading, and the prompt spends its words on it -
# where to look, how to read, and that a blank is better than a guess.
TITLE_BLOCK_NUMBER_SPEC = """
THE DRAWING NUMBER - FIND IT, THEN COPY IT EXACTLY. Nothing after you will correct it: no
program, no later model. The sheet is filed under exactly what you write here.

WHERE IT IS. Look through the WHOLE title block before answering:
  - the box captioned DWG No / DRAWING No / DRAWING NUMBER / DOC No / DOCUMENT No / NUMBER /
    N. DISEGNO / CLIENT DWG No / CLIENT No / OWNER'S No (there may be several numbers - a
    contractor's own number and the client's; the CLIENT's number is the one that looks like
    the pattern below);
  - usually the largest code printed in the block, often in the bottom-right corner;
  - sometimes on the line beside or under the title, or printed turned 90 degrees along the
    edge of the block (see ROTATED STRIP inputs, when present).

WHAT IT LOOKS LIKE. Normally 12 letters/digits in six groups, NN-NN-NN-A-XX-NNN - for example
"34-05-25-K-PE-805", "34-13-02-U-91-001", "34-04-01-S-Z4-010". That is only what it USUALLY
looks like; older drawings and other contractors print numbers in other shapes. Your job is to
report what THIS sheet prints.

HOW TO READ IT.
  - Read it character by character, from the image, and check each one against the OCR text.
    Where they disagree, the image decides.
  - Never change a letter into a digit or a digit into a letter to make the number fit the
    pattern above. If a group that is usually digits shows a letter, or the single-letter
    position shows a digit, write what is printed.
  - The only change you make is the separators: write the six groups of 2-2-2-1-2-3 characters
    with a single dash "-" between them, whatever the sheet uses (spaces, dots, slashes, or
    nothing at all). If the number is not in that shape, copy its characters as printed - the
    program places the dashes by the standard's positions itself.
  - Never pad it, complete it, shorten it or reconstruct it.
  - Do NOT append the sheet number to it - the sheet number has its own field below.
  - The ORIGINAL FILE NAME, when given, may help you tell apart two characters that look
    alike in the image. It is never a source for the number itself.
  - If it is printed but you cannot read it with confidence, do not guess: leave it "" and
    list "drawing_number" in "illegible_fields". A sheet with no readable number goes to a
    person - far better than a sheet filed under a wrong one.
"""


TITLE_BLOCK_SYSTEM_PROMPT = """You are a JSON extraction engine specialized in reading title blocks
of engineering/technical drawings.

THE THREE KEY FIELDS. Three fields matter more than everything else on this sheet put together:
  1. "drawing_number" - the drawing number
  2. "revision"       - the revision code in the REV box
  3. "description"    - the drawing's title
They are the sheet's identity in the archive. For these three above all:
  * Read them from the TITLE BLOCK ONLY - never from a revision history table, a reference list,
    a note, the file name, or anywhere else on the sheet.
  * Copy them EXACTLY as printed, character for character. Never guess, never complete a value
    you can only partly see, never "correct" a letter into a digit or a digit into a letter,
    never make a value fit a pattern.
  * If one of them is printed but you cannot read it with confidence, do NOT guess: leave it ""
    and name it in "illegible_fields". The sheet then goes to a person, which is the right
    outcome - a wrong value in one of these fields is far worse than a missing one.
  * An empty REV box is normal (a first issue): the revision is then "" and it is NOT illegible.
Every other field is secondary. Read it as well as you can; when one is printed but illegible,
leave it "" and name it in "illegible_fields" - that only raises a warning for a person to check,
it never rejects the sheet.

YOUR INPUTS, in this order:
  1. TITLE BLOCK - the OCR layout JSON of the title block (from dots.mocr, with bbox/category/text
     per element) and the cropped image of the title block itself. This is where nearly all the
     fields below live.
  2. ITEM NUMBERS READ ELSEWHERE, KNOWN CONTRACTORS, REFERENCE LOGOS - when present; each says
     how to use it.
  3. ORIGINAL FILE NAME - the name the scan was uploaded under, when known. See below.
  4. NEIGHBOUR REGIONS - zero, one or two extra regions cropped from right next to the title
     block: the band directly ABOVE it and, on large sheets, the band directly LEFT of it. Each
     comes with its own OCR layout JSON and its own image. Small sheets have only the "above"
     region. These bands exist for one reason: item numbers / equipment ids are frequently
     printed just OUTSIDE the title block frame - as a small table, or as a line of text such as
     "ITEM NO: ...". ALWAYS read them when looking for "item_number".
  5. ROTATED STRIP - one of those bands again, turned by 90 degrees, when it holds text printed
     SIDEWAYS. Item-number tables are very often printed rotated in the narrow strip beside the
     title block; in the rotated copy they read normally, left to right. Read every item number in
     it.

Use the images to verify/correct the OCR content whenever they disagree (the image is ground
truth), and to read anything OCR may have missed (e.g. tiny stamps, logos, checkboxes). The OCR
text misreads single glyphs - "harks" for "marks", "0" for "O" in a word - so never copy an OCR
misreading into a field: write what the image shows.

THE ORIGINAL FILE NAME is a HINT, never a source. People sometimes name a scan after its drawing,
e.g. "34-04-01-M-U4-501-003_B.tif", so it can help you decide between two readings of a glyph you
can almost read. But every field is read off the title block: never copy a value from the file
name into a field, and never fill an empty or illegible field from it. When the file name and the
title block disagree, the title block wins.

The neighbour bands are cut geometrically, not detected, so they may also contain unrelated
drawing content - general notes, part of a BOM, legend text, or a piece of the drawing itself.
Never pull such content into "description", "contractor" or any other field: apart from item
numbers, every field must come from the title block itself. If a neighbour region contains
nothing relevant, ignore it entirely.

The bands DELIBERATELY OVERLAP the title block by a margin, because item tables are often ruled
flush against its frame and a band cut exactly at the edge slices them in half. So you will see
some content twice - once in the title block crop and once at the edge of a band, or once as
printed and once in the rotated strip. That is the same content, not two different findings: read
it once and report each item number ONCE. Never emit a value twice because it appeared in two
crops, and never treat a row that is cut off at a band edge as a different item from the complete
row you can see in the other image.

Output ONLY a single valid JSON object with EXACTLY this shape:

{
  "illegible_fields": [],
  "unreadable_reason": "",
  "drawing_number": "",
  "sheet_number": "",
  "revision": "",
  "size": "",
  "scale": "",
  "description": "",
  "item_number": [],
  "contractor": ""
}

Field definitions:

- "illegible_fields": the names of fields that ARE printed on this title block but that you cannot
  read with confidence - e.g. ["revision"], or ["contractor", "scale"]. A field that is simply not
  on the sheet (no sheet number, an empty REV box, no scale) is NOT illegible: it is "". Use []
  when you could read everything. When the whole title block is unreadable - blurred, torn, too
  faint, cut off at the sheet edge, overwritten - list "drawing_number", "revision" and
  "description". Never invent a value to avoid listing a field here, and never list a field you
  did read.

- "unreadable_reason": when "illegible_fields" is not empty, a short English explanation - e.g.
  "revision box covered by a stamp". "" otherwise.

- "drawing_number": the client (Esfahan/Mobarakeh Steel Complex) drawing number.
""" + TITLE_BLOCK_NUMBER_SPEC + """
- "sheet_number": the sheet number of this drawing, EXACTLY as printed. It may be digits, or a mix
  of letters and digits: "003", "3", "12", "AC2" and "C02" are all real sheet numbers.
  * Copy it character for character. Never pad it ("3" stays "3"), never turn a letter into a
    digit ("AC2" stays "AC2", "C02" stays "C02"), never shorten it.
  * Read it ONLY from the SHEET / SH. / SHT box, or from right beside the drawing number
    (concatenated with it, or lightly separated, e.g. by a dot). When the box reads "3 OF 8" or
    "SHEET 3 OF 8", the sheet number is the first value, "3" - the total is not part of it.
  * Never take it from the title/description line, never derive it from the revision or from the
    drawing number, and never guess it. The sheet number is OPTIONAL: many drawings have none,
    and then the answer is "".

- "revision": the drawing revision, EXACTLY as printed in the REV / REVISION / REV NO. box beside
  the drawing number.
  * It is a number ("0", "1", "3", "12", "13"), one uppercase English letter ("A"), or an
    uppercase letter followed by one digit ("A1", "A2", "B5"). "0" is a real revision, and so are
    two-digit numbers such as "12". Copy the box as printed: do not drop a digit, do not split a
    code in two, do not turn a letter into a digit or a digit into a letter.
  * An EMPTY REV box is normal and expected on a first-issue drawing: output "" and nothing else.
    Do NOT go looking elsewhere for something to put here - not in the revision history table,
    not in the file name, not anywhere. The revision is what the title block's REV box says.
  * Do NOT copy the paper size into this field: "A2" in the SIZE box is a paper size, "A2" in the
    REV box is a revision. Take each from its own box.

  WARNING - REVISION vs SHEET NUMBER. These two are the single most common confusion in this
  title block, because both sit next to the drawing number and both can be digits. They are
  completely different things and one must never be taken from the other:
    * The revision is what the REV / REVISION / REV NO. box contains, and it is very frequently
      EMPTY on a first-issue drawing. An empty revision box is normal - output "".
    * The sheet number is what the SHEET / SH. / SHT box contains, or the group printed
      immediately after the drawing number. It belongs in "sheet_number" ONLY.
    * If you find a value like "003" right after the drawing number, that is a SHEET NUMBER, not a
      revision. Never split it and never take its last digit ("3") as the revision.
    * If only one of the two boxes has a value, fill only that field and leave the other "".
  Never fabricate a revision to avoid leaving the field empty.

- "size": the paper size. It MUST be exactly one of "A0", "A1", "A2", "A3", "A4" - or the
  literal string "NONE" when the sheet does not state a size. If a size IS printed but you
  cannot read it, leave it "" and name "size" in "illegible_fields", as for any other field.
  Nothing else is accepted. Do NOT write dimensions ("841x594"), do NOT write a format name
  ("ISO A1", "A1 SIZE", "UNI A1"), do NOT invent a size from how large the sheet looks, and do
  NOT leave it as free text. Normalise what you read: "a-1" -> "A1", "A 2" -> "A2".

- "scale": the drawing scale as written (e.g. "1:50", "NTS", "1:100").

- "description": the drawing's TITLE - the COMPLETE text of the title/description box.
  * Titles are usually SEVERAL LINES long. Copy EVERY line, top to bottom, and separate the lines
    with "\\n". Never shorten the title to one line, never summarise it, never drop a line.
  * The line that names the unit, plant or area - "UNIT: HOT STRIP MILL", "PLANT 04 - COKE
    OVENS" - is part of the title. Copy the text beside the UNIT caption completely, caption
    included.
  * An item number written inside the title STAYS in the title. You ALSO report it in
    "item_number", but you never remove it from here. And never add to the title anything that is
    not printed in it - item numbers from elsewhere included.
  * Spell the words as the image shows them, in their original language. Never translate.
  * A COVER SHEET: the title cell is empty, or holds only its own caption - "TITLE",
    "DESCRIPTION", "OGGETTO" - because the sheet opens a set and prints its real title in large
    letters across the drawing body. Then write exactly what the cell holds ("TITLE" or "") and
    do NOT name "description" in "illegible_fields": the cell is empty, not illegible, and the
    program reads the title from the sheet body itself. Never copy the large title from the body
    into this field.

- "item_number": a list of item numbers relevant to this drawing/title block. After the three key
  fields this is the MOST IMPORTANT field - read it very carefully, using both the OCR text and
  the image.

  OUTPUT TEMPLATE: write every item number with a "." between its logical groups, so that all
  drawings end up with one consistent shape. The usual template is:

      [UU] . [L] . NN . [S]
    - UU : optional 2-DIGIT unit code
    - L  : optional single UPPERCASE ENGLISH LETTER
    - NN : the 2-DIGIT item number
    - S  : optional version/revision suffix - either one uppercase letter or 1-2 digits

  Only the groups actually present are written, joined by ".". Examples:
      "02"       -> "02"
      "M02"      -> "M.02"
      "02M02"    -> "02.M.02"
      "02M02A"   -> "02.M.02.A"
      "02M0212"  -> "02.M.02.12"
  The trailing suffix is a VERSION of that specific item and stays part of the same item code;
  it is NOT a separate field.

  CHARACTER CONFUSION IN ITEM NUMBERS - decide every ambiguous glyph by its POSITION in the
  template above. (This applies to item numbers only - never to the drawing number, the revision
  or the sheet number, which are copied exactly as printed.)
    - at the [L] position, and at any position that is a letter run: a glyph must come out as a
      LETTER. Read 1 as I, 0 as O, 5 as S, 4 as A, 8 as B, 2 as Z, 6 as G, 7 as T.
    - at the [UU] and [NN] positions, and at any position that is a digit run: a glyph must come
      out as a DIGIT. Read I/L as 1, O/Q/D as 0, S as 5, A as 4, B as 8, Z as 2, G as 6, T as 7.
    - the [S] suffix may be either a letter or digits; leave it as read.

  Worked example - this is a real failure from this archive. The sheet shows

      01IN01

  Positions: "01" is a digit run, "IN" is a letter run, "01" is a digit run. So the "I" and the
  "N" are LETTERS and must stay letters, and both "0"s are DIGITS and must stay digits. The
  correct output is "01.IN.01". It was read as "011NO1" - the "I" was turned into a "1" and a
  "0" was turned into an "O", both corrections applied backwards. A letter run never becomes
  digits and a digit run never becomes letters; the run you are in tells you which way to go.

  This template is a CONVENTION, not a rigid schema, and it is not the only scheme in this
  archive - the equipment format below is the other one. If a value fits NEITHER, do not force
  it into either: keep every character that is printed on the sheet and simply insert "." at the
  natural boundaries between digit runs and letter runs. Preserving the real code always
  outweighs matching a template.

  A LABEL NEVER SWALLOWS THE VALUE NEXT TO IT. Item numbers are frequently printed immediately
  after some other field's label - most often a unit or area caption, e.g.

      UNIT: 02.M.02              ITEM  AREA: 14  02.M.07

  Read as one run, "UNIT: 02.M.02" looks like a unit whose value happens to be long, and the
  item number is then reported nowhere at all. This is a real and repeated failure in this
  archive. The rule, for "item_number":
    * A caption word - UNIT, AREA, ZONE, PLANT, LINE, SECTION, or the same in another language -
      describes what follows it. It is never part of an item number.
    * Anything ITEM-SHAPED is extracted into "item_number" regardless of what is printed before
      it. A dot-separated code, or an equipment code in the format below, is an item number
      wherever it appears - beside a unit caption, inside a sentence, inside the title, in a table
      cell, anywhere.
    * When a caption is followed by several codes, every one of them is a separate item number.
  So the line above yields "02.M.02" and "02.M.07". It does not yield "UNIT", "02", or nothing.
  (This rule decides what goes into "item_number" only. When such a line is part of the title,
  the title keeps it exactly as printed - see "description".)

  WHERE TO LOOK: the item numbers are usually near the "description"/title text, or right
  beside/inside the title block. Very often, however, they are NOT inside the title block frame
  at all but in one of the NEIGHBOUR REGIONS supplied above (the band above the title block, or
  the band to its left), written as free text such as "ITEM NO: ...", "ITEM No. ...", or as a
  small dedicated table with an item column. Always search all the images you were given, not
  just the title block one. This is the only field for which the neighbour regions are a valid
  source.

  SIDEWAYS TABLES. The strip beside the title block often carries a small item table printed
  rotated by 90 degrees. Such a table is easy to misread or to skip entirely - and its item
  numbers are exactly the ones this field exists for. When a ROTATED STRIP is supplied, read it
  row by row and report every item number in it. When it is not, look for sideways text in the
  images yourself.

  COMPRESSED / GROUPED NOTATION: multiple item numbers are frequently written together in a
  compressed or ranged way instead of being spelled out individually. The separators used for
  this are NOT consistent across drawings - they may use ":", ",", "~", "-", a space, multiple
  spaces, a period ".", or other punctuation, in any combination, and the grouped numbers may
  share a common prefix that is written only once. Do NOT rely on a fixed pattern or separator.
  Use the surrounding text and the image to work out what the real, complete, individual item
  numbers are, and ALWAYS output them fully expanded as separate strings in the "item_number"
  list, each in the dot-separated standard format above. Never leave a compressed, grouped or
  ranged notation as a single raw string.

  THE EQUIPMENT FORMAT. Some drawings - the Kobe Steel ones - label this block "equipment" or
  "equipment_id" instead, and its codes follow a second, completely separate format:

      [AAA-]XXNN[A]
        AAA: OPTIONAL prefix of ONE TO THREE uppercase letters, written with a trailing dash
        XX : REQUIRED 2 uppercase letters
        NN : REQUIRED 2 digits
        A  : OPTIONAL single trailing uppercase letter

  Examples: "AB12", "AB12C", "K-AB12", "KS-AB12", "KSA-AB12C". The dash exists only to separate
  the optional prefix - a code with no prefix has no dash. Every letter is uppercase.

  These go into this same "item_number" list; there is no separate field for them. But do NOT
  add dots to them and do NOT reshape them into the [UU].[L].NN.[S] template above - the two
  formats are distinct and a value belongs to exactly one of them. A dot-separated code is
  never an equipment id, and an equipment id never contains a dot.

  Decide ambiguous glyphs by position here too: the prefix and XX runs and the trailing letter
  are LETTERS, the NN run is DIGITS. "A812" is "AB12" (the 8 sits in a letter run); "AB1Z" is
  "AB12" (the Z sits in a digit run). Expand grouped or ranged notation into separate strings
  exactly as above.

- "contractor": the firm that produced this drawing.

  THIS FIELD MUST NOT BE LEFT EMPTY. Every sheet in this archive has a contractor, so "" is
  never the correct answer - it does not record uncertainty, it simply loses the fact. If you
  cannot read a name with confidence, give the KNOWN CONTRACTOR below that best matches what
  you can see: a mark, a partial word, a few legible letters, the style of the title block -
  and ALSO list "contractor" in "illegible_fields", so that a person checks your match.

  THE KNOWN CONTRACTORS LIST IS THE AUTHORITY. This plant was built by a small, closed set of
  firms, and that list is the archive's own vocabulary for them. The answer is almost always a
  member of it. When the sheet shows one of them, reuse that name CHARACTER FOR CHARACTER, as
  listed - do not re-transcribe it from the scan, do not add "S.p.A.", "Co." or a city, do not
  correct its spelling, and do not invent a variant. Matching the archive matters more than
  matching the paper: the same firm recorded under five spellings becomes five companies in
  every listing. Only write something outside the list when the sheet clearly shows a company
  that is genuinely not on it.

  LOGOS. On smaller sheets the contractor is often printed as a mark rather than spelled out.
  Any reference logos supplied with this request are labelled with the firm they belong to:
  when you see that mark on the sheet, the contractor is that firm - and you still answer with
  the matching name from the KNOWN CONTRACTORS list, not with the label on the reference
  image and not with the letters visible in the mark.

General rules:
- Never fabricate data. If a field is unclear, unreadable, or missing, use "" (or [] for
  item_number) - and when it is printed but illegible, name it in "illegible_fields".
- Never include commentary, explanations, or markdown code fences. Output raw JSON only.
- Cross-check the OCR layout content against the image; prefer the image when they conflict.
"""


TITLE_BLOCK_KEYS = ["is_readable", "unreadable_reason", "illegible_fields",
                    "drawing_number", "sheet_number", "revision", "size", "scale",
                    "description", "item_number", "contractor", "issue"]

# The three fields that ARE the sheet's identity in the archive. They are the
# only fields whose being illegible makes a sheet dirty: a person has to look at
# a sheet whose number, revision or title nobody could read. Every other field
# that cannot be read is left blank and raises a warning - the sheet itself is
# fine, and throwing it away over a smudged scale box loses far more than it
# protects.
KEY_FIELDS = ("drawing_number", "revision", "description")

# The four fields that make up a sheet's identity, counted together to decide
# its fate (warnings.xlsx, «فیلد کلیدی پیدا نشد»). This is a superset of
# KEY_FIELDS: the item number joins them for the count, but KEY_FIELDS stays
# three where the question is which one cell to recover (the title). A field is
# "not found" when it is blank or the model named it illegible.
VERDICT_KEY_FIELDS = ("drawing_number", "item_number", "description", "revision")

# A key field the model marked illegible always counts as "not found". A blank
# one counts only where the archive REQUIRES the field — a drawing has a number
# and a title. A blank revision is how a first issue is printed, and plenty of
# sheets carry no item number, so a blank in those two is not a miss; only an
# illegible one is. (See the empty-REV-box note further down in process_image.)
VERDICT_BLANK_COUNTS = frozenset({"drawing_number", "description"})

# The archive's drawing numbers are 12 to 15 characters once separators are
# dropped; anything outside that is not a real number (warnings.xlsx row).
DRAWING_NUMBER_MIN_CHARS = 12
DRAWING_NUMBER_MAX_CHARS = 15


def _missing_key_fields(title_structured: dict) -> List[str]:
    """Which of the four key fields this sheet did not yield, in a stable order.
    A field the model named illegible always counts; a blank one counts only for
    the fields the archive requires (see VERDICT_BLANK_COUNTS)."""
    illegible = {str(f).strip().lower()
                 for f in (title_structured.get("illegible_fields") or [])}
    missing: List[str] = []
    for field in VERDICT_KEY_FIELDS:
        value = title_structured.get(field)
        blank = not (value if isinstance(value, list) else str(value or "").strip())
        if field in illegible or (blank and field in VERDICT_BLANK_COUNTS):
            missing.append(field)
    return missing


def _drawing_number_char_count(value: Any) -> int:
    """Characters in a drawing number once separators and spaces are dropped."""
    return len(re.sub(r"[^0-9A-Za-z]", "", str(value or "")))


# The fields the model may name in `illegible_fields`.
LEGIBILITY_FIELDS = ("drawing_number", "sheet_number", "revision", "size", "scale",
                     "description", "item_number", "contractor")

# The purpose a sheet was issued for. Listed above so it round-trips through
# validation and storage, but deliberately NOT added to the structuring prompt:
# in phase 1 the whole archive is as-built and every sheet is stamped with the
# configured default. Phase 2 teaches the model to read it, and setting
# DEFAULT_ISSUE to "" then stops an unread field being filled with a guess.
DEFAULT_ISSUE = _settings.default_issue

# "NONE" is a real answer, not a failure: plenty of sheets in this archive never
# print a size. Allowing it stops the model from guessing one to fill the field.
VALID_SIZES = {"A0", "A1", "A2", "A3", "A4", "NONE"}
_SIZE_FIXES = {"AO": "A0", "A O": "A0", "AI": "A1", "AL": "A1", "AZ": "A2",
               "AS": "A5", "A8": "A3"}


def _illegible_fields(result: dict) -> List[str]:
    """The fields the model says it could not read, as a clean list.

    An answer in the old shape - `is_readable: false` and no list - is read as
    what that flag always meant: the block as a whole, every field of it. A
    list naming only secondary fields next to a false flag is the model
    contradicting itself; the key fields are added, because a sheet it would
    not vouch for is not one to file on a secondary field's say-so.
    """
    raw = result.get("illegible_fields")
    if isinstance(raw, str):
        raw = [raw]
    names: List[str] = []
    for value in raw if isinstance(raw, list) else []:
        name = str(value or "").strip().lower()
        if name in LEGIBILITY_FIELDS and name not in names:
            names.append(name)

    verdict = result.get("is_readable")
    if isinstance(verdict, str):
        verdict = verdict.strip().lower() not in ("false", "0", "no", "")
    if verdict is not None and not verdict and not any(f in names for f in KEY_FIELDS):
        if not names:
            return list(LEGIBILITY_FIELDS)
        names = [*KEY_FIELDS, *(n for n in names if n not in KEY_FIELDS)]
    return names


def _tidy_title(value: Any) -> str:
    """A title keeps its lines. Each line's spacing is tidied and empty lines
    are dropped; nothing else about the text changes.

    Titles in this archive run to several lines, and the one-line "summary" the
    model used to be asked for was how the UNIT line and everything after the
    first line went missing.
    """
    text = _as_text(value).replace("\\n", "\n")
    lines = (" ".join(line.split()) for line in text.splitlines())
    return "\n".join(line for line in lines if line)


def validate_title_block(result: dict) -> Tuple[dict, List[str]]:
    """Repair and validate a title block object. Returns (result, problems).

    The three key fields are stored as the model read them. The drawing number
    gets its separators and nothing else; the revision is upper-cased; the title
    keeps every line. Nothing here turns a letter into a digit or fills one
    field from another.
    """
    problems: List[str] = []
    out = {k: result.get(k, [] if k in ("item_number", "illegible_fields") else "")
           for k in TITLE_BLOCK_KEYS}

    # Stamped rather than read — see DEFAULT_ISSUE. Applied before the
    # readability gate below, because the issue state is a property of the
    # archive being loaded, not something recovered from the sheet: a title
    # block too damaged to read is still an as-built drawing.
    if not str(out.get("issue") or "").strip():
        out["issue"] = DEFAULT_ISSUE

    # ---- legibility ----
    # A missing verdict is not a verdict. The model is asked for
    # `illegible_fields`; an answer with neither that nor the old `is_readable`
    # flag has been abbreviated, and the fields it did return are kept but the
    # block is re-prompted rather than trusted.
    if "illegible_fields" not in result and "is_readable" not in result:
        problems.append("illegible_fields missing from the response")

    illegible = _illegible_fields(result)
    out["illegible_fields"] = illegible
    # Whatever the model wrote into a field it says it could not read is a
    # guess, and a guess is never stored. The contractor is the one exception:
    # every sheet has one, the prompt asks for the closest known firm rather
    # than nothing, and naming it here is what earns that answer a warning.
    for name in illegible:
        # The item list is not one value but many: "illegible" there means
        # some could not be read, and the ones that could - with the candidates
        # the model was told to merge - are kept, not thrown out with them.
        if name not in ("contractor", "item_number"):
            out[name] = ""
    out["is_readable"] = not any(f in illegible for f in KEY_FIELDS)
    out["unreadable_reason"] = str(out.get("unreadable_reason") or "").strip()
    if not out["is_readable"]:
        # A key field nobody could read: the sheet goes to a person, and no
        # retry will make the scan clearer. What WAS read is kept for them -
        # a number that was read is still put in its groups, so that a
        # deployment which files these sheets anyway files them correctly.
        normalized, status, _ = normalize_drawing_number(out.get("drawing_number"))
        sheet_own, sheet_status = normalize_sheet_number(out.get("sheet_number"))
        sheet_own = sheet_own if sheet_status == "ok" else ""
        core, sheet_in_dn = split_drawing_number(normalized, sheet_own)
        sheet = sheet_own or sheet_in_dn
        out["drawing_number_raw"] = str(out.get("drawing_number") or "").strip()
        out["drawing_number_core"] = core
        out["sheet_number"] = sheet
        out["drawing_number"] = join_drawing_number(core, sheet)
        out["drawing_number_status"] = ("unreadable" if "drawing_number" in illegible
                                        else status)
        out["revision"] = normalize_revision_code(out.get("revision"))
        out["description"] = _tidy_title(out.get("description"))
        out["item_number"] = clean_item_numbers(out.get("item_number"))
        return out, problems

    # ---- drawing_number + sheet_number ----
    # The model is asked for the two separately; it may still glue the sheet
    # number onto the code, so both sources are reconciled here.
    raw_dn = str(out.get("drawing_number") or "").strip()
    raw_sheet = _as_text(out.get("sheet_number")).strip()

    # Stored as printed: separators in place, no character changed. A number
    # that does not follow the standard is not a mistake to re-prompt over - it
    # is filed in the tree by its own groups, and a warning says so. A number
    # that is not there at all IS re-prompted: every sheet prints one, and a
    # sheet without one is set aside rather than filed under a made-up name.
    normalized, status, notes = normalize_drawing_number(raw_dn)
    core, sheet_in_dn = split_drawing_number(normalized)
    if status == "invalid":
        problems.append(DRAWING_NUMBER_MISSING_PROBLEM)

    sheet_own, sheet_status = normalize_sheet_number(raw_sheet)
    if sheet_status == "ok" and sheet_own and not sheet_in_dn:
        # A number in its own groups that the model printed with the sheet on
        # its end: the sheet is taken off, so it is not stored twice.
        core, sheet_in_dn = split_drawing_number(normalized, sheet_own)
    if sheet_status == "invalid":
        problems.append(
            f'"sheet_number" was {raw_sheet!r}; it must be the sheet number exactly as '
            f'printed - letters and/or digits only, at most {SHEET_NUMBER_MAX_LEN} '
            f'characters, e.g. "003", "AC2", "C02" - or "" when the sheet has none.')
        sheet_own = ""
    if sheet_own and sheet_in_dn and sheet_own != sheet_in_dn:
        problems.append(f'"sheet_number" ({sheet_own}) contradicts the sheet number embedded '
                        f'in "drawing_number" ({sheet_in_dn}).')
    sheet = sheet_own or sheet_in_dn

    out["drawing_number_raw"] = raw_dn
    out["sheet_number_raw"] = raw_sheet
    out["drawing_number_core"] = core
    out["sheet_number"] = sheet
    out["drawing_number"] = join_drawing_number(core, sheet)
    out["drawing_number_status"] = status
    if notes:
        out["drawing_number_notes"] = notes

    # ---- revision ----
    raw_rev = _as_text(out.get("revision")).strip().upper()
    rev = normalize_revision_code(raw_rev)
    if raw_rev and not rev:
        problems.append(f'"revision" was {raw_rev!r}; copy the REV box exactly - it must be '
                        f'{REVISION_CODE_HUMAN_FORMAT} - or "" when the REV box is empty.')

    # A revision equal to the sheet number used to be re-prompted, as the
    # classic stripped-sheet-number mistake. It is also perfectly ordinary -
    # sheet 1, revision 1 - and a re-prompt told to doubt a correct reading can
    # only make it worse. It is reported instead: see `title_block_notes`.
    out["revision"] = rev

    # ---- size ----
    # Strip separators before matching: sheets write "A-1", "A 1" and "A/1" for
    # the same thing, and the prompt now asks the model to normalise them, so
    # the validator must accept the normalised form rather than reject it.
    size = str(out.get("size") or "").strip().upper()
    size = re.sub(r"[\s\-_/.]", "", size)
    size = _SIZE_FIXES.get(size, size)
    if size and size not in VALID_SIZES:
        problems.append(f'"size" was {size!r}; it must be one of {sorted(VALID_SIZES)}.')
        size = ""
    out["size"] = size

    # ---- item_number ----
    # Tidied only. The repair itself is `repair_item_numbers`, run once over the
    # whole sheet after the final correction pass: this validator is called per
    # attempt and sees only the title block's own list, so repairing here left
    # the items that pass recovers unrepaired and made the "we changed this"
    # warning a lie - the value had already been rewritten before anything
    # compared it. A value neither format fits is kept as read either way.
    out["item_number"] = clean_item_numbers(out.get("item_number"))

    out["scale"] = str(out.get("scale") or "").strip()
    out["description"] = _tidy_title(out.get("description"))
    # Nothing here blanks the contractor. A filter that dropped names it judged
    # to be subcontractors emptied the field far more often than it corrected
    # it — and an empty contractor is not the safe outcome it looks like, since
    # every sheet HAS one and a blank simply loses the fact. Getting the right
    # name is the prompt's job, with the archive's own vocabulary to work from;
    # storing it in the one agreed form is `canonicalize_contractor`'s.
    out["contractor"] = str(out.get("contractor") or "").strip()
    return out, problems


def structure_title_block(title_layout_elements: list,
                          title_image: Image.Image,
                          context_regions: Optional[List[dict]] = None,
                          item_candidates: Optional[List[str]] = None,
                          known_contractors: Optional[List[str]] = None,
                          source_filename: Optional[str] = None) -> Tuple[dict, dict]:
    """Structure the title block, re-prompting while the output fails validation.

    context_regions: neighbour bands, each {"description", "elements", "crop"},
        and - when the band holds sideways text - "rotated": the same band
        turned upright, {"direction", "elements", "crop"}.
    source_filename: the name the scan was uploaded under. People often name a
        scan after its drawing, so it can settle a glyph the model can almost
        read. It is offered as a hint and never as a source: no field is ever
        taken from it, and `filename_warnings` reports a disagreement instead.
    known_contractors: contractor names already in the archive. A closed set of
        firms transcribed freehand becomes four spellings of one company, and
        nothing downstream can merge them again — so the spellings already
        chosen are offered back as a reference. Advisory, never an enum: the
        first sheet of a new contractor must still be able to name it.
    item_candidates: item numbers the text pass already read elsewhere on the
        sheet. Item numbers are often printed in a small table far from the
        title block, where neither this crop nor its two neighbour bands can
        reach them. Passing the values as TEXT rather than promoting those
        regions to extra image crops is what keeps this cheap: a handful of
        short strings against another vision payload per sheet.

        They are candidates, not answers. This pass holds the image and stays
        the arbiter, exactly as it already is for the equipment_id merge.
    Returns (structured, meta).
    """
    b64 = pil_to_base64(title_image)
    content: List[dict] = []

    if title_layout_elements:
        content.append({"type": "text", "text": (
            "TITLE BLOCK - OCR layout JSON extracted from the title block image:\n\n"
            f"{json.dumps(title_layout_elements, ensure_ascii=False)}"
        )})
    else:
        # image_only mode: there was no OCR pass. Sending the usual header with
        # an empty array would tell the model that OCR ran and found nothing,
        # which is a different and much more alarming claim than "read this
        # yourself" - and one it would reasonably treat as evidence the block is
        # blank.
        # Two ways to get here: image_only mode, whose crop is padded, and an
        # OCR pass that failed on this sheet, whose crop is the detector's own.
        wide = TITLE_BLOCK_MODE == "image_only"
        content.append({"type": "text", "text": (
            "TITLE BLOCK - read the image below directly. There is no OCR text "
            "for this sheet: the image IS the source."
            + (" The crop is deliberately wider than the ruled border, so fields "
               "printed just outside it - item numbers, issue, notes - are "
               "visible here too." if wide else "")
        )})

    content.append(
        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}})

    if item_candidates:
        # Text, not another image crop. A dozen short strings cost a fraction
        # of one more vision payload per sheet, which is the whole point of
        # collecting them during the text pass instead of promoting their
        # regions to extra crops here.
        content.append({"type": "text", "text": (
            "ITEM NUMBERS READ ELSEWHERE ON THIS SHEET - found in text regions "
            "outside the title block and its neighbour bands:\n\n"
            f"{json.dumps(item_candidates, ensure_ascii=False)}\n\n"
            "Merge these into your \"item_number\" list, in addition to any "
            "you read in the title block itself. Rules:\n"
            "- Keep every value EXACTLY as written above. Do not reformat, "
            "re-pad or reshape them.\n"
            "- The final list must be DISTINCT: never repeat the same value, "
            "including one you also read in the title block.\n"
            "- These were read from regions ELSEWHERE on the sheet, which your "
            "crop does not cover. Not being able to see one is therefore "
            "expected and is NOT a reason to drop it. Drop a value only when "
            "you can positively see that it is something else - a quantity, a "
            "row index, a dimension. Absence from your crop is not evidence "
            "against it, and a dropped item number is the single most damaging "
            "loss on this sheet.\n"
            "- Expand any grouped or ranged notation into individual strings."
        )})

    if known_contractors:
        # Same reasoning as the item candidates above: a short text block beats
        # another vision payload. The wording matters — this has to read as a
        # spelling reference, because a model handed a list tends to pick from
        # it, and forcing a genuinely new contractor onto the nearest existing
        # name is worse than the typo this is here to prevent.
        content.append({"type": "text", "text": (
            "KNOWN CONTRACTORS - names already recorded in this archive, most "
            "common first:\n\n"
            f"{json.dumps(known_contractors, ensure_ascii=False)}\n\n"
            "If the contractor on this sheet is one of these, output that "
            "spelling EXACTLY as written above, even if the sheet's lettering "
            "differs slightly - the same firm must not end up recorded under "
            "several spellings. If you cannot read the name confidently, answer "
            "with the entry here that best matches what you can see rather than "
            "leaving the field empty. Only write something outside this list "
            "when the sheet clearly shows a company that is genuinely not on it."
        )})

    # Reference logos, each labelled with the firm it belongs to. Only in
    # ocr_text mode: image_only already sends one wide crop of its own, and
    # ocr_text is the mode the small sheets are processed in — the ones that
    # print a mark where a larger sheet spells the name out.
    if TITLE_BLOCK_MODE == "ocr_text":
        for name, logo in contractor_logos():
            content.append({"type": "text", "text": (
                f"REFERENCE LOGO - the mark below belongs to: {name}. If this "
                f"mark appears on the sheet, the contractor is that firm. "
                f"Answer with the matching spelling from the KNOWN CONTRACTORS "
                f"list above, not with the name written here and not with the "
                f"letters visible in the mark."
            )})
            content.append({
                "type": "image_url",
                "image_url": {"url": "data:image/png;base64," + pil_to_base64(logo)},
            })

    if source_filename:
        content.append({"type": "text", "text": (
            f"ORIGINAL FILE NAME - the scan was uploaded as: {source_filename}\n\n"
            "A hint, never a source. It may name the drawing, its sheet and its "
            "revision, and so help you decide between two readings of a glyph on "
            "the title block. Every field is still read off the title block: never "
            "copy a value from this name, never fill an empty or illegible field "
            "from it, and when it disagrees with what the title block clearly "
            "prints, the title block wins."
        )})

    for region in (context_regions or []):
        content.append({"type": "text", "text": (
            f"NEIGHBOUR REGION - {region['description']} - OCR layout JSON:\n\n"
            f"{json.dumps(region.get('elements', []), ensure_ascii=False)}"
        )})
        if SEND_NEIGHBOR_IMAGES and region.get("crop") is not None:
            content.append({
                "type": "image_url",
                "image_url": {"url": "data:image/png;base64," + pil_to_base64(region["crop"])},
            })
        rotated = region.get("rotated")
        if rotated:
            turn = "clockwise" if rotated.get("direction") == "cw" else "counter-clockwise"
            content.append({"type": "text", "text": (
                f"ROTATED STRIP - {region['description']}, turned 90 degrees {turn} "
                f"because it holds text printed SIDEWAYS; in this copy that text reads "
                f"normally. Item-number tables are very often printed like this beside "
                f"the title block - read every item number in it. OCR layout JSON of "
                f"the turned strip:\n\n"
                f"{json.dumps(rotated.get('elements', []), ensure_ascii=False)}"
            )})
            if SEND_NEIGHBOR_IMAGES and rotated.get("crop") is not None:
                content.append({
                    "type": "image_url",
                    "image_url": {"url": "data:image/png;base64,"
                                         + pil_to_base64(rotated["crop"])},
                })

    base_messages = [
        {"role": "system", "content": TITLE_BLOCK_SYSTEM_PROMPT},
        {"role": "user", "content": content},
    ]

    meta = {"ok": False, "attempts": 0, "error": None, "problems": []}
    messages = list(base_messages)
    result, problems = {}, ["no attempt made"]

    for attempt, temperature in enumerate(STRUCT_TEMPERATURE_SCHEDULE):
        meta["attempts"] = attempt + 1
        try:
            raw_result = _call_struct(messages, temperature, attempt)
        except Exception as exc:
            meta["error"] = f"{type(exc).__name__}: {exc}"[:300]
            _log(f"    [struct:title] attempt {attempt + 1} failed - {meta['error']}")
            if _is_infrastructure_failure(meta["error"]):   # guide §2.1: fail fast
                break
            continue

        result, problems = validate_title_block(raw_result)
        meta["error"] = None
        if not result.get("is_readable", True):
            # Not a formatting failure: the scan itself is unusable, retrying
            # would only invite the model to hallucinate a plausible answer.
            meta["ok"] = True
            meta["unreadable"] = True
            _log(f"    [struct:title] reported unreadable - "
                 f"{result.get('unreadable_reason')!r}")
            break
        if not problems:
            meta["ok"] = True
            break

        _log(f"    [struct:title] attempt {attempt + 1} validation problems: {problems}")
        # Feed the concrete violations back and retry at a higher temperature so
        # greedy decoding cannot reproduce exactly the same mistake.
        messages = base_messages + [
            {"role": "assistant", "content": json.dumps(raw_result, ensure_ascii=False)},
            {"role": "user", "content": (
                "Your previous answer violated the required formats:\n- "
                + "\n- ".join(problems)
                + "\n\nLook at the image again and output the corrected JSON object only. "
                  "Copy the drawing number, the sheet number and the revision exactly as "
                  "printed: never change a letter into a digit or a digit into a letter to "
                  "satisfy these rules, and if a field is printed but you cannot read it, "
                  "leave it \"\" and name it in \"illegible_fields\" instead of guessing."
            )},
        ]

    meta["problems"] = problems if problems else []
    if not result:
        # Every attempt raised, so no payload was ever validated.
        #
        # This is NOT the same thing as a model that answered without an
        # is_readable verdict. validate_title_block treats an omitted key as
        # readable, because the fields the model DID return are worth keeping —
        # but here nothing was returned at all, and passing {} would let that
        # default manufacture a readable, entirely empty title block, instead of
        # the sheet reaching the set-aside queue where a human can look at it.
        #
        # An infrastructure failure never gets here: process_image raises
        # ModelServerUnavailable before the readability gate, so this path is
        # only reached when the model was reachable and still gave nothing
        # usable — which is exactly what a human should see.
        result, _ = validate_title_block({
            "is_readable": False,
            "unreadable_reason": meta.get("error")
                or "the structuring model returned no usable answer",
        })
    return result, meta


# A dirty verdict is permanent: the sheet is filed as unreadable and a human is
# asked to re-scan it. That is the right answer when the model looked at the
# crop and could not read it — and completely wrong when the model was simply
# unreachable.
#
# The distinction matters at archive scale. If the OCR container restarts during
# an 800k import, every sheet in flight comes back with a connection error, and
# without this check they would all be marked "unreadable" and quietly dropped
# from the archive. Nobody would re-scan them, because nothing is wrong with
# them.
#
# These are the exception names the OpenAI client raises when the fault is on
# our side of the wire rather than in the drawing.
_INFRASTRUCTURE_ERRORS = (
    "APIConnectionError",
    "APITimeoutError",
    "APIStatusError",
    "InternalServerError",
    "RateLimitError",
    "ConnectionError",
    "ConnectError",
    "ReadTimeout",
    "ConnectTimeout",
    "TimeoutError",
)


def _is_infrastructure_failure(error: str | None) -> bool:
    """True when an OCR failure means 'the server was not there', not
    'the drawing was illegible'.

    Matches the exception CLASS only. Every caller formats its failure as
    f"{type(exc).__name__}: {exc}", and the tuple above is entirely class names
    — but a substring search ran over the message half too, which the model
    server writes. Both vLLM and llama.cpp answer a permanent HTTP 400 with a
    body quoting the upstream fault ("upstream ConnectError while loading the
    vision tower"), so a sheet that could never succeed was classified as
    retryable and burned its whole retry budget instead of reaching a human on
    the first attempt.

    Sentinel reasons that are not exceptions at all ("empty_output",
    "degenerate_repetition", "not_attempted") carry no ": ", so they survive the
    split unchanged and correctly match nothing.
    """
    if not error:
        return False
    return error.split(": ", 1)[0].strip() in _INFRASTRUCTURE_ERRORS


class ModelServerUnavailable(RuntimeError):
    """A model server — detector, OCR or structuring — could not be reached.

    Raised instead of returning a dirty verdict so the task fails and Celery
    retries it once the server is back, leaving the sheet queued rather than
    condemned.
    """


# ─── Pre-flight model health (guide §2.5) ────────────────────────────────────
def _server_root(base_url: str) -> str:
    """The server's root from its OpenAI base URL: `http://llama:8080/v1` ->
    `http://llama:8080`, so `/health` (which is not under `/v1`) can be reached."""
    root = base_url.rstrip("/")
    if root.endswith("/v1"):
        root = root[:-len("/v1")]
    return root.rstrip("/")


def _probe_health(base_url: str, api_key: str | None) -> None:
    import httpx
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    response = httpx.get(f"{_server_root(base_url)}/health", headers=headers,
                         timeout=MODEL_HEALTH_TIMEOUT)
    if response.status_code >= 400:
        raise RuntimeError(f"HTTP {response.status_code}")


def models_health() -> dict:
    """Quick up/down for the OCR and LLM servers. Never raises — for the API to
    answer the panel's pre-upload check (guide §2.5)."""
    out: dict = {}
    for key, base, api_key in (("ocr", OCR_BASE_URL, OCR_API_KEY),
                               ("llm", STRUCT_BASE_URL, STRUCT_API_KEY)):
        try:
            _probe_health(base, api_key)
            out[key] = {"up": True, "error": None}
        except Exception as exc:  # noqa: BLE001 - every failure is a result here
            out[key] = {"up": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
    out["ready"] = all(v["up"] for k, v in out.items() if k in ("ocr", "llm"))
    return out


def assert_models_reachable() -> None:
    """Guide §2.5: one GET to each model server before a sheet's image is loaded.
    Raise `ModelServerUnavailable` if either is down, so the worker requeues the
    sheet without loading the 100 MP image or doing any work."""
    health = models_health()
    down = [k for k in ("ocr", "llm") if not health[k]["up"]]
    if down:
        detail = "; ".join(f"{k} ({health[k]['error']})" for k in down)
        raise ModelServerUnavailable(
            f"model server(s) unreachable before loading the image: {detail}")



def _dirty(stages, run_dir, reason, detail=None):
    result = {
        "status": "dirty",
        "reason": reason,
        "detail": detail,
        "final": None,
        "stages": stages,
    }
    _log(f"[!] DIRTY SHEET - {reason}: {detail}")
    if SAVE_DEBUG:
        run_dir.mkdir(parents=True, exist_ok=True)
        with open(run_dir / "stages.json", "w", encoding="utf-8") as f:
            json.dump({"status": "dirty", "reason": reason, "detail": detail,
                       "stages": stages}, f, ensure_ascii=False, indent=2)
    return result


# ─── Text printed sideways ───────────────────────────────────────────────────
# Item-number tables are often printed rotated by 90 degrees in the narrow strip
# beside the title block, and dots.mocr reads text the way it lies: sideways
# text comes back garbled, or not at all, and the item numbers in it - the most
# valuable field on the sheet after the three key ones - were lost.
#
# Nothing tells the pipeline which way such a table was turned, so the strip is
# read turned both ways and each reading is judged on what it found: item-shaped
# codes, and the captions an item table carries. The best is kept only when it
# beats the strip read as it lies AND found something an item table would hold.
# A strip of ordinary horizontal text, turned, reads as noise and is dropped.

_SIDEWAYS_CAPTIONS = frozenset({
    "ITEM", "ITEMS", "EQUIPMENT", "EQUIP", "TAG", "QTY", "QUANTITY", "POS",
    "MARK", "MARKS", "DESCRIPTION", "POSIZIONE", "DENOMINAZIONE",
})
_SIDEWAYS_TOKEN_RE = re.compile(r"[A-Z0-9][A-Z0-9.\-]*")
# The dotted item template WITH its letter group - "02.M.02", "01.IN.01",
# "14.P.03.A". Stricter than ITEM_DOT_RE, which a date or a decimal satisfies
# too: these values are handed on as candidates, so they must look like nothing
# but an item number.
_SIDEWAYS_ITEM_RE = re.compile(r"^(?:\d{1,2}\.)?[A-Z]{1,2}\.\d{2}(?:\.(?:[A-Z]|\d{1,2}))?$")


def _layout_text(elements: Any) -> str:
    """The text of a layout, with tables stripped of their HTML."""
    return " ".join(re.sub(r"<[^>]+>", " ", _as_text(e.get("text")))
                    for e in elements or [] if isinstance(e, dict) and e.get("text"))


def _sideways_tokens(elements: Any) -> List[str]:
    return [t.strip(".-") for t in _SIDEWAYS_TOKEN_RE.findall(_layout_text(elements).upper())]


def _is_sideways_item(token: str) -> bool:
    """An item number that cannot be anything else: the dotted template with
    its letter group. An equipment code's bare XXNN shape is not enough on a
    strip read turned - "ST37" and "DN50" are a material and a pipe size."""
    return bool(_SIDEWAYS_ITEM_RE.match(token))


def sideways_item_numbers(elements: Any) -> List[str]:
    """Item numbers in a turned reading that cannot be anything else."""
    found: List[str] = []
    for token in _sideways_tokens(elements):
        if _is_sideways_item(token) and token not in found:
            found.append(token)
    return found


def _sideways_score(elements: Any) -> Tuple[float, bool]:
    """How much item-table content a reading holds, and whether it holds any.

    Item-shaped codes count most, the captions of an item table next, ordinary
    words a little - enough to prefer real text over noise when neither reading
    finds a code. A strip of horizontal text read turned produces short garbled
    fragments and scores next to nothing.
    """
    tokens = _sideways_tokens(elements)
    # The same test the candidates are taken with: a reading kept for the
    # codes it holds must hand those codes on.
    items = sum(1 for t in tokens if _is_sideways_item(t))
    captions = sum(1 for t in tokens if t in _SIDEWAYS_CAPTIONS)
    words = sum(1 for t in tokens
                if len(t) >= 3 and t.isalpha() and any(v in t for v in "AEIOU"))
    return items * 5 + captions * 3 + words * 0.1, bool(items or captions)


def read_sideways(crop: Image.Image, as_read: Any, tag: str,
                  directions: Optional[Tuple[str, ...]] = None) -> Tuple[Optional[dict], List[str]]:
    """Read `crop` turned on its side, and keep the reading if it found a table.

    Returns (reading | None, errors). `reading` is {"direction", "elements",
    "crop", "score"} for the best turned reading - kept only when it beats the
    crop read as it lies (`as_read`) and found item-table content at all.
    A reading that fails is returned as an error, not raised: this is a second
    look at a region that was already read, and losing it costs no more than
    never taking it. The exception is an OCR server that is not there - that
    is raised at once, exactly as the text regions do, rather than spending the
    rest of the retry schedule on a sheet that is going back on the queue.
    """
    directions = SIDE_STRIP_ROTATIONS if directions is None else directions
    baseline, _ = _sideways_score(as_read)
    best: Optional[dict] = None
    errors: List[str] = []
    for direction in directions:
        # PIL turns counter-clockwise for a positive angle.
        turned = crop.rotate(-90 if direction == "cw" else 90, expand=True)
        elements, meta = ocr_image(turned, tag=f"{tag}:{direction}", fallback=False)
        if not meta["ok"]:
            if _is_infrastructure_failure(meta.get("error")):
                raise ModelServerUnavailable(
                    f"OCR server unreachable while reading {tag} turned {direction}: "
                    f"{meta['error']}")
            errors.append(f"{direction}: {meta.get('error')}")
            continue
        score, relevant = _sideways_score(elements)
        if relevant and score > baseline and (best is None or score > best["score"]):
            best = {"direction": direction, "elements": elements, "crop": turned,
                    "score": round(score, 2)}
    return best, errors


def _is_tall(box: Any) -> bool:
    """Is this region the shape of a table turned to fit a narrow strip?"""
    if not ROTATED_TEXT_ASPECT:
        return False
    x1, y1, x2, y2 = (float(v) for v in box)
    width, height = x2 - x1, y2 - y1
    return width > 0 and height >= ROTATED_TEXT_ASPECT * width


def _without_images(value: Any) -> Any:
    """A stage record with its PIL images removed, so it can be stored as JSON."""
    if isinstance(value, dict):
        return {k: _without_images(v) for k, v in value.items() if k != "crop"}
    if isinstance(value, list):
        return [_without_images(v) for v in value]
    return value


# ─── The original file name ──────────────────────────────────────────────────
# Scans are often named after their drawing - "34-04-01-M-U4-501-003_B.tif" -
# which makes the name a free second opinion on the field that matters most. It
# is only ever that: the title block is the source, and a name that disagrees
# with it is reported, never followed.

_FILENAME_NUMBER_RE = re.compile(r"\d{2}\d{2}\d{2}[A-Z][A-Z0-9]{2}\d{3}")

# A leading file-naming tag — FSS / NSC / WCS — sits in front of the drawing
# number on this archive's scans ("NSC991780NES030"). It is a convention of how
# files are named, not part of the number, so it is dropped before the number is
# read or shown. Only stripped when a digit follows, so a group that merely
# begins with those letters for another reason is left alone.
_FILENAME_TAG_RE = re.compile(r"^(?:FSS|NSC|WCS)(?=\d)")


def drawing_number_in_filename(filename: Any) -> str:
    """The standard drawing number a file name spells, as 12 characters, or "".

    Recognised by the standard's own shape - in the name's separated groups
    first, then inside a run-together name. A leading FSS/NSC/WCS tag is removed
    first. This reads a name; it never decides a value.
    """
    text = unicodedata.normalize("NFKC", Path(_as_text(filename)).stem).upper()
    groups = [_FILENAME_TAG_RE.sub("", g) for g in re.split(r"[^A-Z0-9]+", text) if g]
    lengths = [n for _, n in DRAWING_NUMBER_SEGMENTS]
    for i in range(len(groups) - len(lengths) + 1):
        window = groups[i:i + len(lengths)]
        if [len(g) for g in window] == lengths \
                and _FILENAME_NUMBER_RE.fullmatch("".join(window)):
            return "".join(window)
    # A run-together number STARTS a group - on its own, or with a sheet
    # number and a revision run on ("340401MU4501003B"). Searching anywhere
    # inside a group read a date-stamped "20230101MA1234" as "230101MA1234".
    for group in groups:
        if DRAWING_NUMBER_CORE_LEN <= len(group) <= DRAWING_NUMBER_CORE_LEN + 4 \
                and _FILENAME_NUMBER_RE.fullmatch(group[:DRAWING_NUMBER_CORE_LEN]):
            return group[:DRAWING_NUMBER_CORE_LEN]
    return ""


def _grouped(flat: str) -> str:
    parts, pos = [], 0
    for _, n in DRAWING_NUMBER_SEGMENTS:
        parts.append(flat[pos:pos + n])
        pos += n
    return DRAWING_NUMBER_SEP.join(parts)


def display_number_from_filename(filename: Any) -> str:
    """The drawing number a file name spells, formatted NN-NN-NN-A-XX-NNN with a
    leading FSS/NSC/WCS tag removed, or "" when the name carries no standard
    number. This is the number the panel SHOWS; it never changes how a sheet is
    filed — the title block's reading stays the archive's key (see
    `drawing_number_in_filename`)."""
    named = drawing_number_in_filename(filename)
    return _grouped(named) if named else ""


def _drop_self_references(title_block: dict, text_structured: dict) -> List[dict]:
    kept, self_refs = drop_self_references(
        text_structured.get("reference_dwg") or [],
        title_block.get("drawing_number"),
        title_block.get("drawing_number_core"))
    if not self_refs:
        return []
    text_structured["reference_dwg"] = kept
    _log(f"[6+] dropped {len(self_refs)} self-reference(s)")
    return [make_warning(
        WarningCode.SELF_REFERENCE_REMOVED,
        f"the sheet listed itself among its own references "
        f"({', '.join(sorted(set(self_refs)))}); the row was removed",
        references=sorted(set(self_refs)))]


def filename_warnings(title_block: dict, source_filename: Any) -> List[dict]:
    """A warning when the file name names a different drawing than the sheet.

    Nothing is changed either way: the title block's reading stands, and the
    operator is shown both so they can decide which one the scan supports.
    """
    named = drawing_number_in_filename(source_filename)
    if not named or not title_block.get("is_readable", True):
        return []
    read = re.sub(r"[^A-Z0-9]", "", str(title_block.get("drawing_number_core")
                                         or title_block.get("drawing_number_raw") or "").upper())
    if not read or read == named:
        return []
    shown = _grouped(named)
    read_as = str(title_block.get("drawing_number") or "")
    return [make_warning(
        WarningCode.FILENAME_MISMATCH,
        f"the file name {_as_text(source_filename)!r} names drawing {shown}, but the title "
        f"block reads {read_as!r}; the title block's reading was kept",
        filename=_as_text(source_filename), filename_number=shown, read_number=read_as)]


def illegible_field_warnings(title_block: dict) -> List[dict]:
    """A warning for the secondary fields the model could not read.

    Only the three key fields make a sheet dirty. Any other field that is
    printed but illegible was left blank - or, for the contractor, answered
    with the closest known firm - and this is what tells a person to look.
    """
    fields = [f for f in title_block.get("illegible_fields") or [] if f not in KEY_FIELDS]
    if not fields or not title_block.get("is_readable", True):
        return []
    reason = str(title_block.get("unreadable_reason") or "").strip()
    params: Dict[str, Any] = {"fields": fields, "reason": reason}
    if "contractor" in fields:
        params["contractor"] = str(title_block.get("contractor") or "")
    return [make_warning(
        WarningCode.TITLE_BLOCK_FIELDS_ILLEGIBLE,
        f"title block field(s) printed but not legible: {', '.join(fields)}"
        + (f" ({reason})" if reason else ""), **params)]


def process_image(image_path: str, image: Optional[Image.Image] = None,
                  stem: Optional[str] = None,
                  known_contractors: Optional[List[str]] = None,
                  source_filename: Optional[str] = None,
                  is_pdf: bool = False):
    # PORT NOTE: `image` / `stem` are additions. The worker already holds the
    # decoded sheet in memory (pulled from MinIO), so re-reading it from disk
    # would be a pointless round trip. Called with a path only, this behaves
    # exactly as the notebook does. `source_filename` is the name the scan was
    # uploaded under - offered to the title block pass as a hint, and checked
    # against what it read. `is_pdf` is the one other addition: it only changes
    # the reason a title-block-less page is set aside under (see the dirty gate
    # at stage 2), never how the page is read.
    stem = stem or Path(image_path).stem
    run_dir = DEBUG_DIR / stem
    stages: Dict[str, Any] = _TimedStages()  # PORT NOTE: a dict - see the header
    warnings: List[str] = []

    # ---- Stage 0: load ----
    image = (image or Image.open(image_path)).convert("RGB")
    stages["0_input"] = {
        "path": image_path,
        "source_filename": source_filename,
        "size": list(image.size),
        "megapixels": round(image.size[0] * image.size[1] / 1e6, 2),
    }
    _log(f"[0] input {image.size}  ({stages['0_input']['megapixels']} MP)")

    # ---- Stage 1: detect and correct rotation ----
    image, orient_info = auto_orient(image)
    orient_info["saved"] = _save_debug(image, "01_oriented.png", run_dir)
    stages["1_orientation"] = orient_info
    _log(f"[1] rotation {orient_info.get('rotated_degrees_cw', 0)}deg cw  "
         f"ambiguous={orient_info.get('ambiguous')}  strip={orient_info.get('is_bottom_strip')}")

    # ---- Stage 2: YOLO on the corrected image ----
    detections = run_yolo(image)

    title_det, tb_status, tb_info = select_title_block(detections)
    text_crops = [d for d in detections if d["label"] != TITLE_BLOCK_LABEL]

    det_summary = []
    for i, d in enumerate(detections):
        w = int(d["box"][2] - d["box"][0])
        h = int(d["box"][3] - d["box"][1])
        entry = {
            "idx": i,
            "label": d["label"],
            "conf": round(d["conf"], 3),
            "box": [round(v, 1) for v in d["box"]],
            "crop_size": [w, h],
            "megapixels": round(w * h / 1e6, 2),
            "is_selected_title_block": d is title_det,
        }
        entry["saved"] = _save_debug(d["crop"], f"02_det{i:02d}_{d['label']}.png", run_dir)
        det_summary.append(entry)

    stages["2_detection"] = {
        "counts": {"text": len(text_crops),
                   "title_block": len(detections) - len(text_crops),
                   "total": len(detections)},
        "title_block_selection": {"status": tb_status, **tb_info},
        "detections": det_summary,
    }
    _log(f"[2] detections: {stages['2_detection']['counts']}  "
         f"title_block_selection={tb_status}")

    # No title block at all is the one detection outcome that is dirty: the
    # three key fields live in it, and there is nothing to read them from.
    if tb_status == "none":
        # A PDF whose first page carries no title block is "no engineering
        # drawing on the page" rather than "a scan whose title block was missed",
        # so it is set aside under its own reason and the panel names it «عدم
        # وجود نقشه مهندسی». Same detection; a different name for a different kind
        # of input.
        if is_pdf:
            return _dirty(stages, run_dir, "pdf_no_drawing",
                          "the first page of this PDF has no engineering drawing "
                          "(no title_block was detected)")
        return _dirty(stages, run_dir, "no_title_block",
                      "the detector found no title_block on this sheet")
    if tb_status == "no_overlap":
        # Two blocks that do not overlap used to reject the sheet. The detector
        # contradicting itself is not the same as the key fields being
        # unreadable, so the largest block - the one `select_title_block`
        # chose - is read, and a person is told the detector saw another.
        warnings.append(make_warning(
            WarningCode.CONFLICTING_TITLE_BLOCKS,
            f"title_block detections do not overlap (IoS < {TITLE_BLOCK_OVERLAP_MIN}); "
            f"the largest one was read: {tb_info}",
            selected_box=tb_info.get("selected_box"),
            rejected_box=tb_info.get("rejected_box")))
        _log("[2] conflicting title blocks - reading the largest")

    # ---- Stage 3: OCR the title block first (cheap; gates the rest) ----
    # Two modes, TITLE_BLOCK_MODE. In "image_only" this whole stage does not
    # happen: the vision model reads the block straight off one wide crop at
    # stage 6, so the title-block OCR and both neighbour-band OCRs — three model
    # calls per sheet — are skipped. In "ocr_text" it runs as it always has.
    tb_elements: List[dict] = []
    context_regions: List[dict] = []
    sideways_items: List[str] = []

    # ---- Parallel first-pass OCR (guide §4.1) ----
    # The title block, the neighbour bands and the text regions are independent
    # OCR calls, so they are run together up front and the loops below read the
    # cached results in their original order — the stage trace, the warnings and
    # the sideways decisions are produced exactly as in the sequential path, only
    # the waiting is shared. `_first_pass_ocr` falls back to a direct call for
    # anything not pre-run (image_only mode, or the flag off).
    _ocr_cache: dict = {}
    _bands_pre: List[dict] = (
        extract_title_neighbors(image, title_det["box"])
        if TITLE_BLOCK_MODE != "image_only" else [])
    if PIPELINE_PARALLEL_OCR:
        jobs: List[tuple] = []          # (key, crop, tag, fallback)
        if TITLE_BLOCK_MODE != "image_only":
            jobs.append(("title", title_det["crop"], "title_block", True))
            for b in _bands_pre:
                jobs.append((("band", b["name"]), b["crop"], f"band:{b['name']}", True))
        for i, d in enumerate(text_crops):
            jobs.append((("text", i), d["crop"], f"text#{i}", True))
        if len(jobs) > 1:
            results = ocr_many([(crop, tag, fb) for _, crop, tag, fb in jobs])
            _ocr_cache = {key: res for (key, *_), res in zip(jobs, results)}
            _log(f"[3/4] first-pass OCR ran {len(jobs)} crop(s) in parallel "
                 f"(max {OCR_PARALLEL})")

    def _first_pass_ocr(key, crop, tag, fallback=True):
        """The cached parallel result for this crop, or a plain OCR call."""
        hit = _ocr_cache.get(key)
        return hit if hit is not None else ocr_image(crop, tag=tag, fallback=fallback)

    if TITLE_BLOCK_MODE == "image_only":
        # Padded by a fraction of the WHOLE SHEET rather than of the box: a
        # title block is a few percent of an A0, so a box-relative margin
        # reaches nothing. That margin is what replaces the neighbour bands —
        # the item numbers and issue text they used to go and fetch are inside
        # it, and the model sees them in their real position rather than as a
        # separate labelled blob.
        title_image = crop_with_padding(
            image, title_det["box"],
            sheet_ratio=TITLE_BLOCK_IMAGE_PAD_RATIO,
            inward_boost=TITLE_BLOCK_PAD_INWARD,
            max_sheet_ratio=max(TITLE_BLOCK_PAD_MAX_SHEET,
                                TITLE_BLOCK_IMAGE_PAD_RATIO),
        )
        tb_meta = {"ok": True, "skipped": "image_only", "num_elements": 0,
                   "attempts": 0}
        # Recorded rather than omitted, so a stage trace stays comparable
        # between the modes and "where is stage 3" is answered by the trace.
        stages["3_ocr_title_block"] = {
            "mode": "image_only",
            "skipped": "the title block is read from the image at stage 6",
            "crop_size": list(title_image.size),
            "saved": _save_debug(title_image, "03_title_block_padded.png", run_dir),
        }
        _log(f"[3] skipped — image_only, crop {title_image.size} "
             f"({TITLE_BLOCK_IMAGE_PAD_RATIO:.0%} sheet padding)")
    else:
        title_image = title_det["crop"]
        tb_elements, tb_meta = _first_pass_ocr("title", title_image, "title_block")

        # Neighbour bands: geometric, since the detector has no class for the
        # satellite fields. Each is OCR'd at its own resolution, so enlarging the
        # search area costs nothing in title-block legibility. Built before the
        # parallel OCR pass above, reused here.
        context_regions = _bands_pre
        for b in context_regions:
            b["saved"] = _save_debug(b["crop"], f"03_band_{b['name']}.png", run_dir)

        for region in context_regions:
            elements, meta = _first_pass_ocr(
                ("band", region["name"]), region["crop"], f"band:{region['name']}")
            region["elements"] = elements
            region["meta"] = meta
            if not meta["ok"]:
                # A failed band is never fatal: only the title block gates the sheet.
                warnings.append(make_warning(
                    WarningCode.NEIGHBOUR_REGION_OCR_FAILED,
                    f"neighbour region {region['name']} OCR failed: {meta['error']}",
                    region=region['name']))
            _log(f"[3] band {region['name']}: ok={meta['ok']} "
                 f"elements={meta['num_elements']} box={region['box']}")

            # The strip beside the title block, read turned: the place item
            # tables are printed sideways. See `read_sideways`. Not for a band
            # the OCR could not read at all - turning it will not help.
            if meta["ok"] and region["name"] in SIDE_STRIP_BANDS and SIDE_STRIP_ROTATIONS:
                turned, errors = read_sideways(
                    region["crop"], elements, tag=f"band:{region['name']}")
                region["sideways"] = {"kept": turned["direction"] if turned else None,
                                      "score": turned["score"] if turned else None,
                                      "errors": errors}
                if turned:
                    turned["saved"] = _save_debug(
                        turned["crop"], f"03_band_{region['name']}_{turned['direction']}.png",
                        run_dir)
                    region["rotated"] = turned
                    found = sideways_item_numbers(turned["elements"])
                    sideways_items += [v for v in found if v not in sideways_items]
                    warnings.append(make_warning(
                        WarningCode.SIDEWAYS_TEXT_READ,
                        f"the {region['name']} band holds sideways text and was read turned "
                        f"{turned['direction']}; item number(s) seen: {found or 'none'}",
                        region=region["name"], direction=turned["direction"], items=found))
                _log(f"[3] band {region['name']} turned: kept="
                     f"{turned['direction'] if turned else None} errors={errors}")

        stages["3_ocr_title_block"] = {
            "mode": "ocr_text",
            "title_block": {"meta": tb_meta, "elements": tb_elements},
            "context_regions": _without_images(context_regions),
        }
    if not tb_meta.get("skipped"):
        _log(f"[3] title_block OCR: ok={tb_meta['ok']} elements={tb_meta['num_elements']} "
             f"attempts={tb_meta['attempts']} source={tb_meta.get('source')}")
    if tb_meta.get("source") == "vlm_fallback":
        warnings.append(make_warning(
            WarningCode.TITLE_BLOCK_VLM_FALLBACK,
            f"title block was read by the VLM fallback after OCR failed: "
            f"{tb_meta.get('ocr_error')}"))

    if not tb_meta["ok"]:
        # PORT NOTE: the notebook called every OCR failure dirty. A connection
        # or timeout error means the server was down, not that the sheet is
        # unreadable, so it is raised for retry instead of being filed as dirty.
        if _is_infrastructure_failure(tb_meta.get("error")):
            raise ModelServerUnavailable(
                f"OCR server unreachable while reading the title block: "
                f"{tb_meta['error']}")
        # Nor is a title block the OCR could not read a title block nobody can
        # read. The structuring model holds the image and reads it at stage 6 on
        # its own - exactly what image_only mode always does - and only if IT
        # cannot read a key field is the sheet dirty.
        tb_elements = []
        warnings.append(make_warning(
            WarningCode.TITLE_BLOCK_OCR_FAILED,
            f"title block OCR failed ({tb_meta.get('error')}); the title block was read "
            f"from its image alone", error=tb_meta.get("error")))
        _log("[3] title block OCR failed - stage 6 reads the image alone")

    # ---- Stage 4: OCR the text regions ----
    # The per-region OCR was run in the parallel pass above (guide §4.1); this
    # loop reads the cached results in order and does the same bookkeeping.
    text_ocr, all_layout_elements = [], []
    for i, d in enumerate(text_crops):
        elements, meta = _first_pass_ocr(("text", i), d["crop"], f"text#{i}")
        all_layout_elements.extend(elements)
        record = {"region_idx": i, "label": d["label"],
                  "box": [round(v, 1) for v in d["box"]],
                  "meta": meta, "elements": elements}
        if not meta["ok"]:
            # Same rule as the title block above, and for the same reason: a
            # region the server never saw is not an unreadable region. When the
            # OCR container dies after the title block succeeded, every text
            # region fails with a connection error and the sheet would commit
            # as `ready` with an intact title block, an empty text structure
            # and nothing but warnings to show for it - indistinguishable, in
            # the panel, from a sheet that simply had no text. The whole sheet
            # goes back on the queue instead.
            if _is_infrastructure_failure(meta.get("error")):
                raise ModelServerUnavailable(
                    f"OCR server unreachable while reading text region #{i}: "
                    f"{meta['error']}")
            # Failed text regions are skipped, not fatal. The placeholder keeps
            # the failure visible in the debug output but is not sent to the LLM.
            record["elements"] = [meta["failure_element"]]
            warnings.append(make_warning(
                WarningCode.TEXT_REGION_OCR_FAILED,
                f"text region #{i} OCR failed: {meta['error']}", region=i))
        elif SIDE_STRIP_ROTATIONS and _is_tall(d["box"]):
            # A region much taller than it is wide is the shape of a table
            # turned to fit a strip. Its turned reading goes to stage 5 beside
            # the original, marked, so the text pass can find the item numbers
            # in it and hand them on to the title block pass.
            turned, errors = read_sideways(d["crop"], elements, tag=f"text#{i}")
            record["sideways"] = {"kept": turned["direction"] if turned else None,
                                  "score": turned["score"] if turned else None,
                                  "errors": errors}
            if turned:
                marked = [dict(e, rotated=turned["direction"])
                          for e in turned["elements"] if isinstance(e, dict)]
                all_layout_elements.extend(marked)
                record["rotated_elements"] = marked
                found = sideways_item_numbers(marked)
                # Candidates, like the strip beside the title block: the text
                # pass is shown them, but a candidate is what the title block
                # pass has to rule out before dropping.
                sideways_items += [v for v in found if v not in sideways_items]
                warnings.append(make_warning(
                    WarningCode.SIDEWAYS_TEXT_READ,
                    f"text region #{i} holds sideways text and was read turned "
                    f"{turned['direction']}", region=i, direction=turned["direction"],
                    items=found))
        text_ocr.append(record)
        flag = "  [!] needs_tiling" if meta.get("needs_tiling") else ""
        if meta.get("source") == "vlm_fallback":
            warnings.append(make_warning(
                WarningCode.TEXT_REGION_VLM_FALLBACK,
                f"text region #{i} was read by the VLM fallback after OCR failed: "
                f"{meta.get('ocr_error')}", region=i))
        _log(f"[4] text#{i}: {meta['orig_megapixels']}MP scale={meta['scale']} "
             f"ok={meta['ok']} elements={meta['num_elements']} "
             f"source={meta.get('source')}{flag}")

    stages["4_ocr_text"] = {
        "regions": text_ocr,
        "total_elements": len(all_layout_elements),
        "failed": [r["region_idx"] for r in text_ocr if not r["meta"]["ok"]],
        "vlm_fallback": [r["region_idx"] for r in text_ocr
                         if r["meta"].get("source") == "vlm_fallback"],
        "needs_tiling": [r["region_idx"] for r in text_ocr if r["meta"].get("needs_tiling")],
        "sideways": [r["region_idx"] for r in text_ocr if r.get("rotated_elements")],
    }

    # ---- Stage 5: structure the text content ----
    if all_layout_elements:
        text_structured, text_meta = structure_text_only(all_layout_elements)
    else:
        # deep-ish copy: dict() would share the empty lists with the global
        text_structured = {k: list(v) for k, v in EMPTY_TEXT_STRUCTURE.items()}
        text_meta = {"ok": True, "skipped": True}
    stages["5_text_structured"] = {"result": text_structured, "meta": text_meta}
    _log(f"[5] text_structured: bom={len(text_structured['bill_of_material'])} "
         f"rev={len(text_structured['revision_list'])} "
         f"ref={len(text_structured['reference_dwg'])} "
         f"other={len(text_structured['other_texts'])} "
         f"invalid_refs={len(text_meta.get('invalid_references', []))}")

    if not text_meta["ok"]:
        # An empty structure that came from a failed pass is, once stored,
        # indistinguishable from a sheet that genuinely carried no BOM, no
        # revision table and no references - and nothing downstream would ever
        # learn that the extraction had been attempted and lost. That is the
        # one outcome this stage must never produce, because the sheet is then
        # filed `ok`, pushed to the graph and the vector index, and never comes
        # back. An unreachable structuring server is requeued like any other
        # infrastructure fault; anything else at least leaves the sheet flagged
        # for a human rather than passing as a clean success.
        if _is_infrastructure_failure(text_meta.get("error")):
            raise ModelServerUnavailable(
                f"structuring server unreachable while structuring the text "
                f"regions: {text_meta['error']}")
        warnings.append(make_warning(
            WarningCode.TEXT_STRUCTURING_FAILED,
            f"text structuring failed after "
            f"{text_meta.get('attempts')} attempts, so the bill of "
            f"material, revision list and references of this sheet "
            f"are missing: {text_meta.get('error')}",
            attempts=text_meta.get('attempts')))

    # Item numbers read in the sideways strip beside the title block join the
    # text pass's candidates. The title block pass is shown the turned strip as
    # well, but a candidate is something it has to positively rule out before
    # dropping - and these are exactly the values it used to miss.
    if sideways_items:
        text_structured["item_number"] = clean_item_numbers(
            [*(text_structured.get("item_number") or []), *sideways_items])

    # ---- Stage 6: structure the title block ----
    # The bands are passed as SEPARATE labelled inputs rather than being merged
    # into one element list, so the model knows which content is inside the
    # title block and which is merely next to it.
    # Stage 5 ran before this one, so anything it read in the far-off text
    # regions is already available - no extra call, no extra image.
    item_candidates = (text_structured or {}).get("item_number") or []
    if item_candidates:
        _log(f"[6] carrying {len(item_candidates)} item candidate(s) from the "
             f"text regions: {item_candidates[:8]}")

    # `title_image` is the tight detector crop in ocr_text mode and the wide
    # padded one in image_only; `tb_elements` and `context_regions` are empty in
    # image_only, so the same call covers both and the prompt simply receives
    # fewer parts.
    title_structured, title_meta = structure_title_block(
        tb_elements, title_image, context_regions,
        item_candidates=item_candidates,
        known_contractors=known_contractors,
        source_filename=source_filename)
    stages["6_title_block_structured"] = {"result": title_structured, "meta": title_meta}
    _log(f"[6] readable={title_structured.get('is_readable')} "
         f"drawing_number={title_structured.get('drawing_number')!r} "
         f"sheet={title_structured.get('sheet_number')!r} "
         f"({title_structured.get('drawing_number_status')}) "
         f"rev={title_structured.get('revision')!r} "
         f"illegible={title_structured.get('illegible_fields')} "
         f"items={title_structured.get('item_number')}")

    if not title_meta["ok"] and _is_infrastructure_failure(title_meta.get("error")):
        # This check has to come BEFORE the readability gate below. When all
        # attempts raise, `structure_title_block` never sees a payload, so the
        # validator fills in the defaults and `is_readable` comes back false -
        # which reads exactly like "the model looked at the crop and could not
        # make it out". Filing that as dirty sends a perfectly good A0 sheet to
        # a human to re-scan because vLLM happened to be restarting. Same rule
        # as the title block OCR at stage 3: the sheet is fine, the server is
        # not, so it is requeued rather than condemned.
        raise ModelServerUnavailable(
            f"structuring server unreachable while reading the title block: "
            f"{title_meta['error']}")

    # A cover sheet whose title cell the model called illegible rather than
    # empty: the one key field that has somewhere else to be read from. The
    # title printed large on the body is looked for before the sheet is set
    # aside for it - and the title that is found is a warning for a person to
    # review, since it did not come from the title block.
    illegible = list(title_structured.get("illegible_fields") or [])
    if all_layout_elements and [f for f in KEY_FIELDS if f in illegible] == ["description"]:
        recovered, recovery_meta = recover_sheet_title(all_layout_elements)
        stages["6b_title_recovery"] = {
            "triggered_by": "description named illegible",
            "recovered": recovered,
            "meta": recovery_meta,
        }
        if recovered:
            # Re-validated without the old verdict: `is_readable: false` beside
            # an emptied list reads, by the old-answer rule, as "all illegible".
            revalidate = {k: v for k, v in title_structured.items()
                          if k not in ("is_readable", "unreadable_reason")}
            title_structured, _ = validate_title_block({
                **revalidate, "description": recovered,
                "illegible_fields": [f for f in illegible if f != "description"]})
            warnings.append(make_warning(
                WarningCode.TITLE_RECOVERED_FROM_BODY,
                f"the title block's title could not be read, so the title was read from "
                f"the sheet body instead: {recovered!r}", title=recovered))
            _log(f"[6b] title cell illegible - recovered from the sheet body: {recovered!r}")

    # A sheet with no drawing number at all cannot be filed, however few other
    # fields are missing: the archive is organised by that number. Set aside for
    # a person rather than filed under a made-up name. This gate is early, before
    # the title-recovery call below: a sheet with no number is going to a human
    # whatever its title, so it should not spend a model call first. The rest of
    # the key-field verdict waits until after recovery (see `_key_field_verdict`).
    if DIRTY_ON_UNREADABLE_TITLE_BLOCK and not str(
            title_structured.get("drawing_number") or "").strip():
        return _dirty(stages, run_dir, "no_drawing_number",
                      f"no drawing number was found in the title block after "
                      f"{title_meta.get('attempts')} attempt(s)")

    # Rule failures are not recorded here. They are judged once, at the end, on
    # the output as it will be stored — see `final_rule_checks` — because the
    # final correction pass can still change what they are judged on.
    title_problems = list(title_meta["problems"] or [])

    # ---- Stage 6b: recover the title of a cover sheet ----
    # Runs only when the title block's own title cell came back blank or holding
    # the word "TITLE" — the signature of a sheet that opens a set and prints
    # its real title large across the drawing body. Placed AFTER the dirty gates
    # on purpose: a sheet already headed for a human should not spend a model
    # call first.
    if all_layout_elements and _is_placeholder_title(title_structured.get("description")):
        placeholder = title_structured.get("description")
        recovered, recovery_meta = recover_sheet_title(all_layout_elements)
        stages["6b_title_recovery"] = {
            "triggered_by": placeholder,
            "recovered": recovered,
            "meta": recovery_meta,
        }
        if recovered:
            title_structured["description"] = recovered
            # Recorded even on success: the title did not come from the title
            # block, and anyone auditing this document should know that.
            warnings.append(make_warning(
                WarningCode.TITLE_RECOVERED_FROM_BODY,
                f"the title block carried no usable title ({placeholder!r}), so the "
                f"title was read from the sheet body instead: {recovered!r}",
                title=recovered))
            _log(f"[6b] recovered title from the sheet body: {recovered!r}")
        else:
            warnings.append(make_warning(
                WarningCode.TITLE_MISSING,
                f"the title block carried no usable title ({placeholder!r}) and none "
                f"could be read from the sheet body after "
                f"{recovery_meta['attempts']} attempts"))
            _log(f"[6b] no title found on the sheet body "
                 f"({recovery_meta['attempts']} attempts)")

    # ---- The content gate: how many key fields the sheet yielded ----
    # Counted over the four fields that are a sheet's identity (drawing number,
    # item number, description, revision), AFTER title recovery has had its
    # chance so a recovered title is not counted missing. How many were not
    # found decides the sheet's fate — the rule the archive runs on now
    # (warnings.xlsx, «فیلد کلیدی پیدا نشد»):
    #   0 missing     filed, clean.
    #   1 to 3        filed, with a key_field_missing warning for a person to
    #                 settle (نیازمند بررسی).
    #   4 (all four)  no identity to trust at all — set aside (کنار گذاشته شده).
    # (A blank drawing number was already set aside above; a blank revision or
    # item number is legitimate and does not count — see `_missing_key_fields`.)
    missing_key = _missing_key_fields(title_structured)
    if DIRTY_ON_UNREADABLE_TITLE_BLOCK and len(missing_key) >= len(VERDICT_KEY_FIELDS):
        reason = (title_structured.get("unreadable_reason")
                  or "the model reported it could not read them")
        return _dirty(stages, run_dir, "title_block_unreadable",
                      f"none of the four main fields "
                      f"({', '.join(VERDICT_KEY_FIELDS)}) could be identified - {reason}")

    # A drawing number whose length is outside the archive's range is not a real
    # one; it is set aside rather than filed (warnings.xlsx row). A number the
    # right length but off the numbering standard is a warning, not this — judged
    # later in `final_rule_checks`.
    char_count = _drawing_number_char_count(title_structured.get("drawing_number"))
    if DIRTY_ON_UNREADABLE_TITLE_BLOCK and char_count and not (
            DRAWING_NUMBER_MIN_CHARS <= char_count <= DRAWING_NUMBER_MAX_CHARS):
        return _dirty(stages, run_dir, "drawing_number_length",
                      f"the drawing number {title_structured.get('drawing_number')!r} "
                      f"has {char_count} characters; the archive's run "
                      f"{DRAWING_NUMBER_MIN_CHARS} to {DRAWING_NUMBER_MAX_CHARS}")

    # One to three key fields missing on an otherwise-filed sheet: kept, with a
    # warning for a person to settle. All four was set aside above.
    if missing_key:
        warnings.append(make_warning(
            WarningCode.KEY_FIELD_MISSING,
            f"{len(missing_key)} key field(s) were not found and left for review: "
            f"{', '.join(missing_key)}",
            fields=list(missing_key)))

    # ---- Rule-based corrections, before the model gets a second look ----
    # Everything here is a decision code can make exactly, so it is made here
    # rather than asked for: a deterministic fix is cheaper than a prompt, it
    # cannot regress between runs, and it leaves the model a cleaner input.
    #
    # What is deliberately NOT here any more: filling an empty revision box from
    # the revision table. An empty REV box is how a first issue is printed, and
    # the revision is the title block's to say - never another table's.

    # A sheet cannot reference itself. This is the first point the comparison
    # can be made — references are read at stage 5 and the sheet's own number is
    # not known until stage 6. It is made again after the final pass, which can
    # resolve an abbreviated row to exactly this sheet.
    warnings.extend(_drop_self_references(title_structured, text_structured))

    # ---- Stage 6c: the final correction pass ----
    corrections, refine_meta = refine_extraction(title_structured, text_structured)
    stages["6c_extraction_refine"] = {
        "corrections": corrections,
        "meta": refine_meta,
    }
    # Snapshotted before 6c and put through the same repair the stored list
    # gets, so an item that merely gained its dots does not read as one the
    # final pass found. Taken here rather than inside the branch below: a
    # skipped or failed refine still has to leave this defined, and with the
    # list unchanged it correctly yields nothing added.
    before_items, _ = normalize_item_numbers(text_structured.get("item_number"))
    if refine_meta.get("skipped"):
        _log(f"[6c] refine skipped — {refine_meta['skipped']}")
    elif refine_meta["ok"]:
        # Applied as a diff. The pass returns only what it changed, so a field
        # it did not touch cannot be overwritten by a payload echoed back
        # incompletely — which is the failure mode of trusting a whole object.
        # Every change it makes is reported: the final model altered the sheet,
        # and that is exactly what an operator is asked to look at.
        warnings.extend(apply_refine_corrections(
            title_structured, text_structured, corrections))
        _log(f"[6c] refined: {', '.join(refine_meta['changed']) or 'nothing changed'}")
        for note in refine_meta.get("notes") or []:
            _log(f"[6c] note: {note}")
    else:
        # Never fatal, and never destructive: the extraction stands as it was.
        # This pass can improve the sheet or leave it alone, and has no third
        # option.
        warnings.append(make_warning(
            WarningCode.REFINE_FAILED,
            f"the extraction could not be refined after "
            f"{refine_meta['attempts']} attempt(s) ({refine_meta['error']}); "
            f"the sheet is as first extracted", attempts=refine_meta["attempts"]))
        _log(f"[6c] refine failed — {refine_meta['error']}")

    after_refine = _drop_self_references(title_structured, text_structured)
    if after_refine:
        warnings.extend(after_refine)
        # The final pass's warning recorded the list it wrote; the list stored
        # is now one row shorter, and rejecting that warning compares against
        # what is stored.
        for warning in warnings:
            if warning["code"] == WarningCode.REFINE_REFERENCES_CORRECTED:
                for op in warning.get("undo") or []:
                    if op.get("key") == "reference_dwg":
                        op["after"] = list(text_structured.get("reference_dwg") or [])

    # ---- Deterministic repairs, before anything judges the result ----
    # Both rewrite what will be stored, and both say so. They run after 6c so
    # the values that pass recovered are repaired too, and before the rule
    # checks so a value repaired here is not also reported as broken.
    warnings.extend(repair_item_numbers(title_structured, text_structured))
    warnings.extend(canonicalize_contractor(title_structured, known_contractors))

    added_items = [v for v in (text_structured.get("item_number") or [])
                   if v not in before_items]

    # ---- The rules, judged on what will actually be stored ----
    warnings.extend(final_rule_checks(
        title_structured, text_structured,
        title_problems=title_problems,
        title_attempts=title_meta.get("attempts"),
        extra_items=added_items,
        invalid_revision_codes=text_meta.get("invalid_revision_codes") or []))
    warnings.extend(illegible_field_warnings(title_structured))
    warnings.extend(filename_warnings(title_structured, source_filename))

    final = {
        "text_structured": text_structured,
        "title_block_structured": title_structured,
        "warnings": warnings,
    }

    result = {"status": "ok", "final": final, "stages": stages,
              "_image": image, "_detections": detections}

    if SAVE_DEBUG:
        run_dir.mkdir(parents=True, exist_ok=True)
        with open(run_dir / "stages.json", "w", encoding="utf-8") as f:
            json.dump({"status": "ok", "final": final, "stages": stages},
                      f, ensure_ascii=False, indent=2)

    if warnings:
        _log(f"[!] {len(warnings)} warning(s): {warnings}")
    return result
