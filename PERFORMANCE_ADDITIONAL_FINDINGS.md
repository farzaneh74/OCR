# Additional speed findings — what the optimization guide does not cover

**Scope.** This document is a companion to [PERFORMANCE_OPTIMIZATION_GUIDE.md](PERFORMANCE_OPTIMIZATION_GUIDE.md).
That guide is excellent and broad; it is not repeated here. Instead this file reports the
result of re-reading the **current committed code** against the guide and asks two questions
the user posed:

1. Are there *other* solutions, not already in the guide, that can increase speed?
2. Are there *issues already present in the repository* that could silently be causing
   processing-speed bottlenecks right now?

For each finding below you get **the reason it slows things down**, **how to confirm it is
really happening on your hardware (troubleshooting)**, and **how to fix it**. Items are ordered
by how much they are likely to cost you today.

Everything here was checked against:
[backend/app/pipeline/core.py](backend/app/pipeline/core.py),
[backend/app/core/config.py](backend/app/core/config.py),
[deployment/docker-compose.yml](deployment/docker-compose.yml),
[backend/app/tasks/celery_app.py](backend/app/tasks/celery_app.py),
[backend/app/tasks/pipeline_task.py](backend/app/tasks/pipeline_task.py),
[backend/app/services/detection.py](backend/app/services/detection.py),
[backend/app/services/embeddings.py](backend/app/services/embeddings.py),
[detector/server.py](detector/server.py),
[embedding/server.py](embedding/server.py),
[backend/docker/entrypoint.sh](backend/docker/entrypoint.sh).

---

## Contents

- [Part 1 — Latent bottlenecks already in the repo (fix these first)](#part-1)
  - [1.1 The OCR server's context size is never set, but the pipeline sizes every crop as if it were 32 000 tokens](#11)
  - [1.2 The embedding service blocks its own event loop — the same bug the guide only flags for the detector](#12)
  - [1.3 Detector and embedding each run a single web-server process](#13)
  - [1.4 Raising worker concurrency can exhaust the PostgreSQL connection pool](#14)
  - [1.5 One pathological sheet can hold a worker for two hours](#15)
  - [1.6 `_call_struct` sets no `max_tokens`; OCR sends RGB even for black-and-white scans](#16)
- [Part 2 — Additional speed solutions not in the guide](#part-2)
  - [2.1 Give the OCR and structuring servers their own HTTP keep-alive client](#21)
  - [2.2 Cache the detector result for the orientation probe at the HTTP layer](#22)
  - [2.3 Separate "fast" and "slow" sheet queues by megapixels](#23)
  - [2.4 Make the embedding image smaller and batch it](#24)
  - [2.5 Use a real JSON *schema*, not just `json_object`, on the structuring calls](#25)
  - [2.6 Right-size `worker_max_tasks_per_child` once concurrency goes up](#26)
  - [2.7 Pre-filter blank detector boxes on the CPU before any OCR call](#27)
- [Part 3 — How to measure before and after](#part-3)
- [Part 4 — Priority summary](#part-4)

---

<a name="part-1"></a>
## Part 1 — Latent bottlenecks already in the repo (fix these first)

These are not "ideas for later". They are conditions that exist in the code as committed and can
be making the pipeline slower **right now** without raising any error.

---

<a name="11"></a>
### 1.1 The OCR server's context size is never set, but the pipeline sizes every crop as if it were 32 000 tokens

**This is the single most important thing in this document. Check it today.**

**The reason.** The pipeline decides how far to shrink every OCR crop from a token budget it
computes in [backend/app/pipeline/core.py](backend/app/pipeline/core.py):

```python
OCR_CTX_TOKENS = _settings.ocr_ctx_tokens            # 32_000  (config.py)
MAX_IMAGE_TOKENS = OCR_CTX_TOKENS - OCR_RESERVED_OUTPUT_TOKENS - OCR_RESERVED_PROMPT_TOKENS
MAX_TILE_PIXELS = MAX_IMAGE_TOKENS * OCR_PIXELS_PER_TOKEN   # ≈ 5.96 MP
```

So `fit_for_ocr` is happy to send the OCR server an image of up to ~5.96 megapixels, which for
dots.mocr is roughly **23 600 image tokens** in one request.

But the `llama` service command in [deployment/docker-compose.yml](deployment/docker-compose.yml)
is only:

```yaml
command: >
  --model /models/dotsmocr-1.8b-bf16.gguf
  --mmproj /models/mmproj-dotsmocr-bf16.gguf
  --alias model --host 0.0.0.0 --port 8080
```

There is **no `--ctx-size` / `-c`**. llama.cpp's server then falls back to its own built-in
default context, which on most builds is far smaller than 32 000 (historically 512, more
recently 4096 unless `-c 0` is used to load the model's trained value). If the running context
is, say, 4096 while the pipeline hands it a 23 600-token image, the request **overflows the
server's context**. Depending on the build this ends as a truncated answer, an empty answer, or
a degenerate repeat — exactly the three things [`check_ocr_output`](backend/app/pipeline/core.py)
rejects:

```python
if finish_reason == "length":            return "truncated_output"
if ratio < OCR_REPETITION_THRESHOLD:     return f"degenerate_repetition(...)"
if not raw.strip():                      return "empty_output"
```

A rejected answer is retried **three times** (`OCR_TEMPERATURE_SCHEDULE = "0.0,0.2,0.5"`), and
when all three fail the crop is handed to the **VLM fallback** — one extra call to the big Qwen
model with a 300 s timeout (`OCR_VLM_FALLBACK_TIMEOUT`). In other words, a context mismatch
quietly turns the *cheapest* stage in the pipeline into the *most expensive* one, on every large
crop, and nothing in the health checks ever goes red.

**How to confirm it (troubleshooting).**

1. Read the context the server actually loaded with:
   ```bash
   docker compose logs llama | grep -iE "n_ctx|context size|ctx"
   ```
   If you see `n_ctx = 4096` (or 2048/512) while the pipeline assumes 32 000, you have the
   mismatch.
2. Look at the run history (`app/services/runs.py` → the monitoring pages) for the OCR stages:
   - a high share of OCR calls with `attempts` = 2 or 3,
   - `error`/`finish_reason` values of `truncated_output` or `degenerate_repetition`,
   - a high share of text regions whose `meta.source == "vlm_fallback"` (stage 4 records this
     in `stages["4_ocr_text"]["vlm_fallback"]`).
   Any of these on *large* sheets, but not on small ones, is the signature.

**How to fix it.** Set the server context to match — or exceed — what the pipeline sends, and
keep the two in step forever after:

```yaml
command: >
  --model /models/dotsmocr-1.8b-bf16.gguf
  --mmproj /models/mmproj-dotsmocr-bf16.gguf
  --alias model --host 0.0.0.0 --port 8080
  -ngl 99
  --ctx-size 32768          # ≥ OCR_CTX_TOKENS (32000); with --parallel N use N × 32768
  --cont-batching
```

The rule is **`--ctx-size` ≥ `OCR_CTX_TOKENS × parallel slots`**. If GPU memory will not hold
that, lower *both* sides together: reduce `OCR_CTX_TOKENS` / `OCR_RESERVED_OUTPUT_TOKENS` in
`.env` *and* `--ctx-size` in compose, so the client never sends an image the server cannot hold.

> **Relationship to the guide.** The guide mentions `--ctx-size` only as part of turning on
> `--parallel` (§1.2). The point here is sharper: the mismatch can already be hurting you with
> `--parallel` *off*, because the client-side budget (32 000) and the server's unset default do
> not agree. Verify it before anything else.

---

<a name="12"></a>
### 1.2 The embedding service blocks its own event loop — the same bug the guide only flags for the detector

**The reason.** Guide §7.2 correctly points out that `detector/server.py` declares
`async def detect` and then runs the model call directly, which pins the event loop and
serializes callers. The **embedding service has the identical problem**, and the guide does not
mention it. In [embedding/server.py](embedding/server.py):

```python
@app.post("/v1/embeddings", ...)
async def create_embedding(request: EmbeddingRequest):
    ...
    for index, item in enumerate(inputs):
        embedding_vector, token_count = process_single_input(...)   # model.embed(), synchronous
```

Two slowdowns stacked:

1. `create_embedding` is `async def` but `process_single_input` → `model.embed(...)` is a plain
   blocking torch call. It blocks the loop, so the four `graph-worker` replicas
   (`GRAPH_WORKER_CONCURRENCY=4` in [entrypoint.sh](backend/docker/entrypoint.sh)) do **not**
   embed in parallel — each request waits for the one before it.
2. A batch request is handled in a serial Python `for` loop, so there is no GPU batching even
   when several documents are sent together. The model also runs in full precision with no
   `@torch.inference_mode()`.

Embedding is off the sheet's critical path (it runs on the `graph` queue), so this does not slow
a single sheet. But during an 800 000-sheet import every sheet produces one embedding that
carries a **full image**, and a serialized embedder becomes a growing backlog — the vector index
falls hours behind, and the GPU it sits on is busy doing one request at a time while the OCR/LLM
servers wait for that same card.

**How to confirm it.** Watch the `graph` queue depth in Redis during a bulk run
(`celery -A app.tasks.celery_app inspect active` / Redis `LLEN`), and the embedding stage time
in the run history. If queue depth climbs steadily while the embedding GPU is not saturated, it
is loop-blocked, not compute-bound.

**How to fix it.**
- Make the handler non-blocking: change `async def create_embedding` to `def create_embedding`
  (FastAPI then runs it in a threadpool), **or** wrap the model call in
  `await run_in_threadpool(process_single_input, ...)`.
- Truly batch: collect all image/text inputs and call the processor once with a list, instead of
  the per-item loop.
- Add `@torch.inference_mode()` and load the model with `.half()` on GPU.

---

<a name="13"></a>
### 1.3 Detector and embedding each run a single web-server process

**The reason.** Both GPU side-services are launched as a bare one-process uvicorn:

- [detector/Dockerfile](detector/Dockerfile): `CMD ["uvicorn", "server:app", ...]`
- [embedding/server.py](embedding/server.py): `uvicorn.run("server:app", ...)`

No `--workers`. Combined with the blocking `async def` handlers (§1.2 and guide §7.2), this means
that even after you offload the model call to a threadpool, a single Python process still does all
the request decode / base64 / PIL work under one GIL. When you follow guide §1.3 and scale the
pipeline worker to 4–8, every one of those workers funnels its detector and embedding calls
through one process each.

**How to confirm it.** After raising `WORKER_CONCURRENCY`, time the `1_orientation` and
`2_detection` stages in the run history. If per-sheet detection time *rises* as you add workers,
the detector is queueing.

**How to fix it.** First apply guide §7.2 (make the handler `def`, or `run_in_threadpool`). Then,
if the detector is still a chokepoint, run more than one process behind it — either
`uvicorn ... --workers 2` (each loads its own copy of the model, so watch GPU memory) or two
detector containers on different cards behind an nginx upstream, exactly as guide §9.1 suggests
for the OCR server. The detector model is small, so a second copy is cheap.

---

<a name="14"></a>
### 1.4 Raising worker concurrency can exhaust the PostgreSQL connection pool

**The reason.** This is a trap hiding *inside* the guide's most important recommendation
(§1.3: "process several sheets at the same time"). Each SQLAlchemy engine in a worker process is
sized in [backend/app/core/config.py](backend/app/core/config.py):

```python
pg_pool_size: int = 20
pg_max_overflow: int = 40      # up to 60 connections per process
```

PostgreSQL itself allows `max_connections=300`
([deployment/docker-compose.yml](deployment/docker-compose.yml)). Now count what scaling does.
Celery's prefork model gives **each child process its own engine**. So:

```
pipeline workers:  replicas × WORKER_CONCURRENCY × 60
graph workers:     1 × 4 × 60                       = 240   ← already most of the budget
ingest + api:      a few dozen more
```

Running `docker compose up -d --scale worker=4` with `WORKER_CONCURRENCY=4` asks for
`4 × 4 × 60 = 960` pipeline connections alone — more than triple what PostgreSQL will give.
When the limit is hit, sheets fail with `FATAL: sorry, too many clients already`, which the task
records as a `processing_error`, retries, and burns a GPU slot on a sheet that never needed the
GPU. The archive gets *slower* the harder you scale.

**How to confirm it.** During a scaled run:
```sql
SELECT count(*), state FROM pg_stat_activity GROUP BY state;
```
If `count` sits near 300, or worker logs show connection errors right after scaling up, this is
it.

**How to fix it.** The pipeline worker is GPU-bound and holds a DB connection only briefly, so it
does not need 60 of them. Size the pool to the real concurrency:
- Set a small per-process pool for workers (e.g. `PG_POOL_SIZE=5`, `PG_MAX_OVERFLOW=5`), so
  `replicas × concurrency × 10` stays well under budget; **and/or**
- raise PostgreSQL `max_connections` (it already runs with `shared_buffers=1GB`); **and/or**
- put a **PgBouncer** in transaction-pooling mode in front of PostgreSQL and point
  `database_url` at it — this is the clean answer when you want many workers.

Do the pool arithmetic *before* you scale, not after the first `too many clients`.

---

<a name="15"></a>
### 1.5 One pathological sheet can hold a worker for two hours

**The reason.** The Celery limits in [celery_app.py](backend/app/tasks/celery_app.py) are:

```python
task_soft_time_limit = 7200    # 2 hours
task_time_limit      = 7500
worker_prefetch_multiplier = 1
```

They are generous on purpose, because one stage's retry schedule can legitimately take
`240 + 480 + 1440 s` (see `struct_timeout_multipliers = "1,2,6"` in config). But with
`WORKER_CONCURRENCY=1` and prefetch 1, a *single* sheet that keeps timing out holds that worker's
only slot for **up to two hours** while the whole queue waits behind it. This is the worst kind of
head-of-line blocking, and it is invisible: the sheet is "processing", not failed.

The guide's retry/timeout cuts (§2.1, §2.2) shorten the worst case, and you should do them. But
even after that, a size-skewed archive (A0 scans mixed with small sheets) means the occasional
giant sheet still stalls a queue of quick ones.

**How to confirm it.** In the run history, sort by `duration_seconds` and look at the tail. If the
99th-percentile sheet is many times the median, and a long sheet's start time lines up with a gap
in other sheets completing, you are seeing the stall.

**How to fix it.** Two complementary moves:
- Apply guide §2.1 and §2.2 so a stuck sheet fails in minutes, not hours.
- Route by size (guide §9.4, reinforced here with the concrete numbers): at ingest, read the
  megapixels (already recorded as `stages["0_input"]["megapixels"]`) and send large sheets to a
  separate `pipeline-xl` queue with its own worker, so one A0 never blocks a queue of A3s. This is
  a small routing change in the ingest task plus one extra `task_routes` entry.

---

<a name="16"></a>
### 1.6 `_call_struct` sets no `max_tokens`; OCR sends RGB even for black-and-white scans

Two smaller confirmed issues, grouped because each is a quick fix.

**(a) No `max_tokens` on the structuring calls.** [`_call_struct`](backend/app/pipeline/core.py)
is:

```python
response = struct_client.chat.completions.create(
    model=STRUCT_MODEL_NAME, messages=messages,
    response_format={"type": "json_object"},
    temperature=temperature, timeout=_struct_timeout(attempt),
    extra_body=_struct_extra_body(),
)                                            # ← no max_tokens
```

If the model ever runs away (a repeated table row, a reasoning dump that slips past
`DISABLE_THINKING`), nothing stops it before the timeout — which on the third attempt is **1440 s**.
*Reason:* an unbounded answer can consume the entire timeout budget. *Fix:* pass a sane
`max_tokens` (the longest real answer is a BOM table — a few thousand tokens is plenty), so a
runaway is cut in seconds instead of minutes. (The OCR path already does this, via
`max_tokens=OCR_RESERVED_OUTPUT_TOKENS`.)

**(b) RGB where grayscale would do.** `process_image` opens every sheet with `.convert("RGB")`,
and `detection.py` sends it as a full-resolution **RGB** PNG; the detector then decodes and does
`.convert("RGB")` again. Many of these scans are 1-bit or grayscale line drawings, so RGB roughly
**triples** the bytes of the largest single request in the pipeline (the full-sheet detector
upload) and the memory each in-flight sheet holds. *Fix:* keep the native mode for the detector
hop (send `"L"` when the source is grayscale) and only convert to RGB where a model genuinely
needs colour. This compounds nicely with guide §7.1 (downscale / raw-bytes detector input) and
§8.4 (less memory per sheet).

---

<a name="part-2"></a>
## Part 2 — Additional speed solutions not in the guide

These are genuinely new levers, grounded in the current code, that the guide does not list.

---

<a name="21"></a>
### 2.1 Give the OCR and structuring servers their own HTTP keep-alive client

Guide §8.5 notes that `detection.py` and `embeddings.py` build a new `httpx.Client` per call.
The same waste exists on the hot path and the guide does not mention it: the OCR and structuring
clients are built once as `_Lazy(...)` wrappers around `OpenAI(...)`
([core.py](backend/app/pipeline/core.py)), which is good — but confirm they are reused across the
*many* OCR calls a sheet makes rather than re-created, and that connection pooling / HTTP
keep-alive to the model servers is on. A fresh TCP + TLS-less handshake per OCR crop is
milliseconds, but a sheet makes 8–12+ of them, and once you run OCR calls in parallel (guide §4.1)
the connection setup becomes a measurable fraction. *Fix:* one shared `OpenAI` client with an
explicit `httpx` transport that keeps connections alive (`max_keepalive_connections` ≥ your OCR
parallelism), reused for every call. Same single-client fix for `detection.py` and
`embeddings.py` per guide §8.5.

---

<a name="22"></a>
### 2.2 Cache the detector result for the orientation probe at the HTTP layer

Guide §3.1 already proposes *not* calling the detector twice and rotating the boxes in code — the
right long-term fix. A smaller, lower-risk stepping stone that needs no box-rotation math: when
`auto_orient` decides the sheet needs **0°** rotation (the common case), the second detector call
in `run_yolo` is sent the byte-for-byte identical image. Add a one-entry cache keyed on the image
bytes' hash inside the detector *client* so the second POST returns the first response without a
network round trip or a GPU pass. *Reason:* skips one full-sheet encode + upload + detect on every
upright sheet. *Risk:* none — it is the same image. *Why it is separate from §3.1:* it buys most
of the saving with a two-line change and no change to coordinate handling, so it is safe to ship
immediately while §3.1 is tested.

---

<a name="23"></a>
### 2.3 Separate "fast" and "slow" sheet queues by megapixels

See §1.5 above. This is listed again here as a *throughput* solution, not only a stall fix: with
two queues and two worker pools you can give the small-sheet pool high concurrency (its sheets are
cheap and RAM-light) and the A0 pool low concurrency (its sheets are RAM-heavy), instead of being
forced to pick one `WORKER_CONCURRENCY` that is simultaneously too high for A0 memory and too low
for A3 throughput. The megapixel value is already computed at stage 0, so routing is a few lines.

---

<a name="24"></a>
### 2.4 Make the embedding image smaller and batch it

`embedding_image_max_edge = 1024` (config) is already sensible, but combined with §1.2 the
embedding stage is both serialized *and* full-resolution-ish. Two cheap wins beyond §1.2's
threadpool fix: (a) confirm the 1024-px downscale happens *before* base64 on the worker side, not
inside the model; (b) during bulk import, collect embeddings in small batches (the `graph-worker`
could accumulate N documents and call the service once) so the GPU does real batch work. This only
matters at 800k scale, but at that scale the vector backlog is real.

---

<a name="25"></a>
### 2.5 Use a real JSON *schema*, not just `json_object`, on the structuring calls

Guide §6.3 recommends structured output. Worth recording precisely where the code stands:
`_call_struct` already sets `response_format={"type": "json_object"}`, so you have *free-form*
JSON mode but **not** a schema. That means the model can still return the right JSON shape with the
wrong *keys* (a missing `reference_dwg`, a `bill_of_material` that is an object not a list), which
`validate_title_block` / `structure_text_only` then reject and retry. Upgrading to vLLM guided
decoding with an explicit `json_schema` for each of the three response shapes removes the
shape-mismatch class of retries entirely. *Caveat (as the guide notes):* a schema checks shape,
not values — the drawing-number format rules still live in the Python validators and stay.

---

<a name="26"></a>
### 2.6 Right-size `worker_max_tasks_per_child` once concurrency goes up

`worker_max_tasks_per_child = 200` recycles each worker child after 200 sheets to keep RSS flat
(a good idea for a leaky vision workload). But every recycle re-imports the app and rebuilds the
lazy model clients. At concurrency 1 this is negligible; once you run 8 children the stack recycles
8× as often, and each cold child's first sheet pays the import + client-build cost. *Reason:* a
small but repeated latency spike. *Fix:* if memory allows, raise the number (e.g. 500–1000) so
recycles are rarer, and watch worker RSS over a multi-hour run to confirm it still plateaus. This
is a dial to tune *after* §1.4, not a blind increase.

---

<a name="27"></a>
### 2.7 Pre-filter blank detector boxes on the CPU before any OCR call

Guide §3.7 proposes skipping tiny/blank text regions. One concrete, measured way to do it that the
guide leaves open: the detector runs at `YOLO_CONF = 0.02` (config), deliberately low so a faint
title block survives — but that same floor returns a long tail of weak text boxes. Before OCR-ing
each `text_crop`, compute the share of dark pixels on the **already-in-memory** crop (one cheap
NumPy/PIL `point`+histogram, microseconds) and skip any crop below an ink threshold. *Reason:* OCR
is the pipeline's most-repeated model call; every crop you can drop on the CPU before it is sent is
a full OCR round trip (plus its retries) saved. *Risk:* set the threshold conservatively and log
every skip so a real-but-sparse region is never dropped silently; validate on the accuracy test set
(guide §10).

---

<a name="part-3"></a>
## Part 3 — How to measure before and after

Repeating the guide's one non-negotiable rule, because every fix above should be proven, not
assumed:

- **Per-stage timings already exist.** `_TimedStages` + the run recorder
  ([pipeline_task.py](backend/app/tasks/pipeline_task.py), `app/services/runs.py`) write the time
  of every stage of every sheet. The monitoring / runs pages read them. Read them before and after
  each change.
- **The signals that point at Part 1 issues specifically:**
  - §1.1 → OCR `attempts` > 1, `truncated_output` / `degenerate_repetition` errors, high
    `vlm_fallback` share on large sheets.
  - §1.2/§1.3 → `graph` queue depth climbing while the embedding/detector GPU is not saturated;
    detection stage time rising as workers are added.
  - §1.4 → `pg_stat_activity` count near `max_connections`; connection errors after scaling.
  - §1.5 → a long tail in `duration_seconds` that lines up with gaps in throughput.
- **Change one thing at a time**, and keep it only if the stage time drops *and* the key fields
  (drawing number, revision, title) do not get worse on the accuracy test set (guide §10). The
  `pytest` suite checks logic, not model accuracy — it will not catch a regression.

---

<a name="part-4"></a>
## Part 4 — Priority summary

| Pri | § | Finding | Kind | Main gain | Effort | Accuracy risk |
|-----|---|---------|------|-----------|--------|---------------|
| **P0** | 1.1 | OCR `--ctx-size` unset vs 32 000-token crop budget | Latent bug | Removes a whole class of OCR retries + VLM fallbacks | Minutes (config) | None |
| **P0** | 1.4 | DB pool exhaustion when scaling workers | Latent bug | Lets guide §1.3 actually scale | Minutes (config) | None |
| **P0** | 1.5 | 2-hour sheet stalls the queue | Latent bug | No more head-of-line stalls | Small | None |
| **P1** | 1.2 | Embedding service blocks its event loop | Latent bug | Vector index keeps up at 800k scale | Small–Medium | None |
| **P1** | 1.3 | Single web-server process on detector/embedding | Latent bug | No detector queueing under scale | Small | None |
| **P1** | 1.6a | No `max_tokens` on structuring calls | Latent bug | Runaway LLM answer cut in seconds | Small | Low |
| **P1** | 2.2 | Cache detector result for the 0° orientation probe | New solution | One detect pass saved per upright sheet | Small | None |
| **P2** | 1.6b | Grayscale instead of RGB to the detector | New solution | ~3× smaller detector upload; less RAM | Small | Low |
| **P2** | 2.1 | Shared keep-alive HTTP client on the hot path | New solution | Pays off once OCR runs in parallel | Small | None |
| **P2** | 2.3 | Size-based fast/slow queues | New solution | Higher small-sheet throughput | Small–Medium | None |
| **P2** | 2.5 | JSON *schema* (guided decoding), not just `json_object` | New solution | Fewer shape-mismatch retries | Medium | Low |
| **P2** | 2.7 | CPU ink-threshold skip of blank boxes | New solution | 1–4 OCR calls saved per sheet | Small | Low–Medium |
| **P3** | 2.4 | Smaller + batched embeddings | New solution | Vector-index throughput at scale | Medium | None |
| **P3** | 2.6 | Tune `worker_max_tasks_per_child` | New solution | Fewer cold-child spikes | Small | None |

**Suggested order.** Do the three P0 config items first (§1.1, §1.4, §1.5) — they are minutes of
work, carry no accuracy risk, and §1.1 in particular may be the reason OCR feels slow today. Then
the P1 service fixes (§1.2, §1.3, §1.6a, §2.2). Build the accuracy test set (guide §10) before any
P2 item that can change what the pipeline reads (§2.5, §2.7, §1.6b).
