"""Logging in, and everything that must not count as being logged in.

The archive sits on an internal network and its only door is a JWT. These tests
are about the door: what opens it, what must not, and what a rejection is
allowed to tell the person on the other side.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from app.core.security import (
    TOKEN_TYPE_ACCESS,
    TOKEN_TYPE_REFRESH,
    _create_token,
    create_access_token,
    create_refresh_token,
)

LOGIN = "/api/v1/auth/login"
REFRESH = "/api/v1/auth/refresh"
ME = "/api/v1/users/me"


def _login(client, username: str, password: str):
    return client.post(LOGIN, json={"username": username, "password": password})


# ═════════════════════════════════════════════════════════════════════════════
# Logging in
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.integration
def test_correct_credentials_return_a_usable_access_token(client, admin_user):
    """Login hands back a token that actually opens the API.

    Asserting the response *shape* alone would pass even if the token were
    signed with the wrong key or built with the wrong claims, so the token is
    spent on a real request before this test is willing to call it a success.
    """
    response = _login(client, admin_user.username, admin_user.raw_password)
    assert response.status_code == 200

    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] > 0
    assert body["access_token"] and body["refresh_token"]
    assert body["access_token"] != body["refresh_token"]

    client.headers["Authorization"] = f"Bearer {body['access_token']}"
    me = client.get(ME)
    assert me.status_code == 200
    assert me.json()["username"] == admin_user.username


@pytest.mark.integration
def test_a_wrong_password_and_an_unknown_user_are_indistinguishable(client, admin_user):
    """A failed login must not reveal whether the account exists.

    Different statuses — or, far more commonly, different messages — turn the
    login form into a user-enumeration oracle: an attacker learns which of the
    archive's operator names are real before trying a single password against
    them. The two responses have to be identical, byte for byte.
    """
    wrong_password = _login(client, admin_user.username, "definitely-not-the-password")
    unknown_user = _login(client, "nobody-by-that-name", "definitely-not-the-password")

    assert wrong_password.status_code == unknown_user.status_code == 401
    assert wrong_password.json() == unknown_user.json()


@pytest.mark.integration
def test_a_deactivated_account_cannot_log_in(client, make_user):
    """Deactivating is the only way to revoke access, so it has to work at the door.

    There is no token blacklist in this system — logout is client-side. The
    `is_active` flag is therefore the entire revocation story, both here and on
    every subsequent request (see the next test).
    """
    user = make_user("retired-operator", is_active=False)
    response = _login(client, user.username, user.raw_password)
    assert response.status_code == 401


@pytest.mark.integration
def test_deactivating_a_user_invalidates_the_token_they_already_hold(
        client, db, make_user, auth_headers):
    """Revocation must reach tokens that were minted before it.

    Without this, "deactivate the account" means "deactivate it in an hour",
    because the holder keeps a perfectly valid signed token until it expires.
    `get_current_user` re-reads the row on every request precisely so that it
    does not.
    """
    user = make_user("about-to-be-revoked", role="admin")
    headers = auth_headers(user)
    assert client.get(ME, headers=headers).status_code == 200

    user.is_active = False
    db.commit()

    assert client.get(ME, headers=headers).status_code == 401


@pytest.mark.integration
def test_a_token_for_a_deleted_user_is_refused(client, db, make_user, auth_headers):
    """A signature is not an identity. The row behind it has to still exist."""
    user = make_user("soon-to-be-deleted")
    headers = auth_headers(user)
    db.delete(user)
    db.commit()

    assert client.get(ME, headers=headers).status_code == 401


# ═════════════════════════════════════════════════════════════════════════════
# What must not be accepted as an access token
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.integration
def test_a_refresh_token_is_not_an_access_token(client, admin_user):
    """The two token types are not interchangeable, and the `type` claim is why.

    Refresh tokens live for days and access tokens for minutes. If a refresh
    token were accepted as a bearer credential, that short access lifetime —
    the only thing limiting the damage of a leaked token — would be fiction.
    """
    refresh = create_refresh_token(admin_user.id)
    response = client.get(ME, headers={"Authorization": f"Bearer {refresh}"})
    assert response.status_code == 401


@pytest.mark.integration
def test_an_access_token_is_not_a_refresh_token(client, admin_user):
    """And the same rule in the other direction, so `type` is checked on both sides."""
    access = create_access_token(admin_user.id, admin_user.username)
    response = client.post(REFRESH, json={"refresh_token": access})
    assert response.status_code == 401


@pytest.mark.integration
def test_an_expired_token_is_refused(client, admin_user):
    """Expiry is enforced, not merely recorded in the payload.

    The token is minted five minutes *in the past* rather than by waiting for
    one to age out — a test that sleeps is a test that is slow and, on a loaded
    CI runner, flaky.
    """
    expired = _create_token(
        subject=str(admin_user.id),
        token_type=TOKEN_TYPE_ACCESS,
        expires_delta=timedelta(minutes=-5),
        extra={"username": admin_user.username},
    )
    assert client.get(ME, headers={"Authorization": f"Bearer {expired}"}).status_code == 401


@pytest.mark.integration
def test_a_token_signed_with_another_key_is_refused(client, admin_user):
    """The signature is checked, not just decoded.

    A JWT library used carelessly will happily hand back the claims of an
    unverified token, and an attacker who can write `{"sub": "1"}` then owns
    the archive.
    """
    from jose import jwt
    forged = jwt.encode(
        {"sub": str(admin_user.id), "type": TOKEN_TYPE_ACCESS,
         "username": admin_user.username, "exp": 9999999999},
        "a-different-secret-entirely",
        algorithm="HS256",
    )
    assert client.get(ME, headers={"Authorization": f"Bearer {forged}"}).status_code == 401


@pytest.mark.integration
def test_a_token_without_a_subject_is_refused(client):
    """A validly signed token that names nobody is not an identity."""
    anonymous_token = _create_token(
        subject=None, token_type=TOKEN_TYPE_ACCESS, expires_delta=timedelta(minutes=5))
    assert client.get(ME, headers={"Authorization": f"Bearer {anonymous_token}"}).status_code == 401


@pytest.mark.integration
@pytest.mark.parametrize("header", [
    "",                       # present but empty
    "Bearer",                 # scheme, no token
    "Bearer ",                # scheme, empty token
    "Bearer not-a-jwt",       # not three dot-separated segments
    "Bearer a.b.c",           # right shape, meaningless content
    "Token abcdef",           # wrong scheme
    "bearer",                 # scheme alone, lowercased
    "Basic YWRtaW46YWRtaW4=", # a different auth scheme entirely
], ids=["empty", "scheme-only", "empty-token", "not-a-jwt", "three-segments",
        "wrong-scheme", "lowercase-scheme-only", "basic-auth"])
def test_a_malformed_authorization_header_is_refused_cleanly(client, header):
    """Every shape of broken header is a 401, never a 500.

    A crash here is not just an ugly log line: the unhandled-exception handler
    returns a generic 500, and a scanner that can turn any endpoint into a
    server error has found a denial-of-service lever that needs no credentials
    at all.
    """
    response = client.get(ME, headers={"Authorization": header})
    assert response.status_code == 401


# ═════════════════════════════════════════════════════════════════════════════
# Refresh
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.integration
def test_a_refresh_token_buys_a_new_access_token_without_a_password(client, admin_user):
    """The point of the refresh flow: staying signed in without re-typing anything.

    No Authorization header is sent — the refresh token in the body *is* the
    credential, which is why the route is unauthenticated in the matrix.
    """
    refresh = create_refresh_token(admin_user.id)
    response = client.post(REFRESH, json={"refresh_token": refresh})
    assert response.status_code == 200

    new_access = response.json()["access_token"]
    assert client.get(ME, headers={"Authorization": f"Bearer {new_access}"}).status_code == 200


@pytest.mark.integration
def test_refreshing_as_a_deactivated_user_is_refused(client, db, make_user):
    """Otherwise revocation lasts until the refresh token expires — up to a week."""
    user = make_user("revoked-refresher")
    refresh = create_refresh_token(user.id)
    user.is_active = False
    db.commit()

    assert client.post(REFRESH, json={"refresh_token": refresh}).status_code == 401


@pytest.mark.integration
def test_an_expired_refresh_token_is_refused(client, admin_user):
    expired = _create_token(subject=str(admin_user.id), token_type=TOKEN_TYPE_REFRESH,
                            expires_delta=timedelta(days=-1))
    assert client.post(REFRESH, json={"refresh_token": expired}).status_code == 401


@pytest.mark.integration
def test_a_garbage_refresh_token_is_refused_cleanly(client):
    assert client.post(REFRESH, json={"refresh_token": "not-a-token"}).status_code == 401


# ═════════════════════════════════════════════════════════════════════════════
# Changing your own password
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.integration
def test_changing_a_password_takes_effect_on_the_next_login(client, viewer_client, viewer_user):
    """The old password stops working and the new one starts. Both halves matter —
    a change that only adds a password is not a change."""
    response = viewer_client.post("/api/v1/auth/change-password", json={
        "current_password": viewer_user.raw_password,
        "new_password": "A-brand-new-Passw0rd",
    })
    assert response.status_code == 200

    assert _login(client, viewer_user.username, viewer_user.raw_password).status_code == 401
    assert _login(client, viewer_user.username, "A-brand-new-Passw0rd").status_code == 200


@pytest.mark.integration
def test_changing_a_password_requires_the_current_one(client, viewer_client, viewer_user):
    """Guards the borrowed-laptop case: holding a session is not the same as
    knowing the password, and without this check an unattended browser is a
    permanent account takeover."""
    response = viewer_client.post("/api/v1/auth/change-password", json={
        "current_password": "not-the-current-password",
        "new_password": "A-brand-new-Passw0rd",
    })
    assert response.status_code == 401
    assert _login(client, viewer_user.username, viewer_user.raw_password).status_code == 200


@pytest.mark.integration
def test_a_password_cannot_be_changed_to_itself(viewer_client, viewer_user):
    """A no-op that reports success would let a forced rotation be satisfied by
    re-entering the password everyone already knows."""
    response = viewer_client.post("/api/v1/auth/change-password", json={
        "current_password": viewer_user.raw_password,
        "new_password": viewer_user.raw_password,
    })
    assert response.status_code == 422


@pytest.mark.integration
def test_a_new_password_below_the_minimum_length_is_refused(viewer_client, viewer_user):
    """Five characters is the floor the policy sets; the API must hold it
    rather than leaving it to whichever client happens to be calling."""
    response = viewer_client.post("/api/v1/auth/change-password", json={
        "current_password": viewer_user.raw_password,
        "new_password": "a1",
    })
    assert response.status_code == 422
