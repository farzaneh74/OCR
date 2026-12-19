# End-to-end tests

These run against a **live stack** — the real API, the real PostgreSQL, the real
Neo4j, the real Qdrant, the real MinIO, and real Celery workers. Nothing is
faked.

```bash
docker compose -f docker-compose.dev.yml up -d
```

Then everything in one run — 846 tests, about two minutes:

```cmd
tests\test.cmd              REM Windows (cmd)
```
```bash
tests/test.sh               # Git Bash, macOS, Linux
```

161 of that total are gated tests, roughly half the wall time. The scripts
bootstrap the accounts and set the three flags that would otherwise skip
silently; by hand it is

```bash
python tests/e2e/bootstrap_users.py      # once per stack
NEO4J_URI=bolt://localhost:7687 pytest --e2e --neo4j
```

## Why this exists next to `tests/`

`tests/` is deliberately hermetic. `tests/conftest.py` pins the app engine to
SQLite and installs autouse fakes for MinIO, Neo4j, Qdrant, the embedding
service and Celery, and points `graph.get_driver` at a function that *raises* —
so that no unit test can accidentally reach a real service. That is the right
design for a suite of six hundred tests that has to run in nine seconds.

The cost is a blind spot, and it is not a small one: a fake records what it was
*asked* to do, never what actually happened. The suite could go green with

- Cypher that attaches a document to two contractors at once,
- an `api` container that has `INGEST_ROOT` in its environment but no archive
  mounted, so the folder picker 404s on every request,
- a role value the database accepts and the response model refuses, turning
  `GET /users/me` into a 500.

All three of those were real, all three were live at the same time, and all
three were invisible to a green `pytest`. Every one is now covered here.

So the division is: `tests/` asks *did the code do the right thing*, `e2e/` asks
*did it actually take effect*. Neither replaces the other.

Everything here is marked `e2e` and gated behind `--e2e`, the same way
`postgres`- and `neo4j`-marked tests are gated behind their own flags. A plain
`pytest` collects them, reports them as skipped and stays hermetic — so the
default developer loop is still ten seconds and needs nothing running.

## What is covered

| file | question it answers |
| --- | --- |
| `test_edit_takes_effect.py` | an operator corrects a sheet — does it reach PostgreSQL, Neo4j *and* Qdrant, and does the old value go away |
| `test_auth_and_permissions.py` | tokens, refresh, and whether a `viewer` can actually perform the writes the panel hides |
| `test_lifecycle_and_ingest.py` | reset, retry, delete, revision promotion, upload, de-duplication, folder scan, path-escape refusal, image round-trip |
| `test_browsing_and_admin.py` | listing, search, the tree, system endpoints, user CRUD, password rotation |

### The assertion style that matters

Throughout `test_edit_takes_effect.py` the assertions are equality, not
membership:

```python
assert graph.contractors(number) == ["THE CORRECTED ONE"]   # catches the bug
assert "THE CORRECTED ONE" in graph.contractors(number)     # would not have
```

The incident this suite was written after was a document attached to the old
contractor *and* the new one. A membership assertion passes happily throughout
it. Prefer equality on the whole set whenever a mirror is supposed to *replace*
state rather than add to it.

## Waiting

Every mirror is written by a Celery worker after the request has already
returned, so "the API said 200" and "the graph agrees" are separated by real
time. Use `wait_until`, never `sleep`:

```python
wait_until(lambda: graph.contractors(number) == ["NEW"],
           message="graph never showed the corrected contractor")
```

It polls, returns the first truthy value, and on timeout reports the last
exception the predicate raised — a predicate that spent 45 seconds raising
`ConnectionError` should not fail with "condition never became true".

## Test data

Sheets are uploaded through the real API and processed by the real pipeline; on
the dev stack the model servers are mocks that invent a title block, so the
*content* is arbitrary but the *path* is genuine.

Everything the suite creates carries the note `__e2e__`, and a session-scoped
autouse fixture deletes those documents and their ingest batches at the end. It
is scoped to what the suite made — a shared dev database is still somebody's
working data, and a suite that truncates tables is one wrong `E2E_PG_URL` away
from being an expensive mistake.

Set `E2E_KEEP_ON_FAILURE=1` to keep the data when something fails, so you can go
and look at it.

## Pointing it somewhere else

Every endpoint is an environment variable, defaulting to what
`docker-compose.dev.yml` publishes:

| variable | default |
| --- | --- |
| `E2E_API_URL` | `http://localhost:8080` |
| `E2E_PG_URL` | `postgresql+psycopg2://admin:admin@localhost:5432/naghshekhani` |
| `E2E_NEO4J_URL` | `bolt://localhost:7687` |
| `E2E_QDRANT_URL` | `http://localhost:16333` |
| `E2E_ADMIN_USER` / `E2E_ADMIN_PASSWORD` | `e2e_admin` / `e2e-Passw0rd!` |
| `E2E_VIEWER_USER` / `E2E_VIEWER_PASSWORD` | `e2e_viewer` / `e2e-Passw0rd!` |

The accounts are dedicated ones, not the deployment's own `admin`: the suite
rotates passwords and deletes users, and doing that to a real operator's account
would lock them out.

**Do not point this at production.** It uploads sheets, edits documents and
deletes them.
