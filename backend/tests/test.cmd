@echo off
setlocal
rem One command, everything — the Windows twin of ./test.sh.
rem
rem     tests\test.cmd
rem
rem Runs every backend test: the hermetic suite, the Cypher the fake Neo4j
rem cannot check, and the end-to-end suite against the running docker stack.
rem The frontend's Vitest suite is in the frontend repository: `npm test` there.
rem
rem This exists so the full run does not depend on having a Git Bash prompt
rem open. It is native cmd — no bash, no PowerShell — because PowerShell is
rem blocked on this machine.
rem
rem The full run needs three things set, and each one FAILS QUIETLY by skipping
rem rather than erroring, so a run that tested two thirds of what you thought
rem still prints green:
rem
rem   --e2e        without it, 131 e2e tests are collected and skipped
rem   --neo4j      without it, 22 Cypher tests are collected and skipped
rem   NEO4J_URI    conftest pins an unreachable host so a stray test can never
rem                touch a real graph by accident; the Cypher tests skip
rem                THEMSELVES if it is not pointed somewhere real
rem
rem Check the tail of the output for "skipped". A full pass has none.

rem The repo root, whatever directory this was invoked from. The script lives
rem in tests\ but every path below — the virtualenv, the compose file,
rem pytest's rootdir — is relative to the root.
cd /d "%~dp0.."

set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo No virtualenv at .venv — see tests\README.md
  exit /b 1
)

rem The stack has to be up for the e2e half. Say so plainly rather than letting
rem 131 tests skip with a reason buried in the summary.
curl -fsS http://localhost:8000/health >nul 2>&1
if errorlevel 1 (
  echo The API is not answering on :8000.
  echo Start it first, in ..\deployment:  docker compose -f docker-compose.dev.yml up -d
  exit /b 1
)

rem The three e2e accounts — superadmin, admin, viewer. Idempotent, and it must
rem run before the suite: the fixtures log in as all three, and a dev database
rem that has been recreated has none of them. e2e_manager is the newest and the
rem one most likely to be missing from an older database.
"%PY%" tests\e2e\bootstrap_users.py
if errorlevel 1 exit /b 1

if not defined NEO4J_URI set "NEO4J_URI=bolt://localhost:7687"

"%PY%" -m pytest --e2e --neo4j %*
exit /b %errorlevel%
