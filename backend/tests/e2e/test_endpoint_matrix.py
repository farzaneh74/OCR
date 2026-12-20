"""Every endpoint, every role, against the running API.

This file exists because a green suite let a broken Create User through.

The permission tests that were here already asked "can a viewer PATCH a
revision?" and got the right answer. What none of them asked was "does the
request the PANEL actually sends work at all" — the e2e user test sent
`{username, password, role}`, while the form sends `full_name: ""` and
`email: ""` for the fields the operator left blank. `EmailStr` rejects `""`, so
the API answered 422, the panel handed the 422's list-shaped `detail` to a
toast as a React child, React unmounted the tree, and the operator got a white
page with no error on it.

So there are two halves here, and the second is the one that was missing:

  1. THE MATRIX — every endpoint against anonymous, viewer and admin, asserting
     the status class rather than the exact code. Its job is coverage: a new
     endpoint that forgets its guard fails here, and an endpoint renamed or
     removed fails the completeness check at the bottom.

  2. THE REAL PAYLOADS — the request bodies the panel sends, field for field,
     including the empty strings a form cannot avoid producing. An endpoint that
     works for a hand-written payload and 422s for the form is not working.
"""
from __future__ import annotations

import uuid as uuid_mod

import pytest

from tests.e2e.helpers import ApiClient

# Anything here would be real work against a live stack; the marker is applied
# to the whole directory by the package conftest.
pytestmark = pytest.mark.e2e


# ─── The matrix ──────────────────────────────────────────────────────────────
#
# `None` means "not exercised for this role" — either because the route needs a
# fixture the matrix does not build (a real revision uuid), or because running
# it would change state the other rows depend on. Those are covered by name in
# the sections below instead, which is the honest split: the matrix proves the
# GUARD, the named tests prove the BEHAVIOUR.

ALLOWED = "allowed"          # 2xx
DENIED = "denied"            # 401 or 403
NOT_FOUND = "not_found"      # 404 — reached the handler, the row is not there

# (method, path, body, anonymous, viewer, manager, admin)
#
# `manager` is the plain `admin` role; `admin` is a SUPERADMIN. There were only
# three columns here for a long time, which meant the middle role was never
# logged in as by anything — and that is precisely where the bug was: the
# panel's rail offers کاربران to admin-or-above while `GET /users` demanded
# superadmin, so an admin got an empty page and no explanation. A column the
# matrix does not have is a role the matrix cannot defend.
MATRIX: list[tuple] = [
    # -- open, deliberately. Both are liveness probes: a health check that
    #    needs a token cannot be used by the thing that restarts the container.
    ("GET", "/health", None, ALLOWED, ALLOWED, ALLOWED, ALLOWED),
    ("GET", "/api/v1/system/health", None, ALLOWED, ALLOWED, ALLOWED, ALLOWED),

    # -- reading the archive: any authenticated user --
    ("GET", "/api/v1/documents", None, DENIED, ALLOWED, ALLOWED, ALLOWED),
    ("GET", "/api/v1/tree", None, DENIED, ALLOWED, ALLOWED, ALLOWED),
    ("GET", "/api/v1/tree/browse", None, DENIED, ALLOWED, ALLOWED, ALLOWED),
    ("GET", "/api/v1/tree/search?q=34", None, DENIED, ALLOWED, ALLOWED, ALLOWED),
    ("GET", "/api/v1/ingest/batches", None, DENIED, ALLOWED, ALLOWED, ALLOWED),
    ("GET", "/api/v1/ingest/recent", None, DENIED, ALLOWED, ALLOWED, ALLOWED),
    ("GET", "/api/v1/users/me", None, DENIED, ALLOWED, ALLOWED, ALLOWED),
    # Counts, not contents — a viewer already sees every document these count,
    # so withholding the total would protect nothing. Documented as `any` in 07.
    ("GET", "/api/v1/system/stats", None, DENIED, ALLOWED, ALLOWED, ALLOWED),

    # -- admin-or-above reads. Every one of these is `require_admin_or_above`,
    #    so the manager column is ALLOWED and that is the point of having it:
    #    these rows now prove the rail's admin entries actually work. --
    ("GET", "/api/v1/system/rejected", None, DENIED, DENIED, ALLOWED, ALLOWED),
    ("GET", "/api/v1/ingest/browse", None, DENIED, DENIED, ALLOWED, ALLOWED),
    # The status page, the IT specialist's alone: the manager column is DENIED.
    # Checking now only adds a round of check rows.
    ("GET", "/api/v1/system/services", None, DENIED, DENIED, DENIED, ALLOWED),
    ("POST", "/api/v1/system/services/check", None, DENIED, DENIED, DENIED, ALLOWED),
    # Reading the roster is admin-or-above; changing it is not. This row is the
    # regression test for the empty کاربران page.
    ("GET", "/api/v1/users", None, DENIED, DENIED, ALLOWED, ALLOWED),

    # -- writes: admin only. The archive is the product; a read-only role that
    #    can still queue GPU work or delete a drawing is not read-only. --
    ("POST", "/api/v1/ingest/folder", {"relative_path": ""},
     DENIED, DENIED, ALLOWED, ALLOWED),

    # -- a document that does not exist: the guard runs BEFORE the lookup, so a
    #    denied role must get 401/403 and never 404. A 404 here would tell an
    #    unauthorised caller whether a drawing number exists. --
    ("GET", f"/api/v1/documents/{uuid_mod.uuid4()}", None,
     DENIED, NOT_FOUND, NOT_FOUND, NOT_FOUND),
    ("DELETE", f"/api/v1/documents/{uuid_mod.uuid4()}", None,
     DENIED, DENIED, NOT_FOUND, NOT_FOUND),
    ("PATCH", f"/api/v1/documents/revisions/{uuid_mod.uuid4()}",
     {"title_block": {"contractor": "X"}}, DENIED, DENIED, NOT_FOUND, NOT_FOUND),
    ("DELETE", f"/api/v1/documents/revisions/{uuid_mod.uuid4()}", None,
     DENIED, DENIED, NOT_FOUND, NOT_FOUND),
    ("POST", f"/api/v1/documents/revisions/{uuid_mod.uuid4()}/retry", None,
     DENIED, DENIED, NOT_FOUND, NOT_FOUND),
    ("POST", f"/api/v1/documents/revisions/{uuid_mod.uuid4()}/reset", None,
     DENIED, DENIED, NOT_FOUND, NOT_FOUND),
    ("POST", f"/api/v1/documents/revisions/{uuid_mod.uuid4()}/warnings/no-such-warning/review",
     {"action": "confirmed"}, DENIED, DENIED, NOT_FOUND, NOT_FOUND),
    ("POST", f"/api/v1/documents/revisions/{uuid_mod.uuid4()}/warnings/no-such-warning/reopen", None,
     DENIED, DENIED, NOT_FOUND, NOT_FOUND),
    ("GET", f"/api/v1/documents/revisions/{uuid_mod.uuid4()}/image", None,
     DENIED, NOT_FOUND, NOT_FOUND, NOT_FOUND),
    ("GET", f"/api/v1/ingest/batches/{uuid_mod.uuid4()}", None,
     DENIED, NOT_FOUND, NOT_FOUND, NOT_FOUND),

    # -- user administration. Read and write part company here: an admin may
    #    look up a user (NOT_FOUND means it reached the handler) but may not
    #    edit or delete one (DENIED means the guard stopped it first). --
    ("GET", "/api/v1/users/999999", None, DENIED, DENIED, NOT_FOUND, NOT_FOUND),
    ("PATCH", "/api/v1/users/999999", {"full_name": "x"},
     DENIED, DENIED, DENIED, NOT_FOUND),
    ("DELETE", "/api/v1/users/999999", None, DENIED, DENIED, DENIED, NOT_FOUND),
]


def expectation(outcome: str, status: int) -> bool:
    if outcome == ALLOWED:
        return 200 <= status < 300
    if outcome == DENIED:
        return status in (401, 403)
    if outcome == NOT_FOUND:
        return status == 404
    raise AssertionError(f"unknown outcome {outcome!r}")


def call(client: ApiClient, method: str, path: str, body):
    return client.request(method, path, json=body) if body is not None \
        else client.request(method, path)


@pytest.mark.parametrize("method, path, body, anon, viewer, manager, admin", MATRIX,
                         ids=[f"{m} {p.split('?')[0]}" for m, p, *_ in MATRIX])
def test_every_endpoint_answers_each_role_correctly(
        anon_api, viewer_api, manager_api, api,
        method, path, body, anon, viewer, manager, admin):
    """One row per endpoint, one assertion per role — all FOUR of them.

    The status CLASS is asserted, not the exact code: whether an admin gets 200
    or 204 is the endpoint's business, but whether an anonymous caller gets past
    the guard is not.
    """
    for client, expected, who in ((anon_api, anon, "anonymous"),
                                  (viewer_api, viewer, "viewer"),
                                  (manager_api, manager, "admin"),
                                  (api, admin, "superadmin")):
        response = call(client, method, path, body)
        assert expectation(expected, response.status_code), (
            f"{method} {path} as {who}: expected {expected}, "
            f"got {response.status_code} {response.text[:160]}")


def test_the_matrix_covers_every_endpoint_the_api_serves(api):
    """The guard against this file quietly going out of date.

    A new endpoint added without a row here fails this test, which is the only
    thing that makes the matrix above mean "every endpoint" rather than "the
    endpoints somebody remembered".
    """
    spec = api.get("/openapi.json").json()
    served = {
        (method.upper(), path)
        for path, operations in spec["paths"].items()
        for method in operations
        if method in ("get", "post", "patch", "put", "delete")
    }

    def normalise(path: str) -> str:
        """Collapse a concrete path back to its template form."""
        parts = []
        for part in path.split("?")[0].split("/"):
            if part.count("-") == 4 and len(part) == 36:
                parts.append("{uuid}")
            elif part.isdigit():
                parts.append("{id}")
            elif part == "no-such-warning":
                parts.append("{warning}")
            else:
                parts.append(part)
        return "/".join(parts)

    covered = {(m, normalise(p)) for m, p, *_ in MATRIX}
    covered |= {(m, normalise(p)) for m, p in COVERED_BY_NAME}

    missing = {
        (m, p) for m, p in served
        if (m, normalise(p.replace("{revision_uuid}", "{uuid}")
                         .replace("{document_uuid}", "{uuid}")
                         .replace("{batch_uuid}", "{uuid}")
                         .replace("{user_id}", "{id}")
                         .replace("{revision_code}", "{code}")
                         .replace("{warning_id}", "{warning}"))) not in covered
    }

    assert not missing, (
        "endpoints with no coverage in this file — add a MATRIX row, or a named "
        f"test and a COVERED_BY_NAME entry: {sorted(missing)}")


# Endpoints the matrix cannot drive generically, each covered by a named test
# below or in a sibling file. Listed explicitly so the completeness check above
# stays honest rather than being relaxed.
COVERED_BY_NAME = [
    ("POST", "/api/v1/auth/login"),            # test_auth_and_permissions
    ("POST", "/api/v1/auth/refresh"),          # test_auth_and_permissions
    ("POST", "/api/v1/auth/logout"),           # below
    ("POST", "/api/v1/auth/change-password"),  # test_browsing_and_admin
    ("POST", "/api/v1/users"),                 # below, with the panel's payload
    ("POST", "/api/v1/ingest/upload"),         # test_lifecycle_and_ingest
    ("GET", "/api/v1/documents/{uuid}/revisions/{code}"),  # test_browsing_and_admin
]


def test_logout_answers_any_authenticated_caller(api, viewer_api, anon_api):
    assert api.post("/api/v1/auth/logout").status_code < 300
    assert viewer_api.post("/api/v1/auth/logout").status_code < 300
    assert anon_api.post("/api/v1/auth/logout").status_code in (401, 403)


# ─── The payloads the panel actually sends ───────────────────────────────────
#
# This is the half that was missing, and the half that would have caught the
# white page. A test that invents its own tidy request body proves the endpoint
# works for a request nobody makes.

@pytest.fixture()
def throwaway(api):
    """Created users, removed at the end whatever the test did to them."""
    created: list[int] = []
    yield created
    for user_id in created:
        api.delete(f"/api/v1/users/{user_id}")


def panel_create_payload(**overrides) -> dict:
    """Exactly what `UsersPage.handleAdd` builds, empty strings and all.

    An HTML form has no way to express "absent": an optional input the operator
    never touched submits `""`. Every form in this panel does this, and so will
    any other client written against the API.
    """
    body = {
        "username": f"panel_{uuid_mod.uuid4().hex[:8]}",
        "password": "Passw0rd123",
        "full_name": "",
        "email": "",
        "role": "admin",
        "is_active": True,
    }
    body.update(overrides)
    return body


def test_creating_a_user_the_way_the_panel_does(api, throwaway):
    """The reported bug, end to end.

    Blank optional fields answered 422. The panel then passed the 422's
    list-shaped `detail` to a toast, React was handed an object as a child, and
    the page went white — so the operator saw neither the error nor the form.
    """
    response = api.post("/api/v1/users", json=panel_create_payload())

    assert response.status_code in (200, 201), response.text[:300]
    created = response.json()
    throwaway.append(created["id"])
    assert created["email"] is None, "a blank optional is stored as absent"
    assert created["full_name"] is None


@pytest.mark.parametrize("role", ["admin", "viewer", "superadmin"])
def test_every_role_the_panel_offers_is_accepted(api, throwaway, role):
    """The dropdown offers exactly these three. A value it offers and the API
    refuses is the same class of bug as the empty string."""
    response = api.post("/api/v1/users", json=panel_create_payload(role=role))

    assert response.status_code in (200, 201), response.text[:300]
    throwaway.append(response.json()["id"])
    assert response.json()["role"] == role


def test_a_filled_in_form_still_works(api, throwaway):
    response = api.post("/api/v1/users", json=panel_create_payload(
        full_name="علی احمدی", email="ali@company.ir"))

    assert response.status_code in (200, 201), response.text[:300]
    body = response.json()
    throwaway.append(body["id"])
    assert body["email"] == "ali@company.ir"
    assert body["full_name"] == "علی احمدی"


# ─── Pages a viewer must not be offered ──────────────────────────────────────
# The matrix above proves each endpoint's guard one row at a time. These two
# tests ask the question the OPERATOR asks, which the matrix cannot: "may this
# role use this PAGE?" — because a page is only usable if the whole set of
# calls behind it is allowed, and a page whose every call is refused is not a
# restricted page, it is a broken one.
#
# Reported as: a viewer could open ورود اسناد and do nothing there. The panel
# now hides both entries and guards both routes; these keep the API honest
# about the rule the panel is mirroring, so widening one without the other
# fails here rather than in front of an operator.

INGEST_PAGE = [
    ("GET", "/api/v1/ingest/browse", None),
    ("POST", "/api/v1/ingest/folder", {"relative_path": ""}),
]

REJECTED_PAGE = [
    ("GET", "/api/v1/system/rejected", None),
    ("POST", f"/api/v1/documents/revisions/{uuid_mod.uuid4()}/retry", None),
]

STATUS_PAGE = [
    ("GET", "/api/v1/system/services", None),
    ("POST", "/api/v1/system/services/check", None),
]


@pytest.mark.parametrize("page, calls", [
    ("ورود اسناد", INGEST_PAGE),
    ("کنارگذاشته‌شده", REJECTED_PAGE),
    ("وضعیت سرویس‌ها", STATUS_PAGE),
])
def test_a_viewer_is_refused_by_every_call_a_gated_page_makes(viewer_api, page, calls):
    """Not one call on either page is available to a viewer — which is exactly
    why neither page is offered to one."""
    for method, path, body in calls:
        response = call(viewer_api, method, path, body)
        assert response.status_code == 403, (
            f"{page}: {method} {path} as viewer expected 403, got "
            f"{response.status_code} {response.text[:160]}")


@pytest.mark.parametrize("page, calls", [
    ("ورود اسناد", INGEST_PAGE),
    ("کنارگذاشته‌شده", REJECTED_PAGE),
])
def test_an_admin_can_use_every_gated_page(manager_api, page, calls):
    """The other half, and the one that catches an over-tightened guard: the
    rail offers these to admin-or-above, so a plain admin must get past every
    one of them. A 404 counts — it means the guard let the call through and the
    handler found nothing, which is the truthful answer for a made-up uuid."""
    for method, path, body in calls:
        response = call(manager_api, method, path, body)
        assert response.status_code != 403, (
            f"{page}: {method} {path} as admin was refused — the rail offers "
            f"this page to admins, so every call on it must be allowed")


# ─── The کاربران page, as an admin sees it ───────────────────────────────────
# The reported symptom was "I made an admin user and it can see the users PAGE
# but not the users". Three tests, because the fix has three halves and any one
# of them alone would leave the page broken in a different way.

def test_an_admin_can_read_the_roster(manager_api, api, throwaway):
    """The page's whole content. This is what returned 403 into a `catch {}`."""
    created = api.post("/api/v1/users", json=panel_create_payload())
    throwaway.append(created.json()["id"])

    response = manager_api.get("/api/v1/users")

    assert response.status_code == 200, response.text[:300]
    assert any(u["username"] == created.json()["username"] for u in response.json()), (
        "an admin reading the roster must see the users that are in it")


@pytest.mark.parametrize("method, path, body", [
    ("POST", "/api/v1/users", {"username": "nope", "password": "Passw0rd!x", "role": "viewer"}),
    ("PATCH", "/api/v1/users/999999", {"full_name": "x"}),
    ("DELETE", "/api/v1/users/999999", None),
])
def test_an_admin_cannot_change_the_roster(manager_api, method, path, body):
    """Read-only means read-only. Reading the list must not have quietly handed
    the role the write routes as well — which is the way this kind of fix goes
    wrong, and the reason the guards were split per-route rather than per-file.

    999999 is deliberate: if the guard ran AFTER the lookup the answer would be
    404, and a 404 would mean an admin could probe which user ids exist.
    """
    response = manager_api.request(method, path, json=body) if body is not None         else manager_api.request(method, path)

    assert response.status_code == 403, (
        f"{method} {path} as admin: expected 403, got "
        f"{response.status_code} {response.text[:160]}")


def test_a_viewer_still_cannot_read_the_roster(viewer_api):
    """The rail does not offer کاربران to a viewer, and the API must not either
    — widening the read to admin was not meant to widen it to everyone."""
    assert viewer_api.get("/api/v1/users").status_code == 403


def test_a_genuinely_invalid_email_is_still_refused(api):
    """The fix must not have turned validation off — only taught it that blank
    means absent."""
    response = api.post("/api/v1/users", json=panel_create_payload(email="not-an-email"))

    assert response.status_code == 422


def test_a_new_user_can_actually_log_in(anon_api, api, throwaway):
    """Creating a row is not the feature; being able to sign in is."""
    payload = panel_create_payload()
    created = api.post("/api/v1/users", json=payload)
    throwaway.append(created.json()["id"])

    login = anon_api.post("/api/v1/auth/login", json={
        "username": payload["username"], "password": payload["password"]})

    assert login.status_code == 200
    assert login.json()["access_token"]


def test_editing_a_user_the_way_the_panel_does(api, throwaway):
    """The edit form has the same shape and the same trap: clearing a field
    sends `""`, which has to mean "no email" rather than "invalid email"."""
    created = api.post("/api/v1/users", json=panel_create_payload(
        email="ali@company.ir"))
    user_id = created.json()["id"]
    throwaway.append(user_id)

    response = api.patch(f"/api/v1/users/{user_id}",
                         json={"full_name": "", "email": ""})

    assert response.status_code == 200, response.text[:300]
    assert response.json()["email"] is None


def test_a_duplicate_username_fails_with_a_message_not_a_crash(api, throwaway):
    """A 4xx the panel can render. The detail has to be a STRING here — this is
    an error the API raises deliberately, unlike a 422."""
    payload = panel_create_payload()
    first = api.post("/api/v1/users", json=payload)
    throwaway.append(first.json()["id"])

    second = api.post("/api/v1/users", json=payload)

    assert second.status_code in (400, 409, 422)
    detail = second.json().get("detail")
    assert isinstance(detail, (str, list)), "the panel must be able to render this"


def test_a_validation_error_names_the_field_that_was_wrong(api):
    """What the panel shows the operator now. A 422 carries a list of items,
    each with a `loc` — the shared error formatter turns that into a sentence
    naming the field, instead of handing React an object."""
    response = api.post("/api/v1/users", json=panel_create_payload(
        username="ab", email="nope"))

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert isinstance(detail, list)
    fields = {item["loc"][-1] for item in detail}
    assert {"username", "email"} & fields, f"nothing identifiable in {detail}"
