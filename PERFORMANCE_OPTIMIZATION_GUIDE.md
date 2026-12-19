# Making each document process faster

A guide to every change that can shorten the time it takes the pipeline to read one sheet,
explained in plain language. Each solution says **what it is, why it helps, how to do it,
what you gain, and what can go wrong**.

> **About the numbers.** The gains below are estimates based on how the code works, not
> measurements on your hardware. Before and after every change, look at the per-stage
> timings the worker already records (`app/services/runs.py` → the monitoring / runs pages)
> so you know what actually got faster.

---

## Contents

0. [How a sheet is processed today, and why it is slow](#0-how-a-sheet-is-processed-today-and-why-it-is-slow)
1. [Configuration-only fixes (no code change)](#1-configuration-only-fixes-no-code-change)
2. [Retries and timeouts](#2-retries-and-timeouts)
3. [Merging and removing stages](#3-merging-and-removing-stages)
4. [Running work in parallel inside one sheet](#4-running-work-in-parallel-inside-one-sheet)
5. [Changing the OCR model](#5-changing-the-ocr-model)
6. [Changing or tuning the LLM (structuring model)](#6-changing-or-tuning-the-llm-structuring-model)
7. [Changing or tuning the detector](#7-changing-or-tuning-the-detector)
8. [Image handling, storage and CPU work](#8-image-handling-storage-and-cpu-work)
9. [Hardware and scaling](#9-hardware-and-scaling)
10. [Protecting accuracy while you speed things up](#10-protecting-accuracy-while-you-speed-things-up)
11. [Priority table](#11-priority-table)
12. [Suggested order of work](#12-suggested-order-of-work)

---

## 0. How a sheet is processed today, and why it is slow

One sheet goes through these steps, **strictly one after another**
([backend/app/pipeline/core.py](backend/app/pipeline/core.py), function `process_image`):

| # | Step | Model calls |
|---|------|-------------|
| 1 | Orientation check: the full sheet is sent to the detector | 1 detector |
| 2 | Region detection: the full sheet is sent to the detector **again** | 1 detector |
| 3 | OCR of the title block | 1 OCR |
| 3 | OCR of the band above and the band left of the title block | 2 OCR |
| 3 | The left band read again, turned clockwise and counter-clockwise | 2 OCR |
| 4 | OCR of every text region | N OCR |
| 4 | Every tall text region read again, turned both ways | 2 OCR per tall region |
| 5 | Text structuring (BOM, revisions, references) | 1 LLM |
| 6 | Title block structuring (with several images attached) | 1 LLM |
| 6b | Recover the title from the sheet body (sometimes) | 0–1 LLM |
| 6c | "Refine" pass over the whole result | 1 LLM |
| – | Save a straightened copy of the sheet (big PNG) and move files in MinIO | CPU / disk |

That is about **12 + N model calls per sheet when nothing fails**, and each call waits for
the previous one to finish.

The five main reasons it is slow:

1. **One sheet at a time, in the whole system.** `WORKER_CONCURRENCY=1` and one worker
   replica. The GPUs are idle most of the time, waiting for the next request.
2. **No parallel work inside a sheet.** OCR calls that don't depend on each other still
   wait in a line.
3. **Retries are slow.** A single bad crop can wait up to about 14 minutes (3 OCR tries × 180 s,
   plus a 300 s fallback). A single LLM stage can wait up to 36 minutes (240 + 480 + 1440 s).
4. **Extra passes run on every sheet**: sideways reads, the refine pass, and separate OCR
   of neighbour bands.
5. **The model servers aren't tuned**: llama.cpp has no parallel slots configured, all four
   models share every GPU, and the detector receives the full 100+ megapixel scan twice.

---

## 1. Configuration-only fixes (no code change)

These only touch [deployment/docker-compose.yml](deployment/docker-compose.yml) and `.env`.
Start here.

### 1.1 Make sure the OCR model actually runs on the GPU

**What it is.** llama.cpp decides how many model layers to put on the GPU with the `-ngl`
flag. The compose file doesn't set it.

**Why it matters.** Depending on the llama.cpp version, a missing `-ngl` can mean some
or all of the model runs on the **CPU**. OCR on CPU is several times slower and gives no error;
everything still looks "healthy".

**How to check.**
```bash
docker compose logs llama | grep -i offload
# good:  "offloaded 29/29 layers to GPU"
# bad:   "offloaded 0/29 layers to GPU"
```

**How to fix.** Add `-ngl 99` (meaning "put every layer on the GPU") to the `llama` command.

**Gain.** Huge if it was on CPU (several times faster OCR). Zero if it already was on GPU.
**Risk.** None.

---

### 1.2 Let the OCR server handle several requests at once

**What it is.** llama.cpp serves requests through "slots". Without `--parallel`, it may
process only one image at a time, so a second request just waits.

**How to fix.** In the `llama` service:
```yaml
command: >
  --model /models/dotsmocr-1.8b-bf16.gguf
  --mmproj /models/mmproj-dotsmocr-bf16.gguf
  --alias model --host 0.0.0.0 --port 8080
  -ngl 99
  --parallel 8
  --ctx-size 262144        # 8 slots × 32768 tokens each (OCR_CTX_TOKENS is 32000)
  --cont-batching
  --flash-attn on          # older builds use plain "--flash-attn" / "-fa"
```
`--ctx-size` is shared between the slots, so it must be roughly *slots × context per request*.
If GPU memory runs out, lower `--parallel` (for example to 4) and `--ctx-size` with it.

**Gain.** This is what lets solutions 1.3 and 4.x pay off. On its own it changes nothing,
because today only one request is ever sent at a time.
**Risk.** Low; watch GPU memory.

---

### 1.3 Process several sheets at the same time

**What it is.** The pipeline worker runs one sheet at a time (`WORKER_CONCURRENCY=1`,
`replicas: 1`).

**Why it matters.** vLLM and llama.cpp are built to batch many requests together. With one
request at a time they work at a small fraction of their capacity.

**How to fix.**
```bash
# .env
WORKER_CONCURRENCY=4      # start at 4, then try 6 or 8
```
or run more worker containers: `docker compose up -d --scale worker=4`.

**Gain.** About **3–6× more sheets per hour**. The time for *one* sheet stays roughly the same,
but the queue empties much faster. For an archive of 800,000 sheets this is the most important
number.
**Risk.** Each sheet holds a full-resolution image in memory (several hundred MB), so check
worker RAM. Raise it step by step and watch GPU memory and errors.

---

### 1.4 Give each model its own GPU

**What it is.** Today `count: all` gives **every** GPU to **all four** model servers, and vLLM
reserves 85% of GPU memory. They fight over the same card.

**How to fix.** Pin each service to specific cards, for example:
```yaml
vllm:      device_ids: ['0']        # or ['0','1'] with --tensor-parallel-size 2
llama:     device_ids: ['1']
embedding: device_ids: ['2']
detector:  device_ids: ['2']        # small; can share with embedding
```
(Inside `deploy.resources.reservations.devices`, replacing `count: all`.)

**Gain.** Less waiting on a busy GPU, and more predictable speed. Often 20–50%.
**Risk.** Needs enough GPUs. With only one GPU, lower vLLM's `--gpu-memory-utilization`
so the others have room.

---

### 1.5 Turn on prefix caching in vLLM

**What it is.** Every structuring call starts with the same long system prompt (drawing number
rules, examples, and so on). With `--enable-prefix-caching`, vLLM remembers the processed
prompt and skips re-reading it on the next call.

**How to fix.** Add `--enable-prefix-caching` to the `vllm` command (it is the default in
recent vLLM versions, so it does no harm to set it explicitly).

**Gain.** Faster start of each LLM answer; typically 10–30% off structuring calls.
**Risk.** None.

---

### 1.6 Switch off optional passes with flags

Some extra work can be switched off with environment variables, without touching code:

| Flag | What it switches off | Calls saved per sheet |
|------|----------------------|-----------------------|
| `SIDE_STRIP_ROTATIONS=` (empty) | Turned re-reads of the left band | 2 OCR |
| `ROTATED_TEXT_ASPECT=0` | Turned re-reads of tall text regions | 2 OCR per tall region |
| `EXTRACTION_REFINE_ENABLED=false` | Stage 6c refine pass | 1 LLM |
| `OCR_VLM_FALLBACK_ENABLED=false` | Fallback read by the LLM when OCR fails | up to 1 LLM per failed crop |
| `TITLE_BLOCK_MODE=image_only` | Title block OCR + both band OCRs (+ turned reads) | 3–5 OCR |

**Gain.** Together, up to 40–60% fewer model calls.
**Risk.** **Each of these was added to fix an accuracy problem.** Switch them off only after
testing on a sample of sheets (see section 10). The smarter options in section 3 keep most of
the accuracy while still saving time.

---

## 2. Retries and timeouts

### How retries work today

There are three layers of retry:

1. **Inside each call**: every OCR and LLM call is tried up to 3 times, at increasing
   temperature (`OCR_TEMPERATURE_SCHEDULE`, `STRUCT_TEMPERATURE_SCHEDULE`). A timeout or a
   connection error also counts as a failed try and is simply tried again.
2. **Fallbacks**: when OCR gives up, the LLM reads the same crop (`OCR_VLM_FALLBACK`).
3. **The whole sheet**: when a model server is unreachable, Celery runs the entire sheet again
   later (`PIPELINE_OUTAGE_MAX_ATTEMPTS=3`), **starting from zero**.

The OpenAI client's own automatic retries are already off (`max_retries=0`), so all of this is
the pipeline's own loops.

### 2.1 Stop retrying when the server is down; fail at once

**The problem.** If the OCR or LLM server is down or hangs, each call waits the full timeout
(180 s for OCR, 240 → 480 → 1440 s for the LLM) **three times** before the code finally decides
"the server is unreachable" and requeues the sheet.

**The fix.** In the retry loops (`ocr_image`, `_vlm_fallback_ocr`, `structure_text_only`,
`structure_title_block`, `recover_sheet_title`, `refine_extraction`), check the error type. A
connection error or timeout should **raise `ModelServerUnavailable` immediately** instead of
`continue`:

```python
import openai

except (openai.APIConnectionError, openai.APITimeoutError) as exc:
    # The server is not there: trying again in the same second will not help.
    raise ModelServerUnavailable(f"{tag}: {exc}") from exc
except Exception as exc:
    last_error = ...          # a real content problem: keep the normal retry
    continue
```

**Gain.** An outage no longer costs 10–70 minutes per sheet before it is noticed; it costs
seconds. The sheet goes back on the queue and is retried by Celery's existing backoff.
**Risk.** Low. The existing task-level retry already handles `ModelServerUnavailable`.

### 2.2 Keep content retries, but fewer and shorter

**The problem.** A content retry (the model answered, but the answer was bad JSON, repeated
itself, or broke a format rule) is useful, but three attempts with very long timeouts is a lot.

**The fix.**
- Reduce the schedules to **2 attempts**: `OCR_TEMPERATURE_SCHEDULE=0.0,0.3` and
  `STRUCT_TEMPERATURE_SCHEDULE=0.0,0.4`.
- Make the timeouts match reality. Look at the run history for the slowest *successful* call
  (the 99th percentile) and set the timeout a little above it. For example
  `OCR_TIMEOUT_SECONDS=90`, `STRUCT_TIMEOUT_SECONDS=120`, `STRUCT_TIMEOUT_MULTIPLIERS=1,2`.

**Gain.** Worst-case sheets go from tens of minutes to a few minutes.
**Risk.** Medium. A few genuinely hard sheets that only succeeded on attempt 3 will now get a
warning or go to the review queue. Measure how often attempt 3 succeeds today before cutting it.

### 2.3 Cap the OCR answer length and stop repeating answers early

**The problem.** OCR is allowed `max_tokens=8000`. When the model gets stuck repeating a line
(a known failure on drawings), it keeps generating until it has written all 8000 tokens. Only
**then** does `check_ocr_output` notice the repetition, throw the answer away, and retry.

**The fix (two options).**
- **Simple:** lower `OCR_RESERVED_OUTPUT_TOKENS` to what real crops need (check `completion_tokens`
  in the stage output; probably 2000–4000).
- **Better:** call the OCR with `stream=True`, check `_repetition_ratio` on the text every few
  hundred characters, and **cancel the request as soon as it starts repeating**.

Also give LLM calls a `max_tokens` (`_call_struct` currently sets none), so a runaway answer
can't run until the timeout.

**Gain.** A bad OCR attempt costs a few seconds instead of a minute or more.
**Risk.** Low, as long as the limit is above what real crops need.

### 2.4 Don't redo finished work when a sheet is retried

**The problem.** When a sheet is requeued (for example vLLM restarted during stage 6), the next
attempt starts again from detection. Every OCR call is repeated, even though it already
succeeded.

**The fix.** Save each stage's result as it finishes, in Redis or a JSON column keyed by the
revision id. On a retry, load the saved stages and continue from the first one that is missing.

**Gain.** Retries after an outage cost one stage instead of the whole sheet.
**Risk.** Medium. Clear the saved results when the sheet is reprocessed on purpose
(retry endpoint, re-ingest).

### 2.5 Check model health once, not on every call

**The idea.** Before starting a sheet, make one quick `GET /health` call to each model
server. If any is down, requeue immediately without loading the 100 MP image or doing any work.
The API already runs these health checks (`app/services/health.py`), so the code exists.

**Gain.** No wasted work during outages.
**Risk.** None.

---

## 3. Merging and removing stages

### 3.1 Don't call the detector twice

**The problem.** The detector runs once to find the orientation (`auto_orient`), then again on
the turned image. Most sheets **don't need turning**, so the second call runs on exactly the
same image and returns the same boxes.

**The fix.**
- If the orientation check rotated by 0°: **reuse its boxes** (just build the crops).
- If it rotated by 90°, 180° or 270°: **rotate the boxes with simple math** instead of
  calling the detector again. For a clockwise turn of an image of width W and height H, a point
  (x, y) moves to (H − y, x). Apply that to both corners of each box.

**Gain.** One full-size PNG encode plus one detector call saved on every sheet (often 5–20
seconds on an A0 scan).
**Risk.** Low. On rotated sheets the boxes may differ by a few pixels from a fresh detection;
check this on a handful of rotated sheets.

### 3.2 Read the title block and its neighbours in one OCR call

**The problem.** In `ocr_text` mode the title block, the band above it, and the band left of it
are three separate OCR calls on three overlapping crops (the bands deliberately overlap the
title block).

**The fix.** Make **one** crop covering the title block plus both bands, and OCR it once.
dots.mocr returns a bounding box for every text element, so the code can still tell
which text came from the block and which from the bands, by checking where each box falls.

**Gain.** 2 OCR calls saved per sheet.
**Risk.** Medium. The bigger crop is shrunk more to fit the OCR's pixel budget, so small text may
get harder to read. Try it on a sample first.

### 3.3 Merge text structuring (stage 5) and title block structuring (stage 6)

**The problem.** Two separate LLM calls. Stage 6 also has to wait for stage 5 to finish,
because it uses the item number candidates stage 5 found.

**The fix.** One LLM call that receives the text-region OCR, the title block OCR and the title
block image, and returns **both** JSON objects (`text_structured` and `title_block`) in one
answer. The "wait for item candidates" problem disappears, because the model sees everything
at once.

**Gain.** 1 LLM call saved, and the time stage 6 spends waiting for stage 5 goes away.
**Risk.** Medium–high. A longer prompt and a bigger answer, and the existing validation and
retry feedback must handle both parts. This needs a careful accuracy comparison (section 10).

### 3.4 Run the refine pass (6c) only when it is needed

**The problem.** The refine pass runs on **every** sheet that has any content, even when nothing
looks wrong. The config itself calls it "the largest deliberate cost in the pipeline".

**The fix.** Run it only when there is a reason, for example:
- references were found and at least one is abbreviated or off-standard;
- stage 5 or 6 reported validation problems;
- item numbers look malformed.

Otherwise skip it with `meta["skipped"] = "nothing suspicious"`.

**Alternative.** Merge its instructions into the stage 5/6 prompt (solution 3.3), so the first
answer is already the "refined" one.

**Gain.** 1 LLM call saved on most sheets.
**Risk.** Medium. Measure how often refine actually changes something today (its
`meta["changed"]` list is stored in the stages). If it rarely changes anything, it's safe to make
it conditional.

### 3.5 Make the sideways reads smarter

**The problem.** The left band is always read twice more (turned both ways), and so is every
tall text region. That's 2 extra OCR calls each time, even when the text isn't sideways.

**The fix (pick one or more).**
- Only turn it if the normal reading **looks bad** (low `_sideways_score`, few real words).
- Try **one** direction first and stop if it found item-table content.
- Use a tiny, fast "which way is the text?" check before calling OCR at all. A small
  orientation classifier (for example the text-direction classifier in PaddleOCR) runs in
  milliseconds on the CPU.

**Gain.** 2–6 OCR calls saved per sheet.
**Risk.** Low–medium. Check that sideways item numbers are still found on sheets known to
have them.

### 3.6 Use `image_only` mode for the title block

**What it is.** A mode that already exists. Instead of OCR-ing the title block and bands, the
LLM reads the title block straight from one wide image.

**Gain.** 3–5 OCR calls saved per sheet. This is the largest single cut in calls.
**Risk.** High for consistency. The archive was calibrated on `ocr_text`, and the config notes
that production runs `ocr_text`. Run both modes on the same 200–500 sheets and compare results
field by field before switching.

### 3.7 Skip the empty and useless work

Small cuts that add up:
- Don't OCR text regions that are tiny or almost blank. Check the share of dark pixels in the
  crop first; a crop with nearly no ink has nothing to read.
- Merge text boxes that overlap a lot before OCR, so the same text isn't read twice.
  Detection runs at `conf=0.02`, so it returns many weak, overlapping boxes.
- Raise `YOLO_CONF` for **text** regions only (keep it low for the title block, where the comment
  explains why it is low). Fewer weak text boxes means fewer OCR calls.

**Gain.** Depends on the sheet; often 1–4 OCR calls.
**Risk.** Low–medium; check that no real text region is dropped.

---

## 4. Running work in parallel inside one sheet

### 4.1 Run all OCR calls of a sheet at the same time

**The problem.** All OCR calls for a sheet are in plain `for` loops. None of them depend on each
other: title block, bands, sideways reads and text regions.

**The fix.** Use a thread pool. The OpenAI client is safe to share between threads.

```python
from concurrent.futures import ThreadPoolExecutor
import contextvars

OCR_PARALLEL = 8   # match llama.cpp --parallel

def ocr_many(crops_and_tags):
    """OCR several crops at once; results come back in the same order."""
    with ThreadPoolExecutor(max_workers=OCR_PARALLEL) as pool:
        futures = [
            # copy_context(): carries the run recorder's context into the thread
            pool.submit(contextvars.copy_context().run, ocr_image, crop, tag=tag)
            for crop, tag in crops_and_tags
        ]
        return [f.result() for f in futures]   # re-raises ModelServerUnavailable
```

Then in `process_image`:
1. Build **all** crops first (title block, bands, text regions).
2. Send them in one `ocr_many(...)` call.
3. Run the existing per-region bookkeeping (warnings, sideways decisions) on the results, in
   the original order, so the stage output stays exactly as before.

**Gain.** Stages 3–4 take about as long as the **slowest single** OCR call instead of the sum of
all of them. With 8 crops of 15 s each, that's about 15–25 s instead of 120 s.
**Risk.** Low, if the results are handled in the original order. Requires solution 1.2
(`--parallel` on llama.cpp), otherwise the requests just queue on the server.

### 4.2 Overlap the LLM stages with the OCR

**The idea.** Start each LLM call as soon as its own input is ready, instead of waiting for
everything:
- Stage 5 (text structuring) needs only the text-region OCR, so it can start while the
  title-block OCR and sideways reads are still running.
- Stage 6 needs the title-block OCR and stage 5's item candidates. Alternatively, send stage 6
  without the candidates and add them afterwards in code, so 5 and 6 run side by side.

**Gain.** One LLM call's waiting time saved per sheet.
**Risk.** Medium: stage 6 currently uses stage 5's output on purpose.

### 4.3 Upload the display copy in the background

Saving the straightened PNG and moving the MinIO objects (section 8) can run in a background
thread while the LLM stages run, because they don't affect the result.

---

## 5. Changing the OCR model

Today: **dots.mocr 1.8B** (a small vision-language model) on **llama.cpp**. It is good at
reading layout, but it is a *generative* model: it writes its answer token by token, which is
slow for text-heavy crops, and it can get stuck repeating itself.

### 5.1 Keep the model, change the server: dots.mocr on vLLM

**What it is.** Serve the same model with vLLM instead of llama.cpp. vLLM batches requests from
many workers on the GPU much more efficiently. The dots.ocr family has official vLLM support.
Check that your exact `dots.mocr` checkpoint loads in your vLLM version.

**Gain.** Often 2–4× more OCR throughput at the same accuracy, because it is the same model.
**Risk.** Low for accuracy. Check that the outputs match on a sample of sheets, because
llama.cpp's GGUF build and vLLM's bf16 can differ slightly.

### 5.2 A classic OCR engine: PaddleOCR (PP-OCRv5 / PP-StructureV3)

**What it is.** A traditional two-step engine. It first finds text lines, then reads each line
with a small recognition model. It doesn't "write an answer", so it can't loop or invent text,
and it is very fast (milliseconds per line on a GPU). PP-StructureV3 also reads tables.

**Gain.** Often 5–10× faster OCR, and no repetition failures, which removes most OCR retries.
**Risk.** Medium–high. Output is plain lines with boxes, not the Markdown/HTML layout dots.mocr
gives, so tables (BOM, revision list) need the structure module or changes to the stage 5 prompt.
Handwriting is weaker than with VLM-based OCR. Test on handwritten sheets.

### 5.3 Other OCR options worth testing

| Model | Type | Why consider it |
|-------|------|-----------------|
| **docTR** | Classic detect + recognise | Simple, fast, easy to self-host |
| **Surya** | Detection + recognition + layout + tables | Good layout and table handling, GPU-batched |
| **MinerU** | Document parsing toolkit | Strong on tables and layout |
| **GOT-OCR 2.0** | Small VLM (~0.6B) | Smaller than dots.mocr, so faster per crop |
| **Tesseract 5** | Classic, CPU | Very cheap first pass for crops that are clearly plain text |

### 5.4 A hybrid: fast OCR first, VLM only when needed

**What it is.** Read every crop with a fast classic engine (PaddleOCR). Send a crop to dots.mocr
(or the big VLM) **only** when the fast engine's confidence is low, or for the title block, where
the most accuracy matters.

**Gain.** Most crops become very cheap; only the hard ones pay the VLM price.
**Risk.** Medium. Needs a confidence threshold tuned on real sheets.

### 5.5 Let the big VLM read the sheet directly (no separate OCR)

**What it is.** Skip the OCR model completely. The structuring VLM (Qwen) already reads images;
`image_only` mode does this for the title block. Do the same for the text regions: send the crops
to the LLM and ask for the final JSON directly.

**Gain.** A whole tier of model calls disappears, and one GPU is freed for more LLM capacity.
**Risk.** High. The big model is slower per image than a small OCR model, and very dense text
(BOM tables) may be read less exactly. Worth an experiment, not a blind switch.

### 5.6 Implement the tiling that is flagged but missing

**The problem.** `fit_for_ocr` flags crops that must be shrunk too much (`needs_tiling`), but I
found no code that actually tiles them. Big regions are just shrunk hard. Small text becomes
blurry, the model is more likely to repeat itself, and slow retries follow.

**The fix.** Split those crops into overlapping tiles that each fit the budget, OCR the tiles in
parallel (section 4), and join the results.

**Gain.** Fewer failed or retried OCR calls on large sheets, which is mainly a quality fix that
also saves time.
**Risk.** Low–medium: text cut by a tile edge must be de-duplicated using the overlap.

---

## 6. Changing or tuning the LLM (structuring model)

Today: **Qwen3.6-35B-A3B** in FP8 on vLLM ("Arash-LLM"). It is a mixture-of-experts model: 35B
parameters in total, but only about 3B are used per token. So it **writes** fast, and most of the
time goes into **reading** the long prompts and the attached images.

### 6.1 Send smaller images to the LLM

**The problem.** Stage 6 attaches the title block crop, both band crops, a turned crop and the
contractor logos, all as full-size PNG. Every image becomes hundreds to thousands of "vision
tokens" that the model must process before it writes a single word.

**The fix.**
- Shrink each image to the size the model actually uses (for Qwen VL models, about 1–2 megapixels
  is usually enough for a title block). Or limit the pixels in vLLM with
  `--mm-processor-kwargs '{"max_pixels": 1806336}'`.
- Send the logos only when the contractor could not be read from the text, not on every sheet.
- Drop the band images when their OCR text is already included (`SEND_NEIGHBOR_IMAGES=false`).

**Gain.** Often the largest LLM speed-up: 30–60% faster stage 6.
**Risk.** Medium; very small print in the title block must stay readable. Test.

### 6.2 Shorter prompts and shorter answers

- Remove repeated text from the system prompts (the drawing-number rules are pasted into several
  prompts; keep them, but keep them short).
- Ask for compact JSON (no indentation). `refine_extraction` sends its input with `indent=2`,
  which adds tokens for nothing.
- Set `max_tokens` on every LLM call.

**Gain.** 10–30% per LLM call.
**Risk.** Low.

### 6.3 Use structured output (JSON schema) instead of retry-on-bad-JSON

**What it is.** vLLM can force the model to produce JSON that matches a schema
(`response_format={"type": "json_schema", ...}` or guided decoding). Today the code only asks for
"a JSON object", validates the answer, and retries if the format is wrong.

**Gain.** Fewer retries caused by bad format or missing keys.
**Risk.** Low. Note that value rules (like the drawing-number format) still need the code
validation; a schema checks the shape of the JSON, not those value rules.

### 6.4 Pick a model size that fits the job

| Option | What changes | Speed | Accuracy risk |
|--------|--------------|-------|---------------|
| Keep 35B-A3B FP8, tune the server | Nothing | – | None |
| Smaller dense VL model (e.g. a 7–8B Qwen VL) | Model swap | Faster image reading, less GPU memory, more parallel requests | Medium–high |
| Fine-tune a small model on your own corrected sheets | Training project | Fast and specialised | Low once trained, but needs labelled data (your operator corrections are exactly that) |
| Different quantisation (AWQ / INT4) | Model file swap | Somewhat faster, less memory | Low–medium |

The 35B-A3B is already efficient at writing. Changing the model mainly helps if image-reading
time or GPU memory is the limit. The operator corrections stored in `revision_edits` are a
ready-made training set for fine-tuning a smaller model later.

### 6.5 vLLM server settings worth checking

```text
--enable-prefix-caching          # reuse the shared system prompt (see 1.5)
--max-num-seqs 32                # allow enough parallel requests
--limit-mm-per-prompt '{"image": 8}'
--max-model-len 32768            # already set; keeps memory for batching
```
And keep `DISABLE_THINKING=true`. Qwen3 "thinking" mode writes a long reasoning text before the
answer and would multiply LLM time.

---

## 7. Changing or tuning the detector

Today: a YOLO model trained at `imgsz=1920`
([detector_training_results/train.ipynb](detector_training_results/train.ipynb)), served by
[detector/server.py](detector/server.py).

### 7.1 Stop sending the full-size scan

**The problem.** For every call, the worker encodes the whole sheet (an A0 scan at 300 dpi is
over 100 megapixels) as PNG, turns it into base64 text (33% bigger), and sends it in JSON
([backend/app/services/detection.py](backend/app/services/detection.py)). The detector decodes it
all again, and then **YOLO shrinks it to 1920 pixels anyway**. Almost all of that work is
thrown away. And it happens twice per sheet (see 3.1).

**The fix.**
- Shrink the sheet on the worker to about 2× the training size (long edge around 3840 px), send
  that, and multiply the returned boxes by the scale factor to get full-size coordinates.
- Send raw image bytes (multipart upload) instead of base64 inside JSON. Or, since both sides
  can reach MinIO, send only the object key and let the detector read the file itself.

**Gain.** Seconds per call, often 5–15 s per sheet in total.
**Risk.** Medium. The code comments say detection was "calibrated on the original pixels". Check
that boxes stay within a few pixels and that title-block selection doesn't change on a test set.

### 7.2 Make the detector server handle requests in parallel

**The problem.** `detect` is an `async def` that runs the model directly. That blocks the
server's event loop, so when several workers call it, their requests are handled strictly
one by one.

**The fix.** Change `async def detect` to a plain `def detect`, so FastAPI runs it in a thread
pool. Or run the model call with `await run_in_threadpool(...)`. Also run more than one server
process, or batch requests.

**Gain.** No queueing at the detector once you have several workers.
**Risk.** Low.

### 7.3 Make the model itself faster

- **Half precision:** call the model with `half=True` on GPU. Close to 2× faster, with almost no
  accuracy change.
- **Export to TensorRT or ONNX** (`model.export(format="engine", half=True, imgsz=1920)`). Often
  2–3× faster on NVIDIA GPUs.
- **A smaller YOLO size** (for example the `s` or `n` variant instead of `m`/`l`), retrained on
  the same data. Check `results.csv` to confirm it holds the same box accuracy (mAP) for your
  two classes.

### 7.4 Teach the detector the orientation

**The idea.** The orientation probe exists only to find out which way the sheet is turned. If
the detector (or a tiny classifier) predicts the rotation directly, one full detector pass is
saved for good, and solution 3.1 becomes trivial.

**How.** Add four classes (`title_block_0/90/180/270`) by rotating your training images. Or
train a small image classifier on a thumbnail of the sheet (milliseconds per sheet).

**Gain.** One detector pass saved per sheet.
**Risk.** Medium: needs retraining and validation.

---

## 8. Image handling, storage and CPU work

### 8.1 Encode each image once, and quickly

- `pil_to_base64` uses PNG compression level 6 (Pillow's default) for every crop. Use
  `compress_level=1`, as `detection.py` already does. It is lossless either way; only the CPU
  time changes.
- In stage 6 the title block and band crops are encoded **again**, although the OCR step
  already encoded them. Keep the base64 string from the first time and reuse it.

**Gain.** Seconds per sheet on large crops.
**Risk.** None (lossless).

### 8.2 A cheaper straightened display copy

**The problem.** When a sheet was turned, the worker saves a full-size PNG copy of the whole
sheet at the default compression ([pipeline_task.py:170](backend/app/tasks/pipeline_task.py#L170)).
For an A0 scan that can take many seconds of CPU.

**The fix (pick one).**
- `oriented.save(buffer, format="PNG", compress_level=1)`: same image, much faster to save.
- Don't store a copy at all: save only the rotation angle, and let the API or the browser rotate
  the image when it is shown (the angle is already stored as `rotated_degrees_cw`).
- Do the save in a background thread while the LLM stages run (section 4.3).

**Gain.** Up to tens of seconds on turned A0 sheets.
**Risk.** Low.

### 8.3 Fewer MinIO moves

**The problem.** Each sheet is first stored under a temporary key, then *copied* to its final key
and the original deleted, once for the original and once for the display copy.

**The fix.** Upload the display copy directly to its final key (the drawing number is known by
then). For the original, keep the temporary key and store it in the database: the tree path in
the key is cosmetic, since everything is looked up through the database.

**Gain.** Seconds per sheet; less load on MinIO.
**Risk.** Low.

### 8.4 Less memory per sheet

- `.convert("RGB")` and `rotate(expand=True)` each copy the full image (often 300–500 MB each).
  Many scans are black and white, and grayscale (`"L"`) uses a third of the memory. Convert
  only where a model needs RGB.
- Crop from the image once and drop references to the large image as soon as all crops exist.

**Gain.** Lets you run more sheets at once on the same worker machine (section 1.3).
**Risk.** Low.

### 8.5 Reuse HTTP connections

`detection.py` and `embeddings.py` create a new `httpx.Client` on every call. Create it once and
reuse it.

**Gain.** Small (milliseconds per call). **Risk.** None.

---

## 9. Hardware and scaling

### 9.1 Run more than one copy of the busiest model

If the run history shows OCR is the slowest stage, run 2 llama.cpp (or vLLM-OCR) containers on
different GPUs behind a simple load balancer (nginx upstream), and point `OCR_BASE_URL` at it.
Do the same for the LLM if it is the bottleneck.

### 9.2 Spread the services across machines

Every model is already its own HTTP service, so they can live on different servers. Point
`OCR_BASE_URL`, `STRUCT_BASE_URL`, `DETECTOR_BASE_URL` and `EMBEDDING_BASE_URL` at other hosts.
Workers are CPU-only, so they can run on the machine with the most RAM.

### 9.3 Fast local storage for the archive

The scans are read from `/data/archive` and MinIO. If these sit on network or spinning disks,
reading a 100 MB scan can take seconds. Keep MinIO's data on SSD/NVMe.

### 9.4 Sort the queue sensibly

Process small or simple sheets first and large A0 sheets in a separate queue with its own worker.
A long A0 sheet then never blocks a queue of quick ones.

---

## 10. Protecting accuracy while you speed things up

Many of these changes trade a little accuracy for speed. Make that trade visible:

1. **Build a test set** of 200–500 sheets that operators have already checked (the corrected
   revisions are your ground truth). Include rotated, handwritten, A0, cover sheets and sideways
   item tables.
2. **Write a comparison script** that runs the pipeline on the set and compares, field by field:
   drawing number, sheet number, revision, title, item numbers, references, BOM rows. Report the
   accuracy for each field and the time per sheet.
3. **Change one thing at a time**, and keep it only if the time drops and the key fields (drawing
   number, revision, title) don't get worse.
4. The hermetic tests (`pytest`) check logic, not model accuracy, so they won't catch an accuracy
   drop. The comparison script is what protects you.

---

## 11. Priority table

**Priority:** P0 = do now, P1 = next, P2 = after measuring, P3 = nice to have / bigger projects.

| Pri | # | Change | Main gain | Effort | Accuracy risk |
|-----|---|--------|-----------|--------|---------------|
| **P0** | 1.1 | Check / force llama.cpp GPU offload (`-ngl 99`) | Several × faster OCR if it was on CPU | Minutes | None |
| **P0** | 1.2 + 1.3 | llama.cpp `--parallel` + more workers | 3–6× more sheets per hour | Minutes | None |
| **P0** | 2.1 | Stop retrying on connection errors and timeouts | Outages cost seconds, not up to an hour | Small | None |
| **P0** | 4.1 | Run a sheet's OCR calls in parallel | Stages 3–4 about 50–80% faster | Medium | None |
| **P1** | 3.1 | Reuse the orientation boxes (no 2nd detector call) | 5–20 s per sheet | Small | Low |
| **P1** | 1.4 | One GPU per model service | 20–50% less contention | Small | None |
| **P1** | 2.3 | Lower OCR `max_tokens` / stop repeating answers early | Bad crops cost seconds | Small–Medium | Low |
| **P1** | 6.1 | Smaller images to the LLM, logos only when needed | 30–60% faster stage 6 | Small | Medium |
| **P1** | 7.1 + 7.2 | Downscaled raw-bytes detector input; non-blocking server | Seconds per sheet; no queueing | Small | Medium |
| **P1** | 1.5 | vLLM prefix caching | 10–30% faster LLM calls | Minutes | None |
| **P2** | 2.2 | 2 attempts instead of 3, realistic timeouts | Worst case: minutes instead of tens of minutes | Minutes | Medium |
| **P2** | 3.4 | Refine pass only when needed | 1 LLM call per sheet | Small | Medium |
| **P2** | 3.5 | Smarter sideways reads | 2–6 OCR calls per sheet | Small | Low–Medium |
| **P2** | 3.7 | Skip blank / overlapping text boxes | 1–4 OCR calls per sheet | Small | Low–Medium |
| **P2** | 5.1 | Serve dots.mocr on vLLM | 2–4× OCR throughput | Medium | Low |
| **P2** | 7.3 | Detector in FP16 / TensorRT | 2–3× faster detection | Small | Low |
| **P2** | 8.1 + 8.2 | Encode once, fast PNG, cheaper display copy | Seconds to tens of seconds | Small | None |
| **P2** | 2.4 | Resume from saved stages on retry | Retries cost one stage, not the whole sheet | Medium | None |
| **P2** | 6.2 + 6.3 | Shorter prompts, `max_tokens`, JSON schema output | 10–30% faster; fewer format retries | Small | Low |
| **P3** | 3.2 | One OCR call for title block + bands | 2 OCR calls per sheet | Medium | Medium |
| **P3** | 3.3 | Merge stages 5 and 6 into one LLM call | 1 LLM call + its waiting time | Large | Medium–High |
| **P3** | 3.6 | `image_only` title block mode | 3–5 OCR calls per sheet | Flag + test | High |
| **P3** | 5.2 / 5.4 | PaddleOCR, or hybrid fast OCR + VLM for hard crops | 5–10× faster OCR | Large | Medium–High |
| **P3** | 5.5 | LLM reads text regions directly (no OCR model) | Removes a whole model tier | Large | High |
| **P3** | 5.6 | Implement the missing tiling | Fewer OCR retries on big sheets | Medium | Improves accuracy |
| **P3** | 6.4 | Smaller or fine-tuned LLM | Faster, less GPU memory | Large | Medium–High |
| **P3** | 7.4 | Detector or classifier predicts orientation | 1 detector pass per sheet | Large (retrain) | Medium |
| **P3** | 8.3–8.5, 9.x | MinIO, memory, connections, scaling | Small, or capacity | Small–Medium | None |

---

## 12. Suggested order of work

1. **Day 1 (config only):** 1.1 → 1.2 → 1.3 → 1.4 → 1.5. Measure the throughput.
2. **Week 1 (small code changes, no accuracy risk):** 2.1, 3.1, 4.1, 8.1, 8.2, 7.2.
   Measure the time per sheet.
3. **Build the accuracy test set** (section 10) before touching anything that can change results.
4. **Week 2–3 (tested one by one):** 2.2, 2.3, 6.1, 7.1, 3.4, 3.5, 3.7, 5.1, 7.3.
5. **Later projects:** merging stages (3.2, 3.3), a new OCR engine (5.2–5.5), tiling (5.6),
   a smaller or fine-tuned LLM (6.4), orientation in the detector (7.4).

Steps 1 and 2 alone should give most of the improvement: several times more sheets per hour,
and a much shorter time per sheet, without changing what the pipeline reads.
