"""Who may call what.

This module is one table and three tests. The table is the authorisation
contract of the whole API: every route, every method, every role. It exists
because the bugs it catches are the expensive kind — a missing dependency on a
single endpoint is invisible in review, passes every functional test, and is
only discovered by whoever finds their read-only account writing to the
archive.

That is not hypothetical here. `POST /ingest/upload` was declared with
`get_current_user` instead of `require_admin_or_above`, so a `viewer` — the
role the panel presents to a ناظر as read-only — could stage sheets into the
archive and queue unbounded GPU pipeline work. Nothing else in the suite would
have noticed; the endpoint worked perfectly, for everyone.

Two rules make the table hold its value:

  * a route's expectation is stated once, next to every other route's, so an
    inconsistency is visible by reading down a column rather than by grepping
    six endpoint modules;
  * `test_every_route_is_declared_in_the_matrix` fails when a route is added
    without a row here. A new endpoint cannot reach production with its access
    rules merely implied.

`ALLOW` rather than an exact status on the permitted side is deliberate. This
module tests the *gate*, not the handler: whether an admin's DELETE of a
nonexistent uuid answers 204 or 404 is the subject of test_documents.py, and
pinning it here would make the matrix churn every time an unrelated response
shape changes. What must never happen is that the request comes back 401 or
403 — that, and only that, is what `ALLOW` asserts.
"""
from __future__ import annotations

from typing import Any, NamedTuple

import pytest

# Sentinel: "this caller gets past the gate". Any status except 401/403 — and
# never a server error, which would mean the gate let the request into a
# handler that could not cope with it.
ALLOW = "ALLOW"

ANONYMOUS = "anonymous"
VIEWER = "viewer"
ADMIN = "admin"
SUPERADMIN = "superadmin"
ROLES = (ANONYMOUS, VIEWER, ADMIN, SUPERADMIN)


class Route(NamedTuple):
    """One row of the matrix: a route and what each of the four roles gets."""

    method: str
    path: str
    anonymous: Any
    viewer: Any
    admin: Any
    superadmin: Any
    # Sent as a JSON body / query string where the route needs one to get far
    # enough to be interesting. Deliberately minimal — a body that fails
    # validation still proves the caller was allowed through, because a 422 is
    # raised by the handler's own signature and never by the security layer.
    body: dict | None = None

    def expected(self, role: str) -> Any:
        return getattr(self, role)


# ═════════════════════════════════════════════════════════════════════════════
# The matrix
# ═════════════════════════════════════════════════════════════════════════════
# Read the four status columns as: anonymous, viewer, admin, superadmin.
#
#   401  the request carried no usable identity
#   403  the identity is real but the role is not enough
#   ALLOW  past the gate
MATRIX: tuple[Route, ...] = (
    # ── Unauthenticated surface ──────────────────────────────────────────────
    # Four routes, and only four, answer a caller with no token. Every one of
    # them is either a liveness probe, the API's own documentation, or the way
    # a caller obtains a token in the first place.
    Route("GET", "/health", ALLOW, ALLOW, ALLOW, ALLOW),
    Route("GET", "/docs", ALLOW, ALLOW, ALLOW, ALLOW),
    Route("GET", "/docs/oauth2-redirect", ALLOW, ALLOW, ALLOW, ALLOW),
    Route("GET", "/redoc", ALLOW, ALLOW, ALLOW, ALLOW),
    Route("GET", "/openapi.json", ALLOW, ALLOW, ALLOW, ALLOW),
    # The v1 alias of the liveness probe. Also unauthenticated — a monitoring
    # agent cannot hold a JWT. Listed explicitly so that "which routes are
    # public" is answerable from this file alone.
    Route("GET", "/api/v1/system/health", ALLOW, ALLOW, ALLOW, ALLOW),

    # ── Authentication ───────────────────────────────────────────────────────
    # Login and refresh are the two ways in, so neither can require a token.
    # An empty body is sent on purpose: the resulting 422 comes from the
    # request model, which is only reached *after* the security layer would
    # have refused the call, and so is proof the route is open. That they
    # refuse bad credentials is test_auth.py's job, not this table's.
    Route("POST", "/api/v1/auth/login", ALLOW, ALLOW, ALLOW, ALLOW, body={}),
    Route("POST", "/api/v1/auth/refresh", ALLOW, ALLOW, ALLOW, ALLOW, body={}),
    Route("POST", "/api/v1/auth/logout", 401, ALLOW, ALLOW, ALLOW),
    Route("POST", "/api/v1/auth/change-password", 401, ALLOW, ALLOW, ALLOW, body={}),

    # ── User management — read is admin, write is superadmin ─────────────────
    # The split is the point, and the two halves have different reasons.
    #
    # WRITING is a security operation, not an archive one: an admin who could
    # mint accounts could mint themselves a superadmin. So the `admin` column
    # on POST/PATCH/DELETE is 403, and that must stay true.
    #
    # READING is not. The panel's rail offers the کاربران entry to
    # admin-or-above, and the list behind it answered 403 — so an admin was
    # shown a page, and then an empty table with no explanation. Who holds an
    # account is ordinary operational knowledge in a panel this size; the
    # inability to change any of it is what makes the role read-only.
    Route("GET", "/api/v1/users/me", 401, ALLOW, ALLOW, ALLOW),
    # Reading the roster is open to every signed-in role — a viewer sees it
    # exactly as a technical expert does, read-only. Creating, editing,
    # resetting a password or deactivating an account stays superadmin only.
    Route("GET", "/api/v1/users", 401, ALLOW, ALLOW, ALLOW),
    Route("POST", "/api/v1/users", 401, 403, 403, ALLOW, body={}),
    Route("GET", "/api/v1/users/999999", 401, ALLOW, ALLOW, ALLOW),
    Route("PATCH", "/api/v1/users/999999", 401, 403, 403, ALLOW, body={}),
    Route("DELETE", "/api/v1/users/999999", 401, 403, 403, ALLOW),
    # A reset hands over a password somebody else chose - the IT expert's job.
    Route("POST", "/api/v1/users/999999/reset-password", 401, 403, 403, ALLOW),
    # Your own name, email, picture and work are your own business.
    Route("PATCH", "/api/v1/users/me", 401, ALLOW, ALLOW, ALLOW, body={}),
    Route("GET", "/api/v1/users/me/activity", 401, ALLOW, ALLOW, ALLOW),
    Route("POST", "/api/v1/users/me/avatar", 401, ALLOW, ALLOW, ALLOW, body={}),
    Route("DELETE", "/api/v1/users/me/avatar", 401, ALLOW, ALLOW, ALLOW),
    # Avatars appear beside names everywhere, so anyone signed in sees them.
    Route("GET", "/api/v1/users/999999/avatar", 401, ALLOW, ALLOW, ALLOW),

    # ── Tree navigation — any authenticated user ─────────────────────────────
    Route("GET", "/api/v1/tree", 401, ALLOW, ALLOW, ALLOW),
    Route("GET", "/api/v1/tree/browse", 401, ALLOW, ALLOW, ALLOW),
    Route("GET", "/api/v1/tree/search?q=501", 401, ALLOW, ALLOW, ALLOW),

    # ── Documents — reading is for everyone, writing is not ──────────────────
    Route("GET", "/api/v1/documents", 401, ALLOW, ALLOW, ALLOW),
    Route("GET", "/api/v1/documents/no-such-uuid", 401, ALLOW, ALLOW, ALLOW),
    Route("GET", "/api/v1/documents/no-such-uuid/revisions/A", 401, ALLOW, ALLOW, ALLOW),
    Route("GET", "/api/v1/documents/revisions/no-such-uuid/image", 401, ALLOW, ALLOW, ALLOW),
    # Correcting extracted output rewrites what the tree, the graph and the
    # vector index all describe. A viewer must not.
    Route("PATCH", "/api/v1/documents/revisions/no-such-uuid", 401, 403, ALLOW, ALLOW, body={}),
    Route("POST", "/api/v1/documents/revisions/no-such-uuid/reset", 401, 403, ALLOW, ALLOW),
    # retry re-queues the GPU pipeline for a sheet — the same unbounded-work
    # concern that made the upload hole matter.
    Route("POST", "/api/v1/documents/revisions/no-such-uuid/retry", 401, 403, ALLOW, ALLOW),
    Route("DELETE", "/api/v1/documents/revisions/no-such-uuid", 401, 403, ALLOW, ALLOW),
    # Reviewing a warning is part of correcting a sheet: whoever may edit it
    # may say the extraction stands. A viewer reads the warnings and the log.
    Route("POST", "/api/v1/documents/revisions/no-such-uuid/warnings/w1/review",
          401, 403, ALLOW, ALLOW, body={"action": "confirmed"}),
    Route("POST", "/api/v1/documents/revisions/no-such-uuid/warnings/w1/reopen",
          401, 403, ALLOW, ALLOW),
    Route("DELETE", "/api/v1/documents/no-such-uuid", 401, 403, ALLOW, ALLOW),

    # ── Ingest ───────────────────────────────────────────────────────────────
    # The row this whole module was written for. See the test below that says
    # so in its own name.
    Route("POST", "/api/v1/ingest/upload", 401, 403, ALLOW, ALLOW, body={}),
    Route("POST", "/api/v1/ingest/folder", 401, 403, ALLOW, ALLOW, body={}),
    Route("GET", "/api/v1/ingest/batches", 401, ALLOW, ALLOW, ALLOW),
    Route("GET", "/api/v1/ingest/batches/no-such-uuid", 401, ALLOW, ALLOW, ALLOW),
    # The newest files and what became of each - read-only, like the archive.
    Route("GET", "/api/v1/ingest/recent", 401, ALLOW, ALLOW, ALLOW),
    # Browsing INGEST_ROOT discloses the layout of the mounted archive volume,
    # which is a filesystem listing and not archive content.
    Route("GET", "/api/v1/ingest/browse", 401, 403, ALLOW, ALLOW),

    # ── System ───────────────────────────────────────────────────────────────
    Route("GET", "/api/v1/system/stats", 401, ALLOW, ALLOW, ALLOW),
    # The rejected worklist names files on disk, but reading it is open to
    # every signed-in role — a viewer sees exactly what a technical expert
    # sees. Retrying or deleting a sheet (documents.py) stays admin or above.
    Route("GET", "/api/v1/system/rejected", 401, ALLOW, ALLOW, ALLOW),
    # Service status: which servers are up. The IT specialist's concern alone.
    Route("GET", "/api/v1/system/services", 401, 403, 403, ALLOW),
    Route("POST", "/api/v1/system/services/check", 401, 403, 403, ALLOW),
    # The workbench is everybody's first page.
    Route("GET", "/api/v1/system/dashboard", 401, ALLOW, ALLOW, ALLOW),

    # ── The archive's filters, and what each sheet's runs cost ───────────────
    Route("GET", "/api/v1/documents/facets", 401, ALLOW, ALLOW, ALLOW),
    Route("GET", "/api/v1/documents/revisions/no-such-uuid/runs", 401, 403, ALLOW, ALLOW),
    # The pipeline's raw trace is for the IT expert filing a bug.
    Route("GET", "/api/v1/documents/revisions/no-such-uuid/trace", 401, 403, 403, ALLOW),

    # ── Choosing what to ingest - writes, like the rest of ingest ────────────
    Route("POST", "/api/v1/ingest/selection", 401, 403, ALLOW, ALLOW, body={}),
    Route("POST", "/api/v1/ingest/excel/inspect", 401, 403, ALLOW, ALLOW, body={}),
    Route("POST", "/api/v1/ingest/excel/preview", 401, 403, ALLOW, ALLOW, body={}),
    Route("POST", "/api/v1/ingest/excel", 401, 403, ALLOW, ALLOW, body={}),

    # ── Problem reports ──────────────────────────────────────────────────────
    # Anyone may report and read their own; the inbox is the technical
    # experts'. Somebody else's report is a 404 to a viewer, not a 403 - see
    # test_reports.py - so the single-report routes are ALLOW here.
    Route("POST", "/api/v1/reports", 401, ALLOW, ALLOW, ALLOW, body={}),
    Route("GET", "/api/v1/reports/mine", 401, ALLOW, ALLOW, ALLOW),
    Route("GET", "/api/v1/reports/targets", 401, ALLOW, ALLOW, ALLOW),
    Route("GET", "/api/v1/reports", 401, 403, ALLOW, ALLOW),
    Route("GET", "/api/v1/reports/summary", 401, 403, ALLOW, ALLOW),
    Route("GET", "/api/v1/reports/export", 401, 403, ALLOW, ALLOW),
    Route("GET", "/api/v1/reports/999999", 401, ALLOW, ALLOW, ALLOW),
    Route("PATCH", "/api/v1/reports/999999", 401, 403, ALLOW, ALLOW, body={}),
    Route("GET", "/api/v1/reports/999999/attachments/1", 401, ALLOW, ALLOW, ALLOW),

    # ── پایش - the IT expert's, like the status page ─────────────────────────
    Route("GET", "/api/v1/runs", 401, 403, 403, ALLOW),
    Route("GET", "/api/v1/runs/summary", 401, 403, 403, ALLOW),
    Route("GET", "/api/v1/runs/export.csv", 401, 403, 403, ALLOW),
    Route("GET", "/api/v1/runs/workers/pipeline", 401, 403, 403, ALLOW),
    Route("GET", "/api/v1/runs/999999", 401, 403, 403, ALLOW),
    Route("GET", "/api/v1/monitoring/overview", 401, 403, 403, ALLOW),
    Route("GET", "/api/v1/monitoring/servers/no-such-server", 401, 403, 403, ALLOW),
    Route("GET", "/api/v1/monitoring/models/no-such-model", 401, 403, 403, ALLOW),
)


@pytest.fixture(autouse=True)
def _no_real_service_checks(monkeypatch):
    """POST /system/services/check would reach every model server."""
    from app.services import health
    monkeypatch.setattr(health, "SERVICES", [])


def _case_id(route: Route, role: str) -> str:
    return f"{role}-{route.method}-{route.path.split('?')[0]}"


CASES = [
    pytest.param(route, role, id=_case_id(route, role))
    for route in MATRIX
    for role in ROLES
]


def _request(clients: dict[str, Any], role: str, route: Route):
    request = getattr(clients[role], route.method.lower())
    if route.body is not None:
        return request(route.path, json=route.body)
    return request(route.path)


@pytest.fixture()
def clients(client, viewer_client, admin_client, superadmin_client) -> dict[str, Any]:
    """The four callers, keyed by the column names in the matrix above."""
    return {
        ANONYMOUS: client,
        VIEWER: viewer_client,
        ADMIN: admin_client,
        SUPERADMIN: superadmin_client,
    }


# ═════════════════════════════════════════════════════════════════════════════
# The tests
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.integration
@pytest.mark.parametrize(("route", "role"), CASES)
def test_route_answers_each_role_exactly_as_declared(route: Route, role: str, clients):
    """Every (route, method, role) lands where the matrix says it lands.

    A regression here is an authorisation change, whether or not whoever made
    it thought of it that way. Either the matrix is wrong and this line must be
    edited on purpose, or the endpoint is wrong and someone just widened the
    archive's write surface by accident.
    """
    expected = route.expected(role)
    response = _request(clients, role, route)

    if expected is ALLOW:
        assert response.status_code not in (401, 403), (
            f"{role} was refused {route.method} {route.path} "
            f"({response.status_code}) but the matrix allows it"
        )
        assert response.status_code < 500, (
            f"{role} got past the gate on {route.method} {route.path} and the "
            f"handler then failed with {response.status_code}"
        )
    else:
        assert response.status_code == expected, (
            f"{role} got {response.status_code} on {route.method} {route.path}, "
            f"matrix says {expected}"
        )


@pytest.mark.integration
def test_a_viewer_cannot_stage_sheets_or_queue_pipeline_work(viewer_client, sheet_bytes,
                                                             celery_tasks, fake_storage):
    """The hole this module exists for, asserted with a real upload.

    `POST /ingest/upload` used to depend on `get_current_user`. A viewer is the
    role the panel labels ناظر and presents as read-only, and one could
    therefore push arbitrary A0 scans into object storage and dispatch an
    unbounded number of multi-minute GPU pipeline tasks. The matrix row above
    covers the status code; this covers the two consequences, because a 403
    that still wrote the object would be worse than no fix at all.
    """
    response = viewer_client.post(
        "/api/v1/ingest/upload",
        files={"files": ("sheet.png", sheet_bytes, "image/png")},
    )

    assert response.status_code == 403
    assert fake_storage.objects == {}, "a refused upload still reached object storage"
    assert celery_tasks.count("pipeline.process_revision") == 0, \
        "a refused upload still queued GPU work"


@pytest.mark.integration
def test_every_route_is_declared_in_the_matrix(app):
    """A new endpoint must state its access rules before it can ship.

    Without this the matrix silently decays: it keeps passing while the API
    grows routes nobody ever wrote a row for, and the file that is supposed to
    be the authorisation contract becomes a historical document.
    """
    declared = {(route.method, route.path.split("?")[0]) for route in MATRIX}

    live = set()
    for route in app.routes:
        methods = getattr(route, "methods", None)
        if not methods:
            continue
        for method in methods:
            if method in ("HEAD", "OPTIONS"):
                continue
            live.add((method, route.path))

    # Path parameters are declared with a concrete value in the matrix
    # ("/api/v1/users/999999"), so compare on the template by re-deriving it
    # from the live route that the concrete path resolves to.
    def matches(live_path: str, declared_path: str) -> bool:
        live_parts, declared_parts = live_path.split("/"), declared_path.split("/")
        if len(live_parts) != len(declared_parts):
            return False
        return all(
            live_part.startswith("{") or live_part == declared_part
            for live_part, declared_part in zip(live_parts, declared_parts)
        )

    undeclared = {
        (method, path) for method, path in live
        if not any(m == method and matches(path, p) for m, p in declared)
    }
    assert undeclared == set(), (
        "these routes have no row in MATRIX — add one stating what each role "
        f"gets: {sorted(undeclared)}"
    )
