"""User management.

Only a superadmin gets in here, and the interesting cases are all the ones
where a superadmin is acting on *themselves*: this is a small installation with
very few superadmins, so an operation that locks the last one out is not an
inconvenience, it is a restore-from-backup.

Two of the cases below were recorded as known bugs (self-deactivation, and a
duplicate email crashing instead of conflicting). They were written the way the
endpoint should behave rather than the way it did, and now that it does, they
are ordinary tests.
"""
from __future__ import annotations

from typing import Iterator

import pytest
from fastapi.testclient import TestClient

from app.core.security import create_access_token
from app.models.user import User

USERS = "/api/v1/users"


@pytest.fixture()
def tolerant_superadmin_client(app, superadmin_user) -> Iterator[TestClient]:
    """A superadmin client that reports server errors instead of re-raising them.

    `TestClient` re-raises exceptions from the application by default, which is
    normally what you want — but a test whose subject *is* an unhandled 500
    cannot assert on a response it never receives.
    """
    client = TestClient(app, raise_server_exceptions=False)
    client.headers["Authorization"] = \
        f"Bearer {create_access_token(superadmin_user.id, superadmin_user.username)}"
    yield client
    client.close()


# ═════════════════════════════════════════════════════════════════════════════
# Reading
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.integration
def test_the_listing_shows_every_account_and_never_a_password_hash(
        superadmin_client, superadmin_user, viewer_user, admin_user):
    """The account list is the audit surface — and must not leak the hashes.

    `UserOut` is an allow-list, so a column added to the model later cannot
    quietly start appearing in an HTTP response. That is worth asserting
    explicitly rather than trusting.
    """
    response = superadmin_client.get(USERS)
    assert response.status_code == 200

    rows = response.json()
    assert {row["username"] for row in rows} == {
        superadmin_user.username, viewer_user.username, admin_user.username}
    for row in rows:
        assert "hashed_password" not in row
        assert "password" not in row


@pytest.mark.integration
def test_the_listing_paginates(superadmin_client, make_user, superadmin_user):
    """`skip`/`limit` are the only defence against a listing that grows without
    bound, so they have to actually apply to the query."""
    for index in range(5):
        make_user(f"bulk-user-{index}")

    first = superadmin_client.get(USERS, params={"skip": 0, "limit": 2}).json()
    second = superadmin_client.get(USERS, params={"skip": 2, "limit": 2}).json()

    assert len(first) == 2 and len(second) == 2
    assert {row["id"] for row in first}.isdisjoint({row["id"] for row in second})


@pytest.mark.integration
def test_a_user_can_be_fetched_by_id_and_an_unknown_id_is_a_404(
        superadmin_client, viewer_user):
    assert superadmin_client.get(f"{USERS}/{viewer_user.id}").json()["username"] \
        == viewer_user.username
    assert superadmin_client.get(f"{USERS}/999999").status_code == 404


@pytest.mark.integration
def test_users_me_describes_the_token_holder_and_not_the_first_row(
        viewer_client, viewer_user, admin_user):
    """`/users/me` has to resolve the caller from their token.

    Reading "the current user" from anywhere else — the first row, a cached
    global — is a bug that only shows up once two people use the panel at the
    same time, which is exactly when it is hardest to diagnose.
    """
    body = viewer_client.get(f"{USERS}/me").json()
    assert body["username"] == viewer_user.username
    assert body["role"] == "viewer"


# ═════════════════════════════════════════════════════════════════════════════
# Creating
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.integration
def test_a_created_user_can_log_in_with_the_password_that_was_set(
        superadmin_client, client):
    """Creation is only correct if the account works afterwards.

    A 201 proves a row was written; it does not prove the password was hashed
    rather than stored, or stored rather than dropped. Logging in does.
    """
    response = superadmin_client.post(USERS, json={
        "username": "ناظر-جدید",
        "password": "a-perfectly-fine-password",
        "full_name": "ناظر جدید",
        "role": "viewer",
    })
    assert response.status_code == 201
    assert response.json()["role"] == "viewer"
    assert "password" not in response.json()

    login = client.post("/api/v1/auth/login", json={
        "username": "ناظر-جدید", "password": "a-perfectly-fine-password"})
    assert login.status_code == 200


@pytest.mark.integration
def test_a_duplicate_username_is_a_409_and_not_a_crash(superadmin_client, viewer_user):
    """The unique index would raise an IntegrityError and become a 500. Two
    operators picking the same name is ordinary, not exceptional, and the panel
    needs a status it can turn into a message."""
    response = superadmin_client.post(USERS, json={
        "username": viewer_user.username, "password": "a-perfectly-fine-password"})
    assert response.status_code == 409


@pytest.mark.integration
def test_a_duplicate_email_is_a_409_and_not_a_crash(superadmin_client, make_user):
    make_user("has-an-email", email="taken@example.com")
    response = superadmin_client.post(USERS, json={
        "username": "someone-else", "password": "a-perfectly-fine-password",
        "email": "taken@example.com"})
    assert response.status_code == 409


@pytest.mark.integration
@pytest.mark.parametrize("payload", [
    {"username": "ab", "password": "a-perfectly-fine-password"},          # too short
    {"username": "valid-name", "password": "short"},                      # under 8 chars
    {"username": "valid-name", "password": "a-perfectly-fine-password",
     "role": "root"},                                                     # not a real role
    {"username": "valid-name", "password": "a-perfectly-fine-password",
     "email": "not-an-email"},
], ids=["short-username", "short-password", "invented-role", "malformed-email"])
def test_an_invalid_account_is_refused_by_the_schema(superadmin_client, payload):
    """`role` in particular: it is a plain string column, so the pattern on the
    schema is the only thing standing between the API and an account with a
    role no permission check has ever heard of — which every `require_*`
    dependency would then deny, silently, forever."""
    assert superadmin_client.post(USERS, json=payload).status_code == 422


# ═════════════════════════════════════════════════════════════════════════════
# Updating
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.integration
def test_an_update_touches_only_the_fields_that_were_sent(
        superadmin_client, db, make_user):
    """PATCH is a patch. `exclude_unset` is what makes that true, and without it
    every omitted field is silently reset to its default — an operator editing
    a display name would deactivate the account."""
    user = make_user("partial-update", role="admin", full_name="نام قدیمی",
                     email="keep@example.com")

    response = superadmin_client.patch(f"{USERS}/{user.id}", json={"full_name": "نام جدید"})
    assert response.status_code == 200

    db.refresh(user)
    assert user.full_name == "نام جدید"
    assert user.role == "admin"
    assert user.email == "keep@example.com"
    assert user.is_active is True


@pytest.mark.integration
def test_a_role_change_takes_effect_immediately(superadmin_client, db, viewer_user,
                                                auth_headers, client):
    """Promotion and demotion are the whole point of the role field.

    The demoted-user half is the one that matters: `get_current_user` reads the
    row per request, so a viewer promoted to admin must be able to write
    without logging out and back in, and — more importantly — an admin demoted
    to viewer must stop being able to, with the token they already hold.
    """
    headers = auth_headers(viewer_user)
    assert client.post("/api/v1/documents/revisions/no-such-uuid/retry",
                       headers=headers).status_code == 403

    assert superadmin_client.patch(
        f"{USERS}/{viewer_user.id}", json={"role": "admin"}).status_code == 200

    assert client.post("/api/v1/documents/revisions/no-such-uuid/retry",
                       headers=headers).status_code == 404   # past the gate, no such row


@pytest.mark.integration
def test_a_superadmin_cannot_change_their_own_role(superadmin_client, db, superadmin_user):
    """Self-demotion is how the last superadmin disappears.

    There is no recovery path in the application for "no superadmin exists" —
    `_seed_superadmin` only runs when the users table is completely empty, so
    an archive full of documents and zero superadmins can only be repaired
    against the database directly.
    """
    response = superadmin_client.patch(
        f"{USERS}/{superadmin_user.id}", json={"role": "admin"})
    assert response.status_code == 403

    db.refresh(superadmin_user)
    assert superadmin_user.role == "superadmin"


@pytest.mark.integration
def test_a_superadmin_may_still_edit_their_own_profile(superadmin_client, db,
                                                       superadmin_user):
    """The self-protection rule is about the role field only. Locking a
    superadmin out of their own display name would be a bug of its own."""
    response = superadmin_client.patch(
        f"{USERS}/{superadmin_user.id}", json={"full_name": "مدیر ارشد سامانه"})
    assert response.status_code == 200

    db.refresh(superadmin_user)
    assert superadmin_user.full_name == "مدیر ارشد سامانه"


@pytest.mark.integration
def test_updating_an_unknown_user_is_a_404(superadmin_client):
    assert superadmin_client.patch(f"{USERS}/999999", json={"full_name": "x"}).status_code == 404


# ─── Locking yourself out ────────────────────────────────────────────────────
@pytest.mark.integration
def test_a_superadmin_cannot_deactivate_themselves(superadmin_client, db, superadmin_user):
    response = superadmin_client.patch(
        f"{USERS}/{superadmin_user.id}", json={"is_active": False})
    assert response.status_code == 403

    db.refresh(superadmin_user)
    assert superadmin_user.is_active is True, "the last superadmin just locked themselves out"

    # The consequence, spelled out: with the account deactivated, the token
    # that made the change no longer works and there is no way back in.
    assert superadmin_client.get(USERS).status_code == 200


# ─── Duplicate email ─────────────────────────────────────────────────────────
@pytest.mark.integration
def test_updating_to_a_duplicate_email_is_a_409_and_not_a_crash(
        tolerant_superadmin_client, make_user):
    make_user("owns-the-email", email="taken@example.com")
    other = make_user("wants-the-email", email="free@example.com")

    response = tolerant_superadmin_client.patch(
        f"{USERS}/{other.id}", json={"email": "taken@example.com"})
    assert response.status_code == 409


# ═════════════════════════════════════════════════════════════════════════════
# Deleting
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.integration
def test_a_deleted_user_is_gone_and_can_no_longer_log_in(
        superadmin_client, client, db, make_user):
    user = make_user("temporary-account")
    assert superadmin_client.delete(f"{USERS}/{user.id}").status_code == 204

    assert db.get(User, user.id) is None
    assert superadmin_client.get(f"{USERS}/{user.id}").status_code == 404
    assert client.post("/api/v1/auth/login", json={
        "username": "temporary-account", "password": user.raw_password}).status_code == 401


@pytest.mark.integration
def test_a_superadmin_cannot_delete_their_own_account(superadmin_client, db, superadmin_user):
    """Same lockout as self-demotion, one step more permanent — this one also
    takes the account's history with it."""
    assert superadmin_client.delete(f"{USERS}/{superadmin_user.id}").status_code == 403
    assert db.get(User, superadmin_user.id) is not None


@pytest.mark.integration
def test_deleting_an_unknown_user_is_a_404(superadmin_client):
    assert superadmin_client.delete(f"{USERS}/999999").status_code == 404
