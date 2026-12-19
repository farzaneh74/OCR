"""The account from the owner's side: signing in, the password they must
choose, their profile and picture - and the IT expert's reset."""
from __future__ import annotations

import pytest

from app.core.security import password_problems, temporary_password
from app.models.document import RevisionEdit, WarningReview

pytestmark = pytest.mark.integration

LOGIN = "/api/v1/auth/login"
CHANGE = "/api/v1/auth/change-password"
GOOD = "Fresh-Passw0rd-2026"


def _login(client, username, password):
    return client.post(LOGIN, json={"username": username, "password": password})


# ─── Policy ──────────────────────────────────────────────────────────────────
# A light policy: at least five characters, mixing letters and digits.
@pytest.mark.parametrize("password, broken", [
    ("ab1", "at least 5 characters"),
    ("12345", "a letter"),
    ("abcdef", "a digit"),
])
def test_each_rule_is_named_when_it_is_broken(password, broken):
    assert broken in password_problems(password, "someone")


def test_a_short_but_mixed_password_is_accepted():
    assert password_problems("abc12") == []


def test_the_temporary_password_meets_the_policy_itself():
    for _ in range(20):
        assert password_problems(temporary_password()) == []


def test_a_change_to_a_weak_password_is_refused_with_the_rules(viewer_client, viewer_user):
    response = viewer_client.post(CHANGE, json={
        "current_password": viewer_user.raw_password, "new_password": "letters-only"})
    assert response.status_code == 422
    assert "digit" in response.json()["detail"]


# ─── Sign-in ─────────────────────────────────────────────────────────────────
def test_signing_in_records_when(client, db, make_user):
    user = make_user("signs_in")
    assert user.last_login_at is None

    assert _login(client, "signs_in", user.raw_password).status_code == 200

    db.refresh(user)
    assert user.last_login_at is not None


# ─── The forced change ───────────────────────────────────────────────────────
def test_an_account_owing_a_change_reaches_only_the_change(client, make_user, auth_headers):
    user = make_user("owes", must_change_password=True)
    headers = auth_headers(user)

    assert client.get("/api/v1/users/me", headers=headers).json()["must_change_password"] is True
    blocked = client.get("/api/v1/documents", headers=headers)
    assert blocked.status_code == 403
    assert blocked.json()["detail"] == "Password change required"


def test_choosing_a_password_opens_the_panel(client, db, make_user, auth_headers):
    user = make_user("owes2", must_change_password=True)
    headers = auth_headers(user)

    response = client.post(CHANGE, headers=headers, json={
        "current_password": user.raw_password, "new_password": GOOD})

    assert response.status_code == 200
    db.refresh(user)
    assert user.must_change_password is False
    assert user.password_changed_at is not None
    assert client.get("/api/v1/documents", headers=headers).status_code == 200


def test_an_account_the_it_expert_creates_starts_owing_a_change(superadmin_client):
    created = superadmin_client.post("/api/v1/users", json={
        "username": "newcomer", "password": "temporary-1", "role": "viewer"}).json()
    assert created["must_change_password"] is True


def test_the_it_expert_may_create_one_that_does_not(superadmin_client):
    created = superadmin_client.post("/api/v1/users", json={
        "username": "service", "password": "temporary-1", "role": "viewer",
        "must_change_password": False}).json()
    assert created["must_change_password"] is False


# ─── Reset ───────────────────────────────────────────────────────────────────
def test_a_reset_hands_over_a_temporary_password_once(client, db, superadmin_client,
                                                      viewer_user):
    response = superadmin_client.post(f"/api/v1/users/{viewer_user.id}/reset-password")

    assert response.status_code == 200
    temporary = response.json()["temporary_password"]
    assert _login(client, viewer_user.username, viewer_user.raw_password).status_code == 401
    assert _login(client, viewer_user.username, temporary).status_code == 200
    db.refresh(viewer_user)
    assert viewer_user.must_change_password is True


def test_only_the_it_expert_resets(admin_client, viewer_user):
    assert admin_client.post(
        f"/api/v1/users/{viewer_user.id}/reset-password").status_code == 403


def test_nobody_resets_their_own(superadmin_client, superadmin_user):
    assert superadmin_client.post(
        f"/api/v1/users/{superadmin_user.id}/reset-password").status_code == 403


# ─── Profile ─────────────────────────────────────────────────────────────────
def test_anyone_changes_their_own_name_and_email(viewer_client):
    response = viewer_client.patch("/api/v1/users/me", json={
        "full_name": "سارا محمدی", "email": "sara@x.ir"})

    assert response.status_code == 200
    assert response.json()["full_name"] == "سارا محمدی"
    assert response.json()["email"] == "sara@x.ir"


def test_but_not_their_role(viewer_client):
    viewer_client.patch("/api/v1/users/me", json={"role": "superadmin"})
    assert viewer_client.get("/api/v1/users/me").json()["role"] == "viewer"


def test_an_email_already_taken_is_a_conflict(viewer_client, make_user):
    make_user("other", email="taken@x.ir")
    assert viewer_client.patch("/api/v1/users/me",
                               json={"email": "taken@x.ir"}).status_code == 409


def test_the_activity_counts_your_own_edits_and_reviews(viewer_client, viewer_user, db):
    db.add(RevisionEdit(action="edit", changes=[{"field": "scale"}], user_id=viewer_user.id,
                        document_number="34-02-11-J-54-207"))
    db.add(WarningReview(warning_id="w", warning_code="c", action="confirmed",
                         user_id=viewer_user.id, document_number="34-01-07-I-BB-511"))
    db.commit()

    body = viewer_client.get("/api/v1/users/me/activity").json()

    assert body["edits"] == 1
    assert body["reviews"] == 1
    assert [e["document_number"] for e in body["recent"]] == [
        "34-01-07-I-BB-511", "34-02-11-J-54-207"] or len(body["recent"]) == 2


# ─── Avatar ──────────────────────────────────────────────────────────────────
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


def test_a_picture_is_stored_and_served_through_the_api(viewer_client, viewer_user,
                                                       fake_storage):
    response = viewer_client.post("/api/v1/users/me/avatar",
                                  files={"file": ("me.png", PNG, "image/png")})

    assert response.status_code == 200
    url = response.json()["avatar_url"]
    assert url.startswith(f"/api/v1/users/{viewer_user.id}/avatar")
    assert viewer_client.get(url).content == PNG


def test_a_picture_that_is_not_an_image_is_refused(viewer_client):
    response = viewer_client.post("/api/v1/users/me/avatar",
                                  files={"file": ("me.pdf", b"%PDF", "application/pdf")})
    assert response.status_code == 422


def test_removing_the_picture_removes_the_object(viewer_client, fake_storage):
    viewer_client.post("/api/v1/users/me/avatar", files={"file": ("me.png", PNG, "image/png")})

    response = viewer_client.delete("/api/v1/users/me/avatar")

    assert response.json()["avatar_url"] is None
    assert any(key.startswith("avatars/") for key in fake_storage.deleted)
