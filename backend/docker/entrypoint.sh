#!/usr/bin/env bash
# Role dispatcher. `api` also owns the schema: migrations run in exactly one
# place so that starting three workers can't race three `alembic upgrade` runs.
set -euo pipefail

wait_for() {
  local host=$1 port=$2 name=$3
  echo "waiting for ${name} at ${host}:${port}…"
  for _ in $(seq 1 60); do
    # `timeout`: a firewall that drops the packets instead of refusing them
    # would otherwise hold each attempt for minutes, and this loop for hours.
    if timeout 3 bash -c 'echo > "/dev/tcp/$0/$1"' "${host}" "${port}" >/dev/null 2>&1; then
      echo "${name} is up"; return 0
    fi
    sleep 2
  done
  echo "gave up waiting for ${name} at ${host}:${port}: check the address, the port and the firewall" >&2
  return 1
}

# Settings under another name are ignored, and the defaults (sqlserver:1433)
# would be used without a word. MSSQL is Microsoft SQL Server, not MySQL.
if [ -z "${MSSQL_HOST:-}" ] && [ -z "${DATABASE_URL:-}" ]; then
  echo "MSSQL_HOST is not set. The SQL Server settings in .env are MSSQL_HOST, MSSQL_PORT," >&2
  echo "MSSQL_DATABASE, MSSQL_USER and MSSQL_PASSWORD (not SQLSERVER_* and not MYSQL_*)." >&2
  exit 1
fi

# Only for a SQL Server too old for current TLS: see docker/openssl-legacy-tls.cnf.
case "${MSSQL_LEGACY_TLS:-false}" in
  true|1|yes) export OPENSSL_CONF=/etc/ssl/openssl-legacy-tls.cnf
              echo "MSSQL_LEGACY_TLS: allowing TLS 1.0 and weak certificates for SQL Server" ;;
esac

wait_for "${MSSQL_HOST:-sqlserver}" "${MSSQL_PORT:-1433}" sqlserver

case "${1:-api}" in
  api)
    # Creates the SQL Server database if it is missing, every table on a new
    # database, or upgrades an existing one. See app/db/schema.py.
    echo "running migrations…"
    python manage.py migrate
    exec uvicorn app.main:app --host 0.0.0.0 --port 8080 --proxy-headers
    ;;
  worker)
    # One sheet at a time per process: the work is model-server-bound, so
    # concurrency here would only queue requests at the model servers. This
    # container holds no model of its own.
    #
    # `pipeline` ONLY. This used to also consume `graph`, which meant the two
    # mirror syncs every sheet produces - milliseconds of work each, and twice
    # as numerous as the sheets themselves - waited behind a sheet that takes
    # minutes. With prefetch 1 and concurrency 1 that is strict head-of-line
    # blocking: the graph and the vector index ran minutes behind the database
    # for no reason. They have their own worker now.
    exec celery -A app.tasks.celery_app worker \
      --loglevel=info --queues=pipeline --concurrency="${WORKER_CONCURRENCY:-1}" \
      --hostname="pipeline@%h"
    ;;
  graph-worker)
    # The Neo4j and Qdrant mirror syncs. Short, IO-bound, and safe to run
    # several at once - they touch one document each and the pipeline worker is
    # not waiting on them. Higher concurrency than the sheet worker on purpose.
    exec celery -A app.tasks.celery_app worker \
      --loglevel=info --queues=graph \
      --concurrency="${GRAPH_WORKER_CONCURRENCY:-4}" \
      --hostname="graph@%h"
    ;;
  ingest-worker)
    # Folder scans are IO-bound and must not sit behind a queue of pipeline work.
    exec celery -A app.tasks.celery_app worker \
      --loglevel=info --queues=ingest --concurrency=1 --hostname="ingest@%h"
    ;;
  shell)  exec python manage.py "${@:2}" ;;
  *)      exec "$@" ;;
esac
