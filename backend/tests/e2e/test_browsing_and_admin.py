"""Finding documents, and administering the panel.

The read side matters as much as the write side: an edit that lands in every
store but never shows up in the tree or the search results is, from the
operator's chair, an edit that did not happen.
"""
from __future__ import annotations

import uuid as uuid_mod

import pytest

from tests.e2e.helpers import REVISION, wait_until



# ─── Listing ─────────────────────────────────────────────────────────────────

def test_the_document_list_paginates(api):
    response = api.get("/api/v1/documents", params={"page": 1, "page_size": 5})

    assert response.status_code == 200
    body = response.json()
    assert len(body["items"]) <= 5
    assert body["total"] >= len(body["items"])


def test_an_uploaded_sheet_appears_in_the_list(api, sheet):
    response = api.get("/api/v1/documents",
                       params={"q": sheet["full_number"], "page_size": 50})

    assert response.status_code == 200
    numbers = [item["full_number"] for item in response.json()["items"]]
    assert sheet["full_number"] in numbers


def test_a_corrected_contractor_is_searchable(api, sheet):
    """Search reads the denormalised column, so it only works if the correction
    reached `documents.contractor` and not merely the revision's title block."""
    marker = f"E2E-SEARCH-{uuid_mod.uuid4().hex[:8]}"
    api.patch(REVISION.format(uuid=sheet["revision_uuid"]),
              json={"title_block": {"contractor": marker}})

    def found():
        response = api.get("/api/v1/documents", params={"q": marker, "page_size": 20})
        if response.status_code != 200:
            return None
        return [item["full_number"] for item in response.json()["items"]]

    numbers = wait_until(found, message="the corrected contractor never became searchable")
    assert sheet["full_number"] in numbers


def test_the_detail_view_carries_the_revision_history(api, sheet):
    response = api.get(f"/api/v1/documents/{sheet['document_uuid']}")

    assert response.status_code == 200
    body = response.json()
    assert body["full_number"] == sheet["full_number"]
    assert body["revisions"], "detail view has no revisions"


def test_one_revision_can_be_fetched_by_its_code(api, sheet):
    code = sheet["revision_code"]
    if not code:
        pytest.skip("this sheet has no revision code")

    response = api.get(
        f"/api/v1/documents/{sheet['document_uuid']}/revisions/{code}")

    assert response.status_code == 200
    assert response.json()["revision_code"] == code


def test_an_unknown_document_is_a_clean_404(api):
    response = api.get(f"/api/v1/documents/{uuid_mod.uuid4()}")
    assert response.status_code == 404


# ─── The tree ────────────────────────────────────────────────────────────────

def test_the_tree_renders(api):
    response = api.get("/api/v1/tree")
    assert response.status_code == 200


def test_the_tree_can_be_browsed(api):
    response = api.get("/api/v1/tree/browse")
    assert response.status_code == 200


def test_tree_search_locates_a_sheet_in_the_hierarchy(api, sheet):
    """Tree search answers "where in the tree does this live", not "which
    documents match" — it returns the branch paths that contain hits, so the
    panel can open the tree at the right node.
    """
    def found():
        response = api.get("/api/v1/tree/search", params={"q": sheet["full_number"]})
        if response.status_code != 200:
            return None
        return response.json()["paths"] or None

    result = wait_until(found,
                        message="tree search never located the uploaded sheet")

    # One tree: whatever the number, the path is its own groups.
    assert result[0]["document_count"] >= 1
    assert sheet["full_number"].startswith("-".join(result[0]["path"][:2])), \
        f"path {result[0]['path']} does not match {sheet['full_number']}"


# ─── System ──────────────────────────────────────────────────────────────────

def test_health_reports_the_database(api):
    response = api.get("/api/v1/system/health")
    assert response.status_code == 200


def test_stats_are_served(api):
    response = api.get("/api/v1/system/stats")

    assert response.status_code == 200
    body = response.json()
    assert isinstance(body, dict) and body


def test_the_rejected_queue_is_served(api):
    """The list an operator works through after a bulk import."""
    response = api.get("/api/v1/system/rejected")
    assert response.status_code == 200


# ─── Users ───────────────────────────────────────────────────────────────────

@pytest.fixture()
def throwaway_user(api):
    """A user created for one test and deleted afterwards.

    Never the accounts the suite logs in as: a test that changes a password or
    deactivates an account would otherwise lock the rest of the run out.
    """
    username = f"e2e_tmp_{uuid_mod.uuid4().hex[:8]}"
    response = api.post("/api/v1/users", json={
        "username": username, "password": "Throwaway-Passw0rd!", "role": "viewer"})
    assert response.status_code in (200, 201), response.text[:300]
    user = response.json()
    yield {"id": user["id"], "username": username, "password": "Throwaway-Passw0rd!"}
    api.delete(f"/api/v1/users/{user['id']}")


def test_an_admin_can_create_and_delete_a_user(api):
    username = f"e2e_tmp_{uuid_mod.uuid4().hex[:8]}"

    created = api.post("/api/v1/users", json={
        "username": username, "password": "Throwaway-Passw0rd!", "role": "viewer"})
    assert created.status_code in (200, 201), created.text[:300]
    user_id = created.json()["id"]

    listed = api.get("/api/v1/users")
    assert listed.status_code == 200
    assert any(u["username"] == username for u in listed.json())

    deleted = api.delete(f"/api/v1/users/{user_id}")
    assert deleted.status_code in (200, 204)
    assert api.get(f"/api/v1/users/{user_id}").status_code == 404


def test_a_new_user_can_log_in(anon_api, throwaway_user):
    response = anon_api.post("/api/v1/auth/login", json={
        "username": throwaway_user["username"], "password": throwaway_user["password"]})

    assert response.status_code == 200
    assert response.json()["access_token"]


def test_a_duplicate_username_is_refused(api, throwaway_user):
    response = api.post("/api/v1/users", json={
        "username": throwaway_user["username"],
        "password": "Another-Passw0rd!", "role": "viewer"})

    assert response.status_code in (400, 409, 422), \
        f"a duplicate username was accepted: {response.status_code}"


def test_an_invalid_role_is_refused(api):
    """`user` is not a role this API serializes — only superadmin/admin/viewer.

    Storing one anyway makes `GET /users/me` fail its own response model with a
    500, so the write side has to refuse it.
    """
    response = api.post("/api/v1/users", json={
        "username": f"e2e_bad_{uuid_mod.uuid4().hex[:6]}",
        "password": "Passw0rd!x", "role": "user"})

    assert response.status_code == 422


def test_a_users_role_can_be_changed(api, throwaway_user):
    response = api.patch(f"/api/v1/users/{throwaway_user['id']}",
                         json={"role": "admin"})

    assert response.status_code == 200
    assert response.json()["role"] == "admin"


def test_changing_a_password_invalidates_the_old_one(anon_api, api, throwaway_user):
    login = anon_api.post("/api/v1/auth/login", json={
        "username": throwaway_user["username"], "password": throwaway_user["password"]})
    token = login.json()["access_token"]

    changed = anon_api.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {token}"},
        json={"current_password": throwaway_user["password"],
              "new_password": "Rotated-Passw0rd!"})
    assert changed.status_code in (200, 204), changed.text[:300]

    stale = anon_api.post("/api/v1/auth/login", json={
        "username": throwaway_user["username"], "password": throwaway_user["password"]})
    fresh = anon_api.post("/api/v1/auth/login", json={
        "username": throwaway_user["username"], "password": "Rotated-Passw0rd!"})

    assert stale.status_code == 401, "the old password still works"
    assert fresh.status_code == 200, "the new password does not work"


# ─── One tree ────────────────────────────────────────────────────────────────

def test_a_number_off_the_standard_is_browsable_in_the_one_tree(api, sheet, pg):
    """There is no second branch. A number that does not follow the standard is
    filed in the same tree, grouped by the standard's positions - "ITP77B"
    under IT / P7 / 7B - and a warning on the sheet says so. This walks that path through the real
    API, the only way to know the columns, the queries and the endpoint agree.
    """
    from sqlalchemy import select

    from app.models.document import Document

    from app.pipeline.core import normalize_drawing_number, split_drawing_number

    unparseable = f"ITP-{uuid_mod.uuid4().hex[:4].upper()}-B"
    grouped, _, _ = normalize_drawing_number(unparseable)
    core, _ = split_drawing_number(grouped)
    response = api.patch(REVISION.format(uuid=sheet["revision_uuid"]),
                         json={"title_block": {"drawing_number": unparseable}})
    assert response.status_code == 200, response.text[:300]

    def filed():
        session = pg()
        try:
            # The core: the sheet carries its own sheet number on the end.
            return session.execute(
                select(Document).where(Document.drawing_number_core == core)
            ).scalar_one_or_none()
        finally:
            session.close()

    document = wait_until(filed, message="the sheet was never filed under its new number")
    group, unit = core.split("-")[0], core.split("-")[1]
    assert (document.tree_group, document.tree_unit) == (group, unit)

    root = api.get("/api/v1/tree/browse")
    assert root.status_code == 200
    body = root.json()
    assert body["kind"] == "folders"
    assert body["level"]["label"] == "کد اصلی"
    assert group in [child["code"] for child in body["children"]]

    inner = api.get("/api/v1/tree/browse", params={"path": [group]})
    assert inner.status_code == 200
    assert unit in [child["code"] for child in inner.json()["children"]]

    assert "branches" not in api.get("/api/v1/tree").json()
