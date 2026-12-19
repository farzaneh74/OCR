#!/usr/bin/env bash
# Role dispatcher. `api` also owns the schema: migrations run in exactly one
# place so that starting three workers can't race three `alembic upgrade` runs.
set -euo pipefail

wait_for() {
  local host=$1 port=$2 name=$3
  echo "waiting for ${name} at ${host}:${port}…"
  for _ in $(seq 1 60); do
    if (echo > /dev/tcp/"${host}"/"${port}") >/dev/null 2>&1; then
      echo "${name} is up"; return 0
    fi
    sleep 2
  done
  echo "gave up waiting for ${name}" >&2; return 1
}

wait_for "${PG_HOST:-postgres}" "${PG_PORT:-5432}" postgres

case "${1:-api}" in
  api)
    echo "running migrations…"
    alembic upgrade head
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
