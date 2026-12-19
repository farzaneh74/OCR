# Frontend_summary.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

دستیار هوشمند نقشه‌خوانی ("map-assistant") — an on-premise system that ingests scanned industrial engineering drawings and turns each hand-labelled sheet into structured, searchable data. Fully internal deployment: there are intentionally **no** size/count/rate limits anywhere; it is sized for ~800k A0 sheets at 300 dpi.

The UI is RTL Persian throughout. User-facing strings are Persian; code, identifiers and comments are English.

## Repository layout

This repo combines what used to be six separate repositories (`backend`, `frontend`, `deployment`, `detector`, `embedding`, `model-mock`) into one tree, as plain top-level directories with one merged root `.gitignore`. The compose files in `deployment/` reference the others by these exact directory names, so do not rename or move them.

| Dir | Role |
|---|---|
| `backend/` | FastAPI API + Celery workers (pipeline, graph, ingest). The source of truth. |
| `frontend/` | React + Vite + Tailwind/shadcn panel (RTL Persian). |
| `deployment/` | Docker Compose files, nginx config, `.env.example`. Run compose commands from here. |
| `detector/` | YOLO title-block/text-region detection HTTP service (GPU). |
| `embedding/` | jina embedding HTTP service (GPU). |
| `model-mock/` | Fakes all four model servers for the GPU-free dev/mock stacks. |

Every model (detection, OCR, structuring, embedding) is a **separate HTTP service** — the API and worker images install no torch and need no GPU. `backend/app/services/*.py` for a model is just an HTTP client.

Per-directory READMEs are detailed and authoritative — read `backend/README.md` and `deployment/README.md` before non-trivial work.

## Common commands

### Backend (`cd backend`)
```bash
pip install -r requirements-dev.txt     # base + test tooling; never installs torch
alembic upgrade head                     # apply migrations before running
uvicorn app.main:app --reload --port 8080
celery -A app.tasks.celery_app worker --loglevel=info -Q pipeline
celery -A app.tasks.celery_app worker --loglevel=info -Q graph -c 4

pytest -q                                # hermetic suite: no DB, no models, no GPU
pytest -m "not slow"
pytest tests/path/to/test_x.py -k name   # a single test / pattern
tests/test.sh                            # FULL suite incl. stack-dependent + e2e (needs dev stack up)
```
Note: bare `pytest` **skips** (does not fail) the ~1/3 of tests that need a live stack, so it prints green while only running the hermetic subset. `tests/test.sh` (or `tests\test.cmd` on Windows cmd) is what runs everything.

Operational commands (prefix with `docker compose exec api` when running against a stack): `python manage.py <cmd>` where `<cmd>` ∈ `stats`, `createsuperuser`, `seed-rejected`, `requeue-pending` (after a worker crash), `reconcile-graph` (rebuild Neo4j from PG), `reconcile-vectors`, `reindex` (after a manual DB edit), `finalize-vectors`, `find-orphans`, `graph-orphans`, `contractors`.

### Frontend (`cd frontend`)
```bash
npm install
npm run dev            # :3000, proxies /api → :8080
npm run typecheck      # tsc --noEmit
npm test               # vitest run (jsdom, no browser)
npm run test:watch
npm run test:coverage  # enforces a coverage floor (90/88/78) — new untested pages fail here
npx vitest run src/pages/BrowsePage.test.tsx -t "keyword"   # one file / one test
```
`npm run build` runs `tsc -b` first, so it also type-checks.

### Whole stack without a GPU (`cd deployment`)
```bash
cp .env.example .env     # set BOOTSTRAP_ADMIN_PASSWORD (required on first start, always)
docker compose -f docker-compose.dev.yml up -d --build        # panel :3000, API :8080
docker compose -f docker-compose.dev.yml restart api worker graph-worker ingest-worker  # pick up backend edits
```
`docker-compose.dev.yml` is self-contained (real DBs + app, mocked models, `../backend/app` bind-mounted read-only) — **never** combine it with `docker-compose.yml`. The backend's full `tests/test.sh` needs this stack up.

## Architecture essentials

**Data stores.** PostgreSQL is the single source of truth. MinIO holds the sheet images (published on no ports; scans are served only through the authenticated API). Neo4j holds a reference graph that is a *pure projection* of PG — rebuildable any time via `reconcile-graph`, never authoritative. Qdrant holds one vector per document, kept current but **not yet read** (search isn't built; vectors exist so enabling it later needs no re-embedding). Redis is the Celery broker.

**The pipeline** (`backend/app/pipeline/core.py`) is a verbatim port of `pipeline_v3.ipynb`; everything under the `NOTEBOOK CODE` banner is the notebook's own code with only four mechanical differences (constants from settings, logging not `print`, lazy model clients, detection via HTTP). Preserve this correspondence — don't refactor it freely. Stages: ingest → orientation → detection → (title-block OCR) → text OCR → text structuring → title-block structuring → filing.

**Documents / revisions / tree.**
- A **document** = one logical drawing, identified by drawing number *and* sheet number (sheet 002 is a different document from 001, not a version).
- A **revision** = one ingested sheet file; revisions are kept side-by-side forever. Exactly one is `is_latest`, and only that one reaches the graph and the search index. "Which is latest" is recomputed over the whole set on every change (sheets arrive out of order) — `services/indexing.py` is the one place that decides this. Ranking: `""` < `0` < … < `99` < `A` < `A0..A9` < `B` < … (numbers by value, every letter above every number).
- The **tree** is *derived* from the drawing number via `GROUP BY` over indexed columns, never stored — so it can't drift, and correcting a drawing number re-files the document automatically. See `services/tree.py` and `services/documents.py`.

**Sheet status taxonomy (the five dashboard cards).** Current model is driven by `warnings.xlsx` (column دسته‌بندی سند is the single source of truth for a code's category). There are **four** key fields: `drawing_number`, `revision`, `description`, `item_number`. A field counts as "not found" when empty *or* illegible. Verdict by count of missing key fields: 0 → ready; **1–2** → `needs_review` (stays ready, flagged `key_field_missing`); **3–4** → set aside (`title_block_unreadable`). Integrity guard: empty drawing number always → set aside (`no_drawing_number`); drawing-number alnum length outside [12,15] → `drawing_number_length`. The five cards: کل اسناد (total), نیازمند بررسی (needs_review), هشداردارها (has_warning — a non-key field flagged), کنار گذاشته شده (set_aside / dirty), خطا در پردازش (processing_error — model/pipeline failure). `warnings.xlsx` wins over the general rule (e.g. `item_number` off-format maps to has_warning despite being a key field); `log_only` codes are hidden from UI and all counts but still repaired and logged. Registry: `backend/app/pipeline/warnings.py`. Denormalized onto `Revision` as `warning_category` + `open_warning_count`.

> `backend/README.md`'s "Dirty sheets" section predates this redesign (describes 3 key fields). The 4-field / 5-card model above and `warnings.py` + `warnings.xlsx` are current.

**Backend↔frontend warning parity** is enforced by `backend/tests/unit/test_warning_codes_frontend_parity.py`, which reads `frontend/src/lib/warnings.ts`. Keep warning codes and their Persian titles in step across both.

**Security startup contract.** No default login: the first superadmin is created only from `BOOTSTRAP_ADMIN_PASSWORD` while the users table is empty (the API refuses to boot otherwise). Outside `APP_ENV=development`, the API also refuses to start with an empty/placeholder `SECRET_KEY`. RTL note: role gating is enforced server-side (`RequireRole` in the SPA is tidiness only — every admin page is built from `require_admin_or_above` endpoints).

**Roles.** Three roles, ranked `viewer < admin (کارشناس فنی) < superadmin (کارشناس آی‌تی)` (see `frontend/src/lib/roles.ts`'s `atLeast()` and `backend/app/api/deps.py`'s `get_current_user` / `require_admin_or_above` / `require_superadmin`). A viewer can read everything an admin can (archive, رد شده/کنارگذاشته‌شده, وضعیت و هشدارها, کاربران) except ورود اسناد, but triggers no mutation anywhere (retry, delete, create/update/reset-password/delete user all stay admin-or-above/superadmin). وضعیت سرویس‌ها stays superadmin-only. `backend/tests/api/test_permissions.py`'s `MATRIX` is the single source of truth for who can hit which route — any new route needs a row there or `test_every_route_is_declared_in_the_matrix` fails.

## Frontend testing conventions

Vitest + Testing Library (config in `vite.config.ts`). Every module has a `*.test.tsx` beside it except vendored shadcn primitives in `components/ui/` (exercised via the pages using them). Helpers live in `src/test/`: `renderAt` (mounts with theme/RTL/tooltips/router), `currentLocation()`, `ok`/`fail`/`deferred` (axios-shaped answers), fixtures `signIn`/`makeDocument`/`makeRevision`/`makeWarning`. Gotchas that have cost real time:
- Build rejected mocks lazily — use `fail(...)` or `mockImplementation(() => Promise.reject(...))`, never `mockReturnValue(Promise.reject(...))` (unhandled rejection).
- Find Radix dialogs by **text**, not role, when a large table is behind them (role queries walk the whole a11y tree).
- `setup.ts` turns ref warnings and duplicate-key warnings into test failures — they usually mean a real bug.
