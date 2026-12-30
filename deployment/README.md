# دستیار هوشمند نقشه‌خوانی — استقرار

راه‌اندازی کل سامانه با Docker Compose. کد هر سرویس در ریپوی خودش است؛ این ریپو
فقط فایل‌هایی را دارد که آن‌ها را کنار هم اجرا می‌کنند.

---

## What is in here

| File | What it is |
|---|---|
| `docker-compose.yml` | The production stack: the databases, the four model servers (GPU), the API and its workers, and the panel |
| `docker-compose.mock.yml` | An override for `docker-compose.yml` that swaps the four model servers for the mock: the production topology with no GPU |
| `docker-compose.dev.yml` | The development stack, self-contained: real databases and application, mocked models, `../backend/app` mounted live |
| `.env.example` | Every setting the stack and the application read. Copy it to `.env` |
| `nginx.conf` | The panel's front door: `/api` to the API, everything else to the frontend. A template, filled from `API_UPSTREAM` / `FRONTEND_UPSTREAM` when nginx starts |
| `scripts/download-models.sh` | Downloads the OCR and structuring model weights into `models/` |
| `models/` | Model weights, mounted into `llama`, `vllm` and `detector`. Only its README is in git |
| `archive/` | The default `ARCHIVE_PATH`: a local drop zone for sheets to ingest. Empty in git |

## The repositories

The compose files build images from the other repositories by relative path, so
those repositories must be cloned **next to this one, under these exact
directory names**:

```
map-assistant/
├── deployment/    this repository. Run every command from here
├── backend/       api, worker, graph-worker, ingest-worker
├── frontend/      frontend (the panel)
├── embedding/     embedding                docker-compose.yml only
├── detector/      detector                 docker-compose.yml only
└── model-mock/    the four mocked models   docker-compose.dev.yml and docker-compose.mock.yml only
```

```bash
mkdir map-assistant && cd map-assistant
B=https://git.irisaco.com/aig/map-assistant
git clone -b dev $B/documentation/deployment.git
git clone -b dev $B/msc/backend.git
git clone -b dev $B/msc/frontend.git
git clone -b dev $B/msc/embedding.git
git clone -b dev $B/msc/detector.git
git clone -b dev $B/msc/model-mock.git
cd deployment
```

A machine only needs the repositories its compose file builds: a development
laptop can skip `embedding` and `detector`, a GPU server can skip `model-mock`, and
the panel's server needs only `deployment` and `frontend`.

The documentation is in its own repository,
[admin-panel-docs](https://git.irisaco.com/aig/map-assistant/documentation/admin-panel-docs).
It was written when everything lived in one repository, so where it names
`services/embedding`, `services/detector`, `mocks/model_server` or
`frontend/nginx.conf`, read the `embedding`, `detector` and `model-mock`
repositories and this repository's `nginx.conf`.

---

## Production

### 1. Configure

```bash
cp .env.example .env
```

Then, at minimum:

| Variable | Why |
|---|---|
| `SECRET_KEY` | **Required.** The API refuses to start outside development while it is empty or a placeholder. Generate one with `python -c "import secrets; print(secrets.token_urlsafe(64))"` |
| `BOOTSTRAP_ADMIN_PASSWORD` | **Required on the first start.** There is no default login: the first superadmin is created from this, only while the users table is empty. Clear it once the account exists |
| `CORS_ALLOWED_ORIGINS` | The panel's real origin, e.g. `http://panel.plant.local`, not `*` |
| `MSSQL_PASSWORD`, `MSSQL_SA_PASSWORD`, `MINIO_ACCESS_KEY`, `MINIO_SECRET_KEY`, `NEO4J_PASSWORD` | Change them from the defaults. `MSSQL_SA_PASSWORD` only takes effect when the `mssqldata` volume is first created, and SQL Server refuses a weak one |
| `MSSQL_PID` | The SQL Server edition you are licensed for. The default, Express, is free but limited to 10 GB per database |
| `ARCHIVE_PATH` | The drawing archive on the host. Mounted read-only at `/data/archive` |
| `PROMETHEUS_URL` | The Prometheus the monitoring pages read servers, GPUs and model servers from. Empty: those pages say it is not configured |

### 2. Model weights

On a machine **with** internet access:

```bash
./scripts/download-models.sh          # OCR GGUFs + the structuring model
cp /path/to/best-26s.pt models/       # your trained detector checkpoint
```

Then move the whole `map-assistant/` directory, sibling repositories and
`models/` included, to the air-gapped host. Nothing downloads at run time. The
embedding model is the exception to `models/`: its weights are baked into the
`embedding` image while it builds.

`best-26s.pt` is mounted into the `detector` container, not baked into any
image. Without it the detector never goes healthy, and no worker starts.

### 3. Start

```bash
docker compose up -d --build
docker compose up -d --scale worker=4      # as many as the model servers can keep fed
```

| Service | URL |
|---|---|
| Panel | http://localhost:3000 |
| API docs | http://localhost:8080/docs |
| Neo4j browser | http://localhost:7474 (localhost only) |
| Qdrant | http://localhost:6333 (localhost only) |

**GPU sizing.** Four containers want a GPU: `detector`, `llama`, `vllm` and
`embedding`. Nothing else does. `Qwen3.6-35B-A3B-FP8` needs ~35 GB for its
weights alone and will not load on one 32 GB card; on that hardware set
`--tensor-parallel-size 2` on `vllm` and pin the other three to other cards with
`device_ids`. See the comment block at the top of `docker-compose.yml`.

### The panel on its own server

In production the API runs on a separate server. On the panel's server, point
`API_UPSTREAM` in `.env` at it (scheme, host and port, no path), then:

```bash
docker compose up -d --build nginx      # starts nginx and frontend, nothing else
```

---

## Without a GPU

### Development: `docker-compose.dev.yml`

Real databases and the real application; the four models are served by the
mock. No GPU, no weights, no large image.

```bash
cp .env.example .env                    # set BOOTSTRAP_ADMIN_PASSWORD
docker compose -f docker-compose.dev.yml up -d --build
```

The file sets `APP_ENV=development` and a throwaway `SECRET_KEY` itself, but
the first start still needs `BOOTSTRAP_ADMIN_PASSWORD`: an empty users table
with no password is a startup failure in every environment.

| Service | URL |
|---|---|
| Panel | http://localhost:3000 |
| API docs | http://localhost:8080/docs |
| MinIO console | http://127.0.0.1:9001 |
| Neo4j browser | http://127.0.0.1:7474 |
| Qdrant | http://127.0.0.1:16333/dashboard |

Each host port is a variable in `.env` (`API_HOST_PORT`, `FRONTEND_HOST_PORT`,
and the rest listed at the end of `.env.example`). On Windows a port can be
reserved with nothing listening on it, and `up` then fails with "An attempt was
made to access a socket in a way forbidden by its access permissions". Check
with `netsh interface ipv4 show excludedportrange protocol=tcp`; where 8080 is
reserved, set `API_HOST_PORT=18080` and read the API docs at
http://localhost:18080/docs. The panel is unaffected: nginx reaches the API
inside the compose network.

The monitoring pages (پایش) need a Prometheus, which this stack does not run.
Without `PROMETHEUS_URL` they say so, and still show the model health checks and
the run history.

`../backend/app`, `manage.py` and `alembic/` are mounted read-only into the API
and the workers, so a backend change takes effect on restart, not rebuild:

```bash
docker compose -f docker-compose.dev.yml restart api worker graph-worker ingest-worker
```

The frontend is built into its image, so a frontend change needs
`docker compose -f docker-compose.dev.yml up -d --build frontend`.

This file is self-contained. Do not combine it with `docker-compose.yml`. The
model answers are canned, so never point it at an archive you intend to keep.
The backend's full test run (`tests/test.sh` in `backend`) needs this stack up.

### The production topology with mocked models

```bash
docker compose -f docker-compose.yml -f docker-compose.mock.yml up -d --build
```

Everything comes from `docker-compose.yml`, with the four model servers swapped
for the mock. Use it to check that the production stack starts; use the dev
file for everything else. Needs Docker Compose v2.24 or newer.

---

## Operations

```bash
docker compose exec api python manage.py stats
docker compose exec api python manage.py createsuperuser
docker compose exec api python manage.py requeue-pending    # after a worker crash
docker compose exec api python manage.py reconcile-graph    # rebuild Neo4j from SQL Server
docker compose exec api python manage.py reindex            # after a manual database edit
```

### SQL Server

The archive's database is SQL Server 2022 (the `sqlserver` service; the
RHEL-based image, whose OpenSSL passes the FIPS self-test on servers that run
in FIPS mode). The api creates the database on its first start, and every
table in it. To use a SQL Server you already run instead, set `MSSQL_HOST` and
`MSSQL_PORT` to it in `.env`; the login needs rights to create the database,
or a DBA creates an empty one with that name first and makes the login
`db_owner` in it. It must be SQL Server 2016 or newer, with the database at
compatibility level 130 or higher and `READ_COMMITTED_SNAPSHOT` on.

The backend image reaches it through Microsoft's ODBC Driver 18, installed from
`backend/docker/odbc` (no apt needed during the build). The build refuses any
library that would abort the process on a FIPS-enabled server with
"FATAL FIPS SELFTEST FAILURE", which is what `pymssql` does.

### Moving from PostgreSQL to SQL Server

A server that ran the PostgreSQL version moves its data across once.
PostgreSQL is kept, stopped, behind the `legacy-postgres` profile until you are
satisfied; its `pgdata` volume is never deleted for you.

On the server that runs the database (`api`):

```bash
# 1. While the old version still runs: a backup, and nothing writing.
docker compose exec -T postgres pg_dump -U admin naghshekhani > naghshekhani-postgres.sql
docker compose stop api worker graph-worker ingest-worker

# 2. The new code, and the SQL Server settings in .env (see .env.example,
#    "SQL Server"). Keep the PG_* lines as they are: the copy reads the old
#    database through them.
git pull
docker compose build api worker graph-worker ingest-worker

# 3. Start SQL Server and the old PostgreSQL, then copy. The copy creates the
#    database and every table, copies each table, and checks that every one has
#    as many rows as before. It stops without writing if SQL Server already
#    holds data (add --replace to delete that and copy again).
docker compose --profile legacy-postgres up -d sqlserver postgres
docker compose --profile legacy-postgres run --rm api shell copy-from-postgres

# 4. Start everything on SQL Server, and stop PostgreSQL.
docker compose up -d
docker compose --profile legacy-postgres stop postgres
```

A server that runs only workers needs only its `.env`: `MSSQL_HOST` set to the
database server's address (and, on that server, `MSSQL_BIND=0.0.0.0` so the
port is published beyond localhost), then `docker compose up -d --build`.

Once the archive has run on SQL Server long enough to trust, the old data can
go: `docker compose --profile legacy-postgres rm -f postgres` and
`docker volume rm <project>_pgdata`, plus the `PG_*` lines in `.env`.

### Updating

Pull every repository, then rebuild:

```bash
for r in . ../backend ../frontend ../embedding ../detector ../model-mock; do
  [ -d "$r" ] && git -C "$r" pull
done
docker compose up -d --build
```

### A network that inspects TLS

If an image build fails with `unable to get local issuer certificate`, the
network re-signs HTTPS. Put its CA certificate (`.crt`) in
`../backend/docker/ca-certs/`, and in `../model-mock/ca-certs/` for the mock, then
build again. Certificates in those directories are gitignored.
