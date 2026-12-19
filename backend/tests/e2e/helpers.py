"""Where the stack is, and the handful of things every e2e test needs.

Separate from `conftest.py` so the test modules can import these by name
without importing a conftest — fixtures live there, plain functions live here.
"""
from __future__ import annotations

import os
import time
import uuid as uuid_mod
from io import BytesIO

import httpx

# ─── Where the stack is ──────────────────────────────────────────────────────
# Defaults match docker-compose.dev.yml's published ports. Every one is
# overridable so the same suite can be pointed at a staging stack.
API_URL = os.getenv("E2E_API_URL", "http://localhost:8080")
PG_URL = os.getenv(
    "E2E_PG_URL", "postgresql+psycopg2://admin:admin@localhost:5432/naghshekhani")
NEO4J_URL = os.getenv("E2E_NEO4J_URL", "bolt://localhost:7687")
NEO4J_AUTH = (os.getenv("E2E_NEO4J_USER", "neo4j"),
              os.getenv("E2E_NEO4J_PASSWORD", "admin1234"))
QDRANT_URL = os.getenv("E2E_QDRANT_URL", "http://localhost:16333")
QDRANT_COLLECTION = os.getenv("E2E_QDRANT_COLLECTION", "documents")

# ADMIN is a SUPERADMIN. The name is historical and the distinction is the
# whole reason MANAGER exists below: for a long time this suite had two
# accounts for three roles, so every "admin" assertion was really testing a
# superadmin and the plain `admin` role was never exercised by anything.
#
# That gap shipped a real bug. The panel's rail shows the کاربران entry to
# admin-or-above, `GET /users` required superadmin, and no test could see the
# disagreement because no test ever logged in as the role caught in the middle.
ADMIN = (os.getenv("E2E_ADMIN_USER", "e2e_admin"),
         os.getenv("E2E_ADMIN_PASSWORD", "e2e-Passw0rd!"))
MANAGER = (os.getenv("E2E_MANAGER_USER", "e2e_manager"),
           os.getenv("E2E_MANAGER_PASSWORD", "e2e-Passw0rd!"))
VIEWER = (os.getenv("E2E_VIEWER_USER", "e2e_viewer"),
          os.getenv("E2E_VIEWER_PASSWORD", "e2e-Passw0rd!"))

# Note left on everything this suite uploads, so the cleanup fixture can find
# its own work and nothing else in a shared dev database.
E2E_NOTE = "__e2e__"

REVISION = "/api/v1/documents/revisions/{uuid}"


# ─── Waiting for the workers ─────────────────────────────────────────────────

class Timeout(AssertionError):
    pass


def wait_until(predicate, *, timeout: float = 45.0, interval: float = 0.5,
               message: str = "condition never became true"):
    """Poll until `predicate` returns something truthy, then return it.

    Every mirror in this system is updated by a Celery worker after the request
    has already returned, so "the API said 200" and "the graph agrees" are
    separated by real time. Tests that assert the second immediately are flaky;
    tests that sleep a fixed two seconds are slow AND flaky. This polls.

    The last exception raised by the predicate is reported on timeout — a
    predicate that has been raising ConnectionError for 45 seconds should not
    fail with a bare "condition never became true".
    """
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            outcome = predicate()
            if outcome:
                return outcome
        except Exception as exc:  # noqa: BLE001 - reported below
            last_error = exc
        time.sleep(interval)
    suffix = f" (last error: {type(last_error).__name__}: {last_error})" if last_error else ""
    raise Timeout(f"{message} within {timeout:g}s{suffix}")


# ─── Talking to the API ──────────────────────────────────────────────────────

def login(username: str, password: str) -> str:
    response = httpx.post(f"{API_URL}/api/v1/auth/login",
                          json={"username": username, "password": password},
                          timeout=30)
    assert response.status_code == 200, (
        f"could not log in as {username!r}: {response.status_code} {response.text[:200]}. "
        f"Run: python tests/e2e/bootstrap_users.py")
    return response.json()["access_token"]


class ApiClient:
    """Thin wrapper so tests read as `api.patch(path, json=...)`."""

    def __init__(self, token: str | None):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        self._client = httpx.Client(base_url=API_URL, headers=headers, timeout=60)
        self.token = token

    def __getattr__(self, name):
        return getattr(self._client, name)

    def close(self):
        self._client.close()


# ─── Sheets ──────────────────────────────────────────────────────────────────

# Stamped into every generated sheet, so the same label produces different BYTES
# on every run of the suite.
#
# Uploads de-duplicate on a UNIQUE content_sha256, which is a real guarantee and
# not one to work around. But the generator was deterministic: `make_sheet_png
# ("bystander")` produced identical bytes forever, so the first run to leave a
# sheet behind — an interrupted session, a teardown that could not finish —
# poisoned every run after it. The upload came back `accepted: 0` and the test
# failed on a stale row from days ago rather than on anything it was testing.
#
# Two call sites had already patched this locally by putting a uuid in their
# label, which fixed those two and left the cause in place. It belongs here: an
# upload meant to create a NEW sheet must look new.
#
# Per-session rather than per-call, deliberately — `test_uploading_the_same_
# bytes_twice_is_a_duplicate` needs two identical payloads from one label, and
# it gets them as long as the nonce is stable for the process.
RUN_ID = uuid_mod.uuid4().hex[:12]


def make_sheet_png(label: str) -> bytes:
    """A plausible-looking sheet, unique to this run of the suite.

    Content is irrelevant to the assertions — the dev stack runs mock model
    servers that invent a title block regardless — but it has to be a real
    image, because the pipeline opens it before anything else happens.
    """
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (1600, 1100), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle([1100, 900, 1580, 1080], outline="black", width=3)
    draw.text((1120, 940), f"E2E {label}", fill="black")
    # The nonce has to be part of the IMAGE, not the filename or the note:
    # content_sha256 is taken over the file's bytes and nothing else.
    draw.text((1120, 1000), RUN_ID, fill="black")
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def upload_sheet(api, label: str) -> str:
    """Upload one sheet and return its revision uuid."""
    response = api.post(
        "/api/v1/ingest/upload",
        files={"files": (f"e2e_{label}.png", make_sheet_png(label), "image/png")},
        data={"note": f"{E2E_NOTE} {label}"},
    )
    assert response.status_code == 202, f"upload failed: {response.status_code} {response.text[:300]}"
    body = response.json()
    assert body["accepted"] == 1, f"sheet was not accepted: {body}"
    return body["revisions"][0]


def revision_status(pg, revision_uuid: str) -> str | None:
    from sqlalchemy import select

    from app.models.document import Revision

    session = pg()
    try:
        revision = session.execute(
            select(Revision).where(Revision.uuid == revision_uuid)
        ).scalar_one_or_none()
        return revision.status if revision else None
    finally:
        session.close()
