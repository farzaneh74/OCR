# دستیار هوشمند نقشه‌خوانی

سامانه پردازش و مدیریت آرشیو نقشه‌های صنعتی. برگه‌های اسکن‌شده‌ی دست‌نویس وارد
می‌شوند و به‌صورت داده‌ی ساخت‌یافته و قابل جستجو بیرون می‌آیند.

**استقرار کاملاً داخلی است.** هیچ محدودیت حجم، تعداد فایل یا rate limit در هیچ
لایه‌ای وجود ندارد — این عمدی است و برای آرشیوی با حدود ۸۰۰ هزار برگه‌ی A0 با
وضوح ۳۰۰ dpi طراحی شده.

---

## Architecture

```
                    ┌──────────────┐
   browser ────────▶│  nginx       │  :3000 — /api to the API, the rest to
                    │  + frontend  │  the SPA (React + Vite, npm run preview)
                    └──────┬───────┘
                           │ /api
                    ┌──────▼───────┐        ┌────────────┐
                    │   FastAPI    │───────▶│ SQL Server │  source of truth
                    │     API      │        └────────────┘
                    └──────┬───────┘        ┌────────────┐
                           │                │   MinIO    │  sheet images
                    ┌──────▼───────┐        └────────────┘
                    │    Redis     │
                    │   (broker)   │        ┌────────────┐
                    └──────┬───────┘        │   Neo4j    │  reference graph
                           │                └─────▲──────┘
              ┌────────────┴────────────┐         │
              │                         │         │
      ┌───────▼────────┐  ┌────────▼───────┐  ┌─▼──────────────┐
      │ pipeline worker│  │  graph worker  │  │ ingest worker  │
      │   (CPU only)   │  │ mirrors → Neo4j│  │                │
      └───────┬────────┘  └────────────────┘  └────────────────┘
              │  HTTP — every model is its own container
     ┌────────┴──┬───────────┬───────────┐
     │           │           │           │
┌────▼────┐ ┌────▼────┐ ┌────▼────┐ ┌────▼────┐
│detector │ │dots.mocr│ │structur-│ │embedding│   the GPU tier:
│  YOLO   │ │llama.cpp│ │ing  vLLM│ │  jina   │   four containers,
└─────────┘ └─────────┘ └─────────┘ └─────────┘   and nothing else
```

SQL Server is the source of truth. Neo4j is a projection of it and can be
rebuilt at any time with `manage.py reconcile-graph`.

---

## The pipeline

`app/pipeline/core.py` is `pipeline_v3.ipynb`, ported without behavioural
change. The header of that file documents the four mechanical differences
(constants read from settings, logging instead of `print`, lazy model clients,
and detection as an HTTP call rather than an in-process model) and the one
widened signature. Everything below the `NOTEBOOK CODE` banner is
the notebook's own code.

Stages, in order:

| # | Stage | What it does |
|---|-------|--------------|
| 0 | ingest | hash, deduplicate, store in MinIO |
| 1 | orientation | detect and correct 90° rotation from the title block's position |
| 2 | detection | the YOLO service finds the title block and the text regions |
| 3 | title block OCR | **`ocr_text` mode only** — the block plus its left and above neighbour bands. The default `image_only` mode skips this and hands stage 6 one wide crop instead |
| 4 | text OCR | each region fitted to the model's image-token budget, tiled if needed |
| 5 | text structuring | BOM / revision list / reference list / other texts |
| 6 | title block structuring | metadata, validated against the numbering standard |
| 7 | filing | tree placement, revision ordering, graph sync |

### Dirty sheets

Three fields are the sheet's identity - the **drawing number**, the **revision**
and the **title** - and a sheet is rejected rather than guessed at only when:

- no title block is detected - `no_title_block`
- one of the three key fields is printed but illegible - `title_block_unreadable`;
  the detail names the field(s)

Everything else is a warning an operator reviews, never a rejection: a secondary
field that cannot be read (`title_block_fields_illegible`), two title blocks that
do not overlap (`conflicting_title_blocks`, the larger is read), a title block the
OCR could not read (the model reads its image instead), a file name that names a
different drawing (`filename_mismatch`).

A drawing number that does not follow GS-Y-00 is not dirty either: the sheet runs
the whole pipeline and is filed in the one tree, grouped by the standard's
positions with every character intact, and a `drawing_number_off_standard`
warning. A sheet with no
drawing number at all is set aside (`no_drawing_number`) - after the title block
pass has been sent back once more to look for it.

The three key fields - and the sheet number - are never corrected and never filled
from anywhere else: the title block's drawing number keeps every character as
printed (only its separators are set), a sheet number such as `AC2` or `C02` is kept
as printed, and an empty REV box stays empty.

---

## Documents, revisions and the tree

A **document** is one logical drawing, identified by its drawing number *and*
sheet number. Sheet 002 is a different document from sheet 001, not a version
of it.

A **revision** is one ingested sheet file. Revisions are kept side by side
forever; exactly one is flagged `is_latest`, and only that one reaches the graph
and the search index.

Sheets arrive in no particular order — A, then C, then B is normal — so "which
revision is current" is recomputed over the whole set on every change, never
inferred from arrival order. Ranking: `""` (first issue) < `0` < `1` ... < `99` < `A` < `A0..A9` < `B` < ... < `Z` - numbers by value, every letter above every number.

The **tree** is derived from the drawing number, not stored:

```
34-04-01-M-U4-501-003
│  │  │  │  │   │   └── sheet number   (part of the document's identity)
│  │  │  │  │   └────── serial         (not a folder level)
│  │  │  │  └────────── زیردپارتمان
│  │  │  └───────────── دپارتمان
│  │  └──────────────── بخش
│  └─────────────────── واحد
└────────────────────── کد اصلی
```

Because it is a `GROUP BY` over indexed columns rather than a stored hierarchy,
the tree can never drift out of sync with the documents. Correcting a drawing
number moves the document automatically. There is one tree, and every number
is in it by the standard's positions (`ABCD 2023/0001` under
`AB / CD / 20 / 2 / 30`).

---

## Embeddings and vectors

The embedding model (`jina-embeddings-v5-omni`) runs as its own container, from
the [embedding](https://git.irisaco.com/aig/map-assistant/msc/embedding)
repository, and speaks the OpenAI `/v1/embeddings` shape. Nothing in
the application imports it — `app/services/embeddings.py` is a plain HTTP
client, which is why the API and worker images carry no transformers install.

One vector per document, built from the latest revision and written to Qdrant.
Nothing reads from it yet: search is not built. It is kept current from the
first ingest so that switching search on later does not require re-embedding
800k documents.

The vector width is read from the service rather than hard-coded, so swapping
the embedding model needs no application change.

## The reference graph

Built from the extracted `reference_dwg` table:

```cypher
(:Document)-[:REFERENCES {description, raw, status}]->(:Document)
(:Document)-[:HAS_ITEM]->(:Item)
(:Document)-[:BY_CONTRACTOR]->(:Contractor)
(:Document)-[:IN_UNIT]->(:Unit)
(:Document)-[:IN_SECTION]->(:Section)
```

Two properties worth knowing:

- **Ingest order does not matter.** A reference to a drawing that has not been
  ingested creates a stub node (`ingested = false`). When that drawing arrives,
  the same node is completed rather than a second one being created.
- **Only the latest revision is written.** Before writing, a document's existing
  outgoing edges are deleted, so a reference removed in revision C does not
  linger from revision A.

Deleting a document that others still reference demotes its node back to a stub;
deleting one that nothing references removes the node entirely.

The graph is not exposed in the UI. Everything it does appears in the worker log.

---

## Running it

The whole stack (this repository's image, the databases, the model servers and
the panel) is started from the
[deployment](https://git.irisaco.com/aig/map-assistant/documentation/deployment)
repository, with this one cloned next to it as `backend/`. Its README covers the
clone layout, `.env`, the model weights, GPU sizing and the two GPU-free stacks.

MinIO publishes no ports. Scans are served through the authenticated API
(`GET /api/v1/documents/revisions/<uuid>/image`), so object storage has no
reason to be reachable from a browser.

### The first account

There is no default login. The API creates the first superadmin only from
`BOOTSTRAP_ADMIN_PASSWORD`, and refuses to start when the users table is empty
and that variable is unset — an archive whose first account has a password
sitting in a git history is worse than one that will not boot.

`SECRET_KEY` is enforced the same way: outside `APP_ENV=development` the API
refuses to start while it is empty or still a placeholder, because anyone who
has read this repository could otherwise mint a superadmin token.

```bash
python -c "import secrets; print(secrets.token_urlsafe(64))"   # SECRET_KEY
```

Clear `BOOTSTRAP_ADMIN_PASSWORD` once the account exists. Further accounts are
made in the panel, or with `python manage.py createsuperuser`.

### Loading the archive

Point the panel at a folder under `INGEST_ROOT` (**ورود اسناد → پویش پوشه
آرشیو**). The scan is recursive, incremental and restartable: files already
ingested are skipped by content hash, so re-running over a partially imported
folder is safe and cheap.

For a handful of sheets, the upload tab works too.

### Operations

```bash
docker compose exec api python manage.py stats
docker compose exec api python manage.py createsuperuser
docker compose exec api python manage.py requeue-pending    # after a worker crash
docker compose exec api python manage.py reconcile-graph    # rebuild Neo4j from PG
docker compose exec api python manage.py reindex            # after a manual DB edit
```

---

## Development

```bash
# backend
pip install -r requirements-dev.txt           # base + test tooling; no torch anywhere
alembic upgrade head
uvicorn app.main:app --reload --port 8080
celery -A app.tasks.celery_app worker --loglevel=info -Q pipeline
celery -A app.tasks.celery_app worker --loglevel=info -Q graph -c 4

# frontend: the frontend repository, cloned next to this one
cd ../frontend && npm install && npm run dev  # proxies /api to :8080
```

Or run the whole thing in Docker with every model faked — no GPU, no weights,
no large image built — from the deployment repository:

```bash
cd ../deployment
docker compose -f docker-compose.dev.yml up -d --build     # panel on :3000
```

`app/` is bind-mounted read-only into api and the workers, so edits take effect
on restart rather than rebuild. It is self-contained — do not combine it with
`docker-compose.yml`. See
[docs/10 §10.11](https://git.irisaco.com/aig/map-assistant/documentation/admin-panel-docs/-/blob/dev/10-deployment.md#1011-a-gpu-free-stack-for-development).

Requirements are split two ways. `requirements.txt` is the base and
`requirements-dev.txt` adds the test tooling. Neither carries a model: every one
of them — detection, OCR, structuring, embedding — is a separate HTTP service,
so the deployed api/worker image installs no torch and asks for no GPU. The
detector's own pins live in the
[detector](https://git.irisaco.com/aig/map-assistant/msc/detector) repository's
`requirements.txt`.

### Tests

Everything — the hermetic suite, the Cypher, and the end-to-end run against a
live stack — is one command:

```cmd
tests\test.cmd              REM Windows (cmd)
```
```bash
tests/test.sh               # Git Bash, macOS, Linux
```

846 tests, no skips, about two minutes. It needs the dev stack up
(`docker compose -f docker-compose.dev.yml up -d` in `../deployment`); it says
so and stops if not. The frontend's tests are in the frontend repository.

Without a stack, the hermetic suite alone needs nothing at all:

```bash
pytest -q                   # no GPU, no model servers, no database required
pytest -m "not slow"
```

Note that bare `pytest` **skips** the 161 tests that need a stack rather than
failing, so it prints green while testing two thirds of the suite. That is what
the scripts above exist to prevent — see
[tests/README.md](tests/README.md#run-everything--one-command).

The hermetic suite replaces all three of the pipeline's model calls with the
fakes in `tests/fakes/`, and runs against an in-memory SQLite database. See
[docs/14-testing.md](https://git.irisaco.com/aig/map-assistant/documentation/admin-panel-docs/-/blob/dev/14-testing.md)
for the harness, its honest divergences from PostgreSQL, and the mock model
server used for full-stack runs without a GPU
(`docker compose -f docker-compose.yml -f docker-compose.mock.yml up` in
`../deployment`).

---

## Layout

```
app/
  pipeline/core.py       pipeline_v3, ported verbatim
  models/document.py     Document / Revision / IngestBatch
  services/
    documents.py         identity, revision ordering, tree-path parsing
    indexing.py          the one place that decides "the latest changed"
    graph.py             Neo4j projection
    tree.py              derived tree + branch search
    storage.py           MinIO
  tasks/
    pipeline_task.py     process one sheet
    ingest_task.py       walk a folder
  api/v1/endpoints/      auth · users · tree · documents · ingest · system
alembic/versions/        schema migrations
tests/                   see tests/README.md
```

The rest of the system lives in its own repositories, all under
https://git.irisaco.com/aig/map-assistant: `msc/frontend` (the panel),
`msc/embedding`, `msc/detector`, `msc/model-mock` (every model faked, for the
GPU-free stacks), `documentation/deployment` (the compose files) and
`documentation/admin-panel-docs`.
