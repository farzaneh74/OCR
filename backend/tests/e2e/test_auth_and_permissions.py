"""Who can do what, against the real API.

The panel presents `user` as a read-only role (ناظر). That is a claim about the
server, not about the UI: a role that cannot see the button but can still make
the request is not read-only. Every write here is therefore attempted directly,
with a real viewer token, and expected to be refused by the API itself.
"""
from __future__ import annotations

import httpx
import pytest

from tests.e2e.helpers import API_URL, VIEWER, make_sheet_png


# ─── Logging in ──────────────────────────────────────────────────────────────

def test_valid_credentials_return_a_usable_token(api):
    response = api.get("/api/v1/users/me")
    assert response.status_code == 200
    assert response.json()["username"]


def test_a_wrong_password_is_refused(anon_api):
    response = anon_api.post("/api/v1/auth/login",
                             json={"username": VIEWER[0], "password": "not-the-password"})
    assert response.status_code == 401


def test_an_unknown_user_is_refused(anon_api):
    response = anon_api.post("/api/v1/auth/login",
                             json={"username": "nobody-by-this-name", "password": "x"})
    assert response.status_code == 401


def test_a_refresh_token_buys_a_new_access_token(anon_api):
    login = anon_api.post("/api/v1/auth/login",
                          json={"username": VIEWER[0], "password": VIEWER[1]})
    assert login.status_code == 200
    refresh = login.json()["refresh_token"]

    response = anon_api.post("/api/v1/auth/refresh", json={"refresh_token": refresh})

    assert response.status_code == 200, response.text[:200]
    token = response.json()["access_token"]
    check = httpx.get(f"{API_URL}/api/v1/users/me",
                      headers={"Authorization": f"Bearer {token}"}, timeout=30)
    assert check.status_code == 200


def test_an_access_token_is_not_accepted_as_a_refresh_token(anon_api, admin_token):
    """The two are different token types and the server has to tell them apart."""
    response = anon_api.post("/api/v1/auth/refresh", json={"refresh_token": admin_token})
    assert response.status_code in (401, 422)


def test_a_garbage_token_is_refused(anon_api):
    response = httpx.get(f"{API_URL}/api/v1/users/me",
                         headers={"Authorization": "Bearer not.a.jwt"}, timeout=30)
    assert response.status_code == 401


# ─── Anonymous ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("method, path", [
    ("get", "/api/v1/documents"),
    ("get", "/api/v1/tree"),
    ("get", "/api/v1/users"),
    ("get", "/api/v1/ingest/browse"),
    ("get", "/api/v1/system/stats"),
])
def test_anonymous_requests_are_refused(anon_api, method, path):
    response = getattr(anon_api, method)(path)
    assert response.status_code in (401, 403), \
        f"{path} served an anonymous request with {response.status_code}"


# ─── The viewer role ─────────────────────────────────────────────────────────

def test_a_viewer_can_read_the_archive(viewer_api):
    """Read-only means read, so the read half has to work."""
    assert viewer_api.get("/api/v1/documents").status_code == 200
    assert viewer_api.get("/api/v1/tree").status_code == 200


def test_a_viewer_cannot_correct_a_revision(viewer_api, sheet):
    """The write the panel hides behind a disabled button."""
    response = viewer_api.patch(
        f"/api/v1/documents/revisions/{sheet['revision_uuid']}",
        json={"title_block": {"contractor": "VIEWER SHOULD NOT WRITE"}})

    assert response.status_code == 403, \
        f"a viewer corrected a document; API answered {response.status_code}"


def test_a_viewer_cannot_delete_a_document(viewer_api, sheet):
    response = viewer_api.delete(f"/api/v1/documents/{sheet['document_uuid']}")
    assert response.status_code == 403


def test_a_viewer_cannot_delete_a_revision(viewer_api, sheet):
    response = viewer_api.delete(
        f"/api/v1/documents/revisions/{sheet['revision_uuid']}")
    assert response.status_code == 403


def test_a_viewer_cannot_browse_the_archive_filesystem(viewer_api):
    """Browsing INGEST_ROOT discloses the layout of the mounted archive."""
    assert viewer_api.get("/api/v1/ingest/browse").status_code == 403


def test_a_viewer_cannot_start_a_folder_scan(viewer_api):
    """The expensive one: an unbounded amount of GPU pipeline work."""
    response = viewer_api.post("/api/v1/ingest/folder", json={"relative_path": ""})
    assert response.status_code == 403


def test_a_viewer_cannot_upload_sheets(viewer_api):
    response = viewer_api.post(
        "/api/v1/ingest/upload",
        files={"files": ("viewer.png", make_sheet_png("viewer"), "image/png")})
    assert response.status_code == 403


def test_a_viewer_cannot_retry_or_reset_a_revision(viewer_api, sheet):
    uuid = sheet["revision_uuid"]
    assert viewer_api.post(f"/api/v1/documents/revisions/{uuid}/retry").status_code == 403
    assert viewer_api.post(f"/api/v1/documents/revisions/{uuid}/reset").status_code == 403


def test_a_viewer_cannot_manage_users(viewer_api):
    listed = viewer_api.get("/api/v1/users")
    assert listed.status_code == 403

    created = viewer_api.post("/api/v1/users", json={
        "username": "viewer_should_not_create", "password": "Passw0rd!x", "role": "user"})
    assert created.status_code == 403


def test_a_viewer_can_read_their_own_account(viewer_api):
    response = viewer_api.get("/api/v1/users/me")
    assert response.status_code == 200
    assert response.json()["username"] == VIEWER[0]
