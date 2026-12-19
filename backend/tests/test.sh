#!/usr/bin/env bash
# One command, everything.
#
#     tests/test.sh
#
# Runs every backend test: the hermetic suite, the Cypher the fake Neo4j cannot
# check, and the end-to-end suite against the running docker stack. The
# frontend's Vitest suite is in the frontend repository: `npm test` there.
#
# Why this file exists rather than a line in a README: the full run needs three
# things set that are easy to get wrong individually, and each one FAILS QUIETLY
# by skipping rather than erroring — so a run that silently tested half of what
# you thought it did still prints green.
#
#   --e2e            without it, 131 e2e tests are collected and skipped
#   --neo4j          without it, 22 Cypher tests are collected and skipped
#   NEO4J_URI        conftest pins an unreachable host so a stray test can
#                    never touch a real graph by accident; the Cypher tests
#                    skip THEMSELVES if it is not pointed somewhere real
#
# Check the tail of the output for "skipped". A full pass has none.
set -euo pipefail

# The repo root, whatever directory this was invoked from. The script lives in
# tests/ but every path below — the virtualenv, the compose file, pytest's
# rootdir — is relative to the root.
cd "$(dirname "$0")/.."

PY=.venv/Scripts/python.exe
[ -x "$PY" ] || PY=.venv/bin/python
[ -x "$PY" ] || { echo "no virtualenv — see tests/README.md"; exit 1; }

# The stack has to be up for the e2e half. Say so plainly instead of letting 131
# tests skip with a reason nobody reads.
if ! curl -fsS http://localhost:8000/health >/dev/null 2>&1; then
  echo "The API is not answering on :8000."
  echo "Start it first, in ../deployment:  docker compose -f docker-compose.dev.yml up -d"
  exit 1
fi

# The three e2e accounts — superadmin, admin, viewer. Idempotent, and it must
# run before the suite: the fixtures log in as all three, and a dev database
# that has been recreated has none of them. `e2e_manager` is the newest and the
# one most likely to be missing from an older database.
"$PY" tests/e2e/bootstrap_users.py

NEO4J_URI="${NEO4J_URI:-bolt://localhost:7687}" \
  "$PY" -m pytest --e2e --neo4j "$@"
