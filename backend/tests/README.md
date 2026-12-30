# Running the tests

The suite runs with **zero external services**. No PostgreSQL, no Redis, no
MinIO, no Neo4j, no Qdrant, no embedding server, no GPU, no model weights.
`tests/conftest.py` replaces every one of them with an autouse fixture, so a
laptop with nothing running still gets a green suite in a few seconds.

## Install

```bash
python -m venv .venv
.venv/Scripts/activate            # Windows;  source .venv/bin/activate elsewhere

pip install -r requirements-dev.txt \
    --trusted-host pypi.org \
    --trusted-host files.pythonhosted.org \
    --trusted-host pypi.python.org
```

The `--trusted-host` flags are needed on this network: the TLS-inspecting proxy
presents a certificate pip does not have in its bundle, and without them every
install dies on `SSLError: certificate verify failed`. Put them in
`pip.conf` / `pip.ini` if you get tired of typing them:

```ini
[global]
trusted-host = pypi.org
               files.pythonhosted.org
               pypi.python.org
```

`requirements-dev.txt` pulls in `requirements.txt` and adds the test tooling.
Neither carries torch or CUDA: every model is a separate container, and the
suite stubs out the detector, the OCR server and the structuring server.

## Run everything — one command

```cmd
tests\test.cmd            REM Windows (cmd)
```
```bash
tests/test.sh             # Git Bash, macOS, Linux
```

**1017 passed, 0 skipped**, about two minutes. Arguments pass straight through
to pytest, so `tests\test.cmd -x` stops at the first failure and
`tests\test.cmd -k users` runs one area.

Use these rather than assembling the command by hand. `pytest` on its own passes
and tests a good deal less than it looks like it tested:

```
pytest              864 passed, 153 skipped
tests\test.cmd     1017 passed,   0 skipped
```

Three things have to be set for a full run, and **every one of them fails by
skipping rather than erroring** — so a partial run still prints green and the
only evidence is a number in a summary line:

| | what its absence costs |
| --- | --- |
| `--e2e` | 131 end-to-end tests collected and skipped |
| `--neo4j` | 22 Cypher tests collected and skipped |
| `NEO4J_URI` | `conftest` pins an unreachable host so no stray test can touch a real graph; the Cypher tests then skip *themselves*, even under `--neo4j` |

The scripts also refuse to start if the stack is not up — rather than letting 131
tests skip for a reason nobody reads — and create the three e2e accounts first.
`e2e_manager` is the newest of them, so a database that predates it would fail
every admin-role test at login.

**Read the last line for the word `skipped`.** A full pass has none.

The frontend's tests (Vitest) live in the frontend repository and run there
with `npm test`.

## Run part of it

```bash
pytest                                  # hermetic only; no stack needed
pytest -m "not slow"                    # the developer loop
pytest -m unit                          # pure logic only
pytest tests/test_revisions.py -k rank  # one thing
pytest -x -q                            # stop at the first failure
```

Coverage is deliberately not enabled by default — it makes a single focused test
slower than the thing it is testing. Ask for it when you want it:

```bash
pytest --cov=app --cov-report=term-missing --cov-report=html
pytest --cov=app --cov-fail-under=80          # what CI enforces
```

### Markers

| marker        | means                                                              |
| ------------- | ------------------------------------------------------------------ |
| `unit`        | pure logic; no database, no I/O                                     |
| `integration` | goes through the API and the database via the `client` fixtures      |
| `slow`        | deliberately expensive; excluded with `-m "not slow"`                |
| `postgres`    | needs a real PostgreSQL; skipped unless you pass `--postgres`         |
| `neo4j`       | needs a real Neo4j; skipped unless you pass `--neo4j`                 |
| `e2e`         | needs the whole docker stack; skipped unless you pass `--e2e`          |

`--strict-markers` is on, so a mistyped marker is an error rather than a test
that silently never runs.

## The fixtures

You should not have to read `conftest.py` to write a test. This is the whole
surface:

### Database

| fixture | gives you |
| ------- | --------- |
| `db` | a `Session` on a real schema built from `Base.metadata`. Every test starts empty; everything is rolled back at the end, including anything the code under test committed. |

The API sees this *same* session, so a row you add here is visible to the next
request without a commit, and a row an endpoint wrote is visible to you without
a refresh.

### HTTP

| fixture | gives you |
| ------- | --------- |
| `client` | `TestClient`, no credentials. Use it to prove a route is protected at all. |
| `viewer_client` | authenticated as a `viewer` — everything that mutates the archive should refuse it |
| `admin_client` | authenticated as an `admin` — passes `require_admin_or_above`, must still fail `require_superadmin` |
| `superadmin_client` | authenticated as a `superadmin` — passes everything |
| `auth_headers` | `auth_headers(user)` → a Bearer header for any user you built yourself |
| `app` | the `FastAPI` instance, if you need to add your own dependency override |

### Users

`viewer_user`, `admin_user`, `superadmin_user` — real rows, because
`get_current_user` loads the user from the database on every request. Their
plaintext password is on `user.raw_password`.

### Factories

Sensible defaults, everything overridable, returns the committed row.

```python
user = make_user("qc_operator", role="admin")
doc  = make_document("34-04-01-M-U4-501", description="نقشه لوله‌کشی")
doc  = make_document("ITP-77/B")                    # non-standard, tree columns None
rev  = make_revision(doc, revision_code="A", is_latest=True)
batch = make_batch(source="folder", created_by=user)
```

`make_document` derives the core and the five tree columns from the number with
the application's own `parse_tree_path`, so you cannot accidentally build a row
the system could never produce. `make_revision` computes `revision_rank` the
same way, and gives every revision a unique `content_sha256` (the column has a
unique index). Neither touches `latest_revision_id` / `revision_count` — that is
`recompute_latest`'s job, and doing it here would hide the bugs it exists to catch.

`uuid_seq` hands out deterministic UUIDs if you need your own.

### Fakes (all autouse — request one only to make assertions)

| fixture | replaces | assert with |
| ------- | -------- | ----------- |
| `fake_storage` | MinIO | `fake_storage.objects`, `.keys()`, `.get(key)`, `.deleted`, `.moves`; seed with `.put(key, data)` |
| `fake_graph` | Neo4j | `fake_graph.names()`, `.payloads("sync_document")` |
| `fake_vectors` | Qdrant | `fake_vectors.names()`, `.payloads("upsert_document")` |
| `fake_embeddings` | the embedding container | `fake_embeddings.names()`, `.payloads("embed_document")` |

The pure functions inside those modules are **not** faked — `storage.object_key`
(which decides the archive's on-disk layout), `vectors.prepare_image`,
`embeddings.build_document_text` — because those are the parts worth asserting.
Only the calls that would open a socket are replaced, and each module's client
constructor is replaced with a loud `AssertionError` so a code path that
bypasses the fake fails the test instead of hanging on a connect.

`sheet_bytes` gives you a small but genuinely decodable PNG for upload tests.

The image/model fakes (`FakeDetector`, `FakeChatClient`, `synthetic_sheet`) live in
`tests/fakes/` and are maintained separately; import them from there.

### Celery — two modes, pick on purpose

```python
def test_upload_queues_one_task_per_sheet(admin_client, celery_tasks, sheet_bytes):
    admin_client.post("/api/v1/ingest/upload", files=[...])
    assert celery_tasks.count("pipeline.process_revision") == 1
    assert celery_tasks.queues() == {"pipeline"}

def test_sync_graph_writes_the_latest_revision(admin_client, celery_eager, fake_graph, ...):
    admin_client.patch(f"/api/v1/documents/revisions/{rev.uuid}", json={...})
    assert fake_graph.payloads("sync_document")[0]["revision_code"] == "A"
```

`celery_tasks` is autouse and **records** queued tasks without running them —
which is what an endpoint test usually wants, since "the work was queued" is the
endpoint's actual contract, and running a minutes-long GPU pipeline inline to
prove it is both slower and a weaker assertion. It also stops Celery's real
`apply_async` from reaching for Redis, which it does whether or not a broker
exists (`documents.py::retry` calls it with no `try/except` at all).

Add `celery_eager` when the test is about what the task *does*. It runs the task
inline, on this test's database connection, and still records the call — so both
kinds of assertion stay available. Exceptions propagate, which is what you want.

## SQLite vs PostgreSQL

The default engine is an in-memory SQLite built from the same `Base.metadata` the
migrations are generated from. Three things are worth knowing:

1. **`JSONB` columns work**, via a compiler shim in `conftest.py` that renders
   them as SQLite `JSON`. Reads and writes round-trip dicts and lists
   identically. Only the DDL differs.
2. **`DateTime(timezone=True)` comes back naive.** SQLite has no timezone type,
   so `document.created_at.tzinfo` is `None` here and a real offset on
   PostgreSQL. Compare with `.replace(tzinfo=None)` or with a delta, not with an
   aware datetime.
3. **Text search is not the same engine.** `ILIKE` becomes `lower() LIKE lower()`,
   which for Persian is a plain substring match, and the `gin_trgm_ops` index on
   `documents.description` does nothing. Substring search behaves the same;
   similarity ranking does not exist here.

If you need the real thing, mark the test `@pytest.mark.postgres` and run:

```bash
createdb naghshekhani_test
export TEST_DATABASE_URL=postgresql+psycopg2://admin:admin@localhost:5432/naghshekhani_test
pytest --postgres -m postgres
```

The schema declares a `gin_trgm_ops` index, so the harness runs
`CREATE EXTENSION IF NOT EXISTS pg_trgm` before `create_all` — the role needs to
be allowed to do that. Without `--postgres` these tests are skipped, so CI never
needs a database.

## SQL Server

Production runs on SQL Server. `tests/integration/test_sqlserver_database.py`
checks what that needs without a server: the DDL compiled for SQL Server
(NVARCHAR, DATETIME2, no ON DELETE, filtered unique indexes, index sizes), the
emulated delete rules, the `in_ids` OPENJSON filter, the settings URL, and the
schema creation and PostgreSQL copy. To run the whole suite against a real one
(ODBC Driver 18 installed; the database is created and emptied for you):

```bash
export TEST_DATABASE_URL='mssql+pyodbc://sa:<password>@localhost:1433/naghshekhani_test?driver=ODBC+Driver+18+for+SQL+Server&Encrypt=yes&TrustServerCertificate=yes&LongAsMax=Yes'
pytest --mssql
```

### Neo4j, and the one thing the fake cannot check

`fake_graph` is autouse: it replaces `sync_document` and points `get_driver` at
a loud failure, which is what the rest of the suite wants — those tests ask
*was a sync dispatched*, not *what did the Cypher do*. The cost is that
`UPSERT_DOCUMENT` itself, where the interesting mistakes live, is never executed
by a default run. Two bugs sat in it behind a green suite: the attribute edges
were MERGE-only, so correcting a contractor left the document attached to the
old one *and* the new, and detaching an `Item` left the node behind with no
relationships at all.

`tests/integration/test_graph_upsert_cypher.py` runs the real statement against
a real database. Mark such a test `@pytest.mark.neo4j` and run:

```bash
# the dev stack publishes bolt on 127.0.0.1
NEO4J_URI=bolt://localhost:7687 pytest --neo4j -m neo4j
```

Every node it creates is prefixed `__pytest__` and purged before and after each
test, so it is safe to point at the dev stack's graph. Without `--neo4j` these
tests are skipped — a green default run is not evidence that they passed.

### End-to-end, against the running stack

`tests/e2e/` is the other end of the scale from everything above: no fakes at
all, no SQLite. It uploads a sheet through the real API, lets the real workers
process it, corrects it, and then reads the result back out of PostgreSQL, Neo4j
and Qdrant to check the correction actually took effect.

```bash
docker compose -f docker-compose.dev.yml up -d     # in ../deployment
python tests/e2e/bootstrap_users.py
pytest --e2e
```

And the whole lot — unit, the Cypher, and end-to-end — in one run:

```bash
NEO4J_URI=bolt://localhost:7687 pytest --e2e --neo4j
```

It exists because the fakes have a blind spot they cannot see past: they record
what they were *asked* to do, never what happened. Three live bugs were invisible
to a green run of this suite — Cypher that left a document attached to two
contractors, an `api` container with `INGEST_ROOT` set but no archive mounted,
and a role value the database accepted and the response model refused. See
`tests/e2e/README.md`.

## Things that will waste your afternoon if you do not know them

- **`get_settings()` is `lru_cache`d, and half the app calls it at *import*
  time** and keeps the result in a module global. Monkeypatching the Settings
  object in a fixture changes nothing. `conftest.py` sets the values in the
  environment before `app` is imported at all and clears the cache once. To
  change a setting for one test, patch the attribute on the module that reads
  it: `monkeypatch.setattr(ingest_module.settings, "ingest_root", str(tmp_path))`.
- **The lifespan does not run.** `TestClient` is never entered as a context
  manager, on purpose — the lifespan pings PostgreSQL, makes a MinIO bucket,
  applies the Neo4j schema, and seeds a superadmin called `admin`, which would
  show up in every user-listing test as a row nobody created. If your test needs
  startup behaviour, call the piece you care about directly.
- **`TestClient` re-raises server exceptions by default,** so a bug in an
  endpoint arrives as its own traceback rather than as a 500. To assert the
  500-with-`request_id` response shape that `app/main.py` produces, build your
  own: `TestClient(app, raise_server_exceptions=False)`.
- **bcrypt runs at 4 rounds here** (`pwd_context.update(bcrypt__rounds=4)` in
  `conftest.py`). At production cost, three user fixtures plus a login is nearly
  a second of key stretching per test. Hashes made at the default cost still
  verify, so a hardcoded one in a test still works.
- **Only `SELECT 1` may use its own connection.** `check_db_connection()` behind
  `GET /health` opens one; the harness gives it a separate unpooled engine over
  the same shared-cache database so it cannot disturb the per-test transaction.
  Anything else that opens its own connection and reads a *table* mid-test will
  get `database table is locked` — give it a `Session` instead.
