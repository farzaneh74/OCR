# Performance changes — what was implemented

Implements the requested parts of [PERFORMANCE_OPTIMIZATION_GUIDE.md](PERFORMANCE_OPTIMIZATION_GUIDE.md):
sections **2.1, 2.2, 2.3, 2.5, 4.1 and 4.2**. Target hardware: two NVIDIA RTX 5090 (32 GB each).

Every behavioural change is behind a config flag, so any single piece can be switched off
(via `.env`) without reverting code.

---

## §2.1 — Stop retrying when a model server is down

**File:** `backend/app/pipeline/core.py`

`ocr_image` and all four structuring retry loops (`title-recovery`, `text`, `refine`, `title`)
now `break` out of the retry loop as soon as the error is an infrastructure failure
(connection / timeout), instead of spending every remaining attempt waiting out the full
timeout. The existing post-loop logic is unchanged: the title block and text regions still
raise `ModelServerUnavailable` (sheet requeued), and a failed neighbour band stays a non-fatal
warning.

**Effect:** an outage costs seconds per sheet, not tens of minutes, before the sheet is requeued.

---

## §2.2 — Two content-retry attempts, shorter timeouts

**Files:** `backend/app/core/config.py`, `deployment/.env`, `deployment/.env.example`

> ⚠️ `deployment/.env` sets these explicitly and **overrides** the Python defaults at runtime.
> Changing `config.py` alone would have had no effect — all three files were updated.

| Setting | Before | After |
|---|---|---|
| `OCR_TEMPERATURE_SCHEDULE` | `0.0,0.2,0.5` | `0.0,0.3` |
| `STRUCT_TEMPERATURE_SCHEDULE` | `0.0,0.3,0.6` | `0.0,0.4` |
| `OCR_TIMEOUT_SECONDS` | `180` | `90` |
| `STRUCT_TIMEOUT_SECONDS` | `240` | `120` |
| `STRUCT_TIMEOUT_MULTIPLIERS` | `1,2,6` | `1,2` |

**Accuracy note:** this is the one change with real risk. A sheet that only ever succeeded on
the old 3rd attempt will now warn / go to review instead. Keep the two temperature schedules the
same length as `STRUCT_TIMEOUT_MULTIPLIERS` if you add an attempt back.

---

## §2.3 — Stream OCR and abort on repetition; cap the LLM answer

**File:** `backend/app/pipeline/core.py`

- New `_ocr_completion(...)` streams the OCR response. Once past `OCR_STREAM_MIN_CHARS` it checks
  `_repetition_ratio` every `OCR_STREAM_CHECK_EVERY_CHARS` characters and **closes the stream**
  (cancelling the HTTP request) the instant the answer degenerates — so a looping answer costs a
  few hundred characters instead of the full 8000-token budget plus the timeout to write it.
- `_call_struct` now sends `max_tokens=STRUCT_MAX_OUTPUT_TOKENS`, so a runaway LLM answer is cut
  rather than running to the timeout.

**New settings:** `STRUCT_MAX_OUTPUT_TOKENS=8000`, `OCR_STREAM_ENABLED=true`,
`OCR_STREAM_CHECK_EVERY_CHARS=400`, `OCR_STREAM_MIN_CHARS=600`. Set `OCR_STREAM_ENABLED=false`
to fall back to the old non-streaming read.

---

## §2.5 — One health probe per sheet, and block ingest during an outage

**Files:** `backend/app/pipeline/core.py`, `backend/app/tasks/pipeline_task.py`,
`backend/app/api/v1/endpoints/ingest.py`, `backend/app/core/exceptions.py`,
`frontend/src/{types.ts, services/api.ts, pages/IngestPage.tsx}`

- `models_health()` / `assert_models_reachable()` call `GET /health` on the OCR and LLM servers
  (stripping `/v1` from the base URL first).
- The worker calls `assert_models_reachable()` **before** pulling the 100 MP image. If either
  server is down it raises `ModelServerUnavailable`, which the task already catches and requeues —
  no image load, no GPU work during an outage.
- New `GET /ingest/model-status` endpoint (admin-or-above, same gate as `upload`).
- All four ingest entry points (`upload`, `folder`, `selection`, `excel`) call `_require_models_up()`,
  returning **503** with a Persian message if the models are down.
- The «ورود اسناد» page polls `model-status` every 20 s and shows a red banner
  («پردازش اسناد در حال حاضر در دسترس نیست») while either server is unreachable.

**New setting:** `MODEL_HEALTH_TIMEOUT_SECONDS=4.0`.

---

## §4.1 / §4.2 — Run a sheet's independent OCR calls in parallel

**File:** `backend/app/pipeline/core.py`

- New `ocr_many(...)` runs OCR jobs on a `ThreadPoolExecutor`, carrying the run-recorder context
  into each thread with `contextvars.copy_context().run`.
- In `process_image`, the title block, both neighbour bands and all text regions are OCR'd
  together up front into a cache; the existing loops then read cached results **in their original
  order** through `_first_pass_ocr(...)`. Stage traces, warnings and sideways decisions are
  produced exactly as before — only the waiting is shared.
- This also delivers **§4.2**: text structuring (stage 5) no longer waits behind the title-block
  OCR, because all first-pass OCR finishes together.

**New settings:** `PIPELINE_PARALLEL_OCR=true`, `OCR_PARALLEL=8`, `PIPELINE_OVERLAP_LLM=true`.
Set `PIPELINE_PARALLEL_OCR=false` for the strictly-sequential path.

**Not done (deliberate):** the riskier concurrent stage-5 ∥ stage-6 overlap. Stage 6 depends on
stage 5's item candidates and the guide flags it medium–high risk; it was left out because it
could not be verified here.

---

## Deployment — commented, NOT active

**File:** `deployment/docker-compose.yml`

The app-side parallel OCR is safe on a single-slot server (requests just queue), but the
wall-clock gain needs llama.cpp to serve requests in parallel. These were added as
**ready-to-enable comments**, not active flags, because a wrong `--ctx-size` stops llama from
starting and GPU memory could not be measured here:

- `llama`: a `--parallel 4 --ctx-size 131072 --cont-batching` variant (`--ctx-size` ≈ slots ×
  ~32k OCR tokens).
- `vllm`: inline note to use `--tensor-parallel-size 2 --gpu-memory-utilization 0.6` on 2×5090.
- Top-of-file **2×RTX 5090** note: the ~35 GB model must span both cards (TP=2), leaving no third
  card — OCR / embedding / detector co-reside, so lower vLLM's memory fraction and enable llama
  `--parallel` only if `nvidia-smi` shows headroom after vLLM is up.

---

## To do before relying on this

The shell was unavailable in the session that made these edits, so **no build, type-check or test
was run.** Before trusting the changes:

1. Rebuild: `docker compose build api worker frontend` then `docker compose up -d`.
2. Run the backend tests and the frontend type-check.
3. Per guide §10: run a sample of sheets and compare per-stage timings and the key fields
   (drawing number, revision, title) against the old output — especially for §2.2.
