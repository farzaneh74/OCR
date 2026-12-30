from datetime import datetime, timezone

from fastapi import APIRouter, Depends, File, Query, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import (
    get_current_active_user,
    get_current_user,
    get_db,
    require_superadmin,
)
from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError, UnprocessableError
from app.core.security import hash_password, temporary_password
from app.models.document import Document, Revision, RevisionEdit, WarningReview
from app.models.user import User
from app.schemas.user import (
    PasswordResetOut, UserCreate, UserMe, UserMeUpdate, UserOut, UserUpdate,
)
from app.services import storage

router = APIRouter(prefix="/users", tags=["users"])

# A profile picture is a face, not a scan.
AVATAR_MAX_BYTES = 5 * 1024 * 1024
AVATAR_TYPES = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp",
                "image/gif": ".gif"}


# ─── GET /users/me ────────────────────────────────────────────────────────────
@router.get("/me", response_model=UserMe, summary="Get current user profile")
def get_me(current_user: User = Depends(get_current_active_user)) -> UserMe:
    return UserMe.of(current_user)


# ─── PATCH /users/me ──────────────────────────────────────────────────────────
@router.patch("/me", response_model=UserMe, summary="Change your own name and email")
def update_me(
    body: UserMeUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> UserMe:
    data = body.model_dump(exclude_unset=True)
    email = data.get("email")
    if email and db.query(User).filter(User.email == email, User.id != current_user.id).first():
        raise ConflictError(f"Email '{email}' already exists")
    for field, value in data.items():
        setattr(current_user, field, value)
    db.commit()
    db.refresh(current_user)
    return UserMe.of(current_user)


# ─── Avatar ───────────────────────────────────────────────────────────────────
@router.post("/me/avatar", response_model=UserMe, summary="Set your profile picture")
async def set_avatar(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> UserMe:
    content_type = (file.content_type or "").split(";")[0].strip().lower()
    if content_type not in AVATAR_TYPES:
        raise UnprocessableError("The picture must be PNG, JPEG, WEBP or GIF")
    data = await file.read()
    if not data:
        raise UnprocessableError("The picture is empty")
    if len(data) > AVATAR_MAX_BYTES:
        raise UnprocessableError("The picture must be 5 MB or smaller")
    previous = current_user.avatar_key
    key = f"avatars/{current_user.id}-{int(datetime.now(timezone.utc).timestamp())}" \
          f"{AVATAR_TYPES[content_type]}"
    storage.put_bytes(data, key, content_type=content_type)
    current_user.avatar_key = key
    # Bumped by hand: the avatar URL carries it, so the new picture is fetched.
    current_user.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(current_user)
    if previous and previous != key:
        storage.delete_object(previous)
    return UserMe.of(current_user)


@router.delete("/me/avatar", response_model=UserMe, summary="Remove your profile picture")
def delete_avatar(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> UserMe:
    previous = current_user.avatar_key
    if previous:
        current_user.avatar_key = None
        db.commit()
        db.refresh(current_user)
        storage.delete_object(previous)
    return UserMe.of(current_user)


@router.get("/{user_id}/avatar", summary="A user's profile picture")
def get_avatar(
    user_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    user = db.get(User, user_id)
    if user is None or not user.avatar_key:
        raise NotFoundError("Avatar")
    try:
        stream, content_type, length = storage.open_stream(user.avatar_key)
    except FileNotFoundError:
        raise NotFoundError("Avatar")
    headers = {"Cache-Control": "private, max-age=86400"}
    if length:
        headers["Content-Length"] = str(length)
    return StreamingResponse(stream, media_type=content_type, headers=headers)


# ─── GET /users/me/activity ───────────────────────────────────────────────────
@router.get("/me/activity", summary="Your own recent work, for the profile page")
def my_activity(
    limit: int = Query(10, ge=1, le=50),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> dict:
    edits = db.execute(
        select(func.count(RevisionEdit.id))
        .where(RevisionEdit.user_id == current_user.id, RevisionEdit.action == "edit")
    ).scalar_one()
    reviews = db.execute(
        select(func.count(WarningReview.id))
        .where(WarningReview.user_id == current_user.id,
               WarningReview.action.in_(("confirmed", "rejected")))
    ).scalar_one()
    return {
        "edits": edits,
        "reviews": reviews,
        "last_login_at": current_user.last_login_at,
        "password_changed_at": current_user.password_changed_at,
        "created_at": current_user.created_at,
        "recent": recent_activity(db, limit, user_id=current_user.id),
    }


def recent_activity(db: Session, limit: int, user_id: int | None = None) -> list[dict]:
    """Edits and warning reviews, newest first, each with the sheet it was
    about and a link to it while it still exists. Shared with the dashboard's
    feed, which shows everybody's."""
    edit_q = (select(RevisionEdit, Document.uuid)
              .outerjoin(Revision, Revision.id == RevisionEdit.revision_id)
              .outerjoin(Document, Document.id == Revision.document_id)
              .order_by(RevisionEdit.created_at.desc()).limit(limit))
    review_q = (select(WarningReview, Document.uuid)
                .outerjoin(Revision, Revision.id == WarningReview.revision_id)
                .outerjoin(Document, Document.id == Revision.document_id)
                .order_by(WarningReview.created_at.desc()).limit(limit))
    if user_id is not None:
        edit_q = edit_q.where(RevisionEdit.user_id == user_id)
        review_q = review_q.where(WarningReview.user_id == user_id)

    entries: list[dict] = []
    for edit, doc_uuid in db.execute(edit_q).all():
        entries.append({
            "kind": "edit", "action": edit.action,
            "fields": [c.get("field") for c in (edit.changes or []) if isinstance(c, dict)],
            "warning_code": edit.warning_code,
            "document_number": edit.document_number, "document_uuid": doc_uuid,
            "user_id": edit.user_id, "username": edit.username,
            "user_full_name": edit.user_full_name, "created_at": edit.created_at,
        })
    for review, doc_uuid in db.execute(review_q).all():
        entries.append({
            "kind": "review", "action": review.action, "fields": [],
            "warning_code": review.warning_code,
            "document_number": review.document_number, "document_uuid": doc_uuid,
            "user_id": review.user_id, "username": review.username,
            "user_full_name": review.user_full_name, "created_at": review.created_at,
        })
    entries.sort(key=lambda e: e["created_at"], reverse=True)
    return entries[:limit]


# ─── GET /users ───────────────────────────────────────────────────────────────
# Reading the roster is admin-or-above; changing it is superadmin. They used to
# be the same gate, and the panel's rail does not agree with it: the کاربران
# entry is shown to `adminOnly`, which means admin OR superadmin. So an admin
# saw the entry, opened the page, and the list 403'd — into a `catch {}` that
# said nothing. An empty table with an Add button they also cannot use.
#
# Splitting read from write is the honest version of what the rail already
# promises. An admin can see who has an account and what role they hold, which
# is ordinary operational knowledge in a panel this size; nothing about the
# roster is a secret from the people administering the archive. What they
# cannot do is create, edit or delete anyone — that stays with superadmin, and
# every mutating route below is unchanged.
@router.get(
    "",
    response_model=list[UserOut],
    summary="List all users [any signed-in user — read-only]",
)
def list_users(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    # A viewer sees the roster exactly as a technical expert does, read-only;
    # creating, editing, resetting a password or deactivating stays
    # `require_superadmin` below.
    _: User = Depends(get_current_user),
) -> list[UserOut]:
    return [UserOut.of(u) for u in db.query(User).order_by(User.id).offset(skip).limit(limit).all()]


# ─── POST /users ──────────────────────────────────────────────────────────────
@router.post(
    "",
    response_model=UserOut,
    status_code=201,
    summary="Create a new user [superadmin only]",
)
def create_user(
    body: UserCreate,
    db: Session = Depends(get_db),
    _: User = Depends(require_superadmin),
) -> UserOut:
    if db.query(User).filter(User.username == body.username).first():
        raise ConflictError(f"Username '{body.username}' already exists")
    if body.email and db.query(User).filter(User.email == body.email).first():
        raise ConflictError(f"Email '{body.email}' already exists")

    user = User(
        username=body.username,
        hashed_password=hash_password(body.password),
        full_name=body.full_name,
        email=body.email,
        role=body.role,
        is_active=body.is_active,
        must_change_password=body.must_change_password,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return UserOut.of(user)


# ─── GET /users/{user_id} ─────────────────────────────────────────────────────
@router.get(
    "/{user_id}",
    response_model=UserOut,
    summary="Get a user by ID [any signed-in user — read-only]",
)
def get_user(
    user_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> UserOut:
    user = db.get(User, user_id)
    if user is None:
        raise NotFoundError("User")
    return UserOut.of(user)


# ─── PATCH /users/{user_id} ───────────────────────────────────────────────────
@router.patch(
    "/{user_id}",
    response_model=UserOut,
    summary="Update a user [superadmin only]",
)
def update_user(
    user_id: int,
    body: UserUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_superadmin),
) -> UserOut:
    user = db.get(User, user_id)
    if user is None:
        raise NotFoundError("User")

    update_data = body.model_dump(exclude_unset=True)

    # ── self-modification ────────────────────────────────────────────────────
    # Superadmin cannot demote themselves.
    if user.id == current_user.id and body.role and body.role != "superadmin":
        raise ForbiddenError("Cannot change your own role")

    # ...nor deactivate themselves. `get_current_user` refuses inactive
    # accounts, so PATCH {"is_active": false} on your own id locked the caller
    # out with the very request that made the change — and with one superadmin
    # that is everyone, since nobody is left who can turn it back on and
    # `_seed_superadmin` only fires on a completely empty users table. Recovery
    # was a manual UPDATE against production.
    if user.id == current_user.id and update_data.get("is_active") is False:
        raise ForbiddenError("Cannot deactivate your own account")

    # The same lockout arrives by the long way round: deactivating or demoting
    # the *other* superadmin while you are, say, mid-handover. Nothing may take
    # the installation to zero active superadmins.
    leaves_no_superadmin = (
        (update_data.get("is_active") is False and user.is_active)
        or ("role" in update_data and update_data["role"] != "superadmin")
    )
    if user.role == "superadmin" and user.is_active and leaves_no_superadmin:
        remaining = (
            db.query(User)
            .filter(User.role == "superadmin", User.is_active == True, User.id != user.id)  # noqa: E712
            .count()
        )
        if remaining == 0:
            raise ForbiddenError("Cannot remove the last active superadmin")

    # ── uniqueness ───────────────────────────────────────────────────────────
    # `users.email` is unique, and this endpoint used to setattr and commit
    # straight into that index: the IntegrityError escaped db.commit() as an
    # unhandled 500, so the panel could not tell the operator they had simply
    # typed a colleague's address. `create_user` has always answered 409 for
    # the identical mistake; the only difference here is excluding the row
    # being updated, so re-sending someone their own address is a no-op rather
    # than a conflict.
    email = update_data.get("email")
    if email and db.query(User).filter(User.email == email, User.id != user.id).first():
        raise ConflictError(f"Email '{email}' already exists")

    for field, value in update_data.items():
        setattr(user, field, value)

    db.commit()
    db.refresh(user)
    return UserOut.of(user)


# ─── POST /users/{user_id}/reset-password ─────────────────────────────────────
@router.post(
    "/{user_id}/reset-password",
    response_model=PasswordResetOut,
    summary="Give a user a temporary password [superadmin only]",
)
def reset_password(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_superadmin),
) -> PasswordResetOut:
    """For the user who forgot theirs. The temporary password is answered once,
    for the IT expert to hand over, and its owner must replace it on their next
    sign-in. Your own password is changed on the profile, knowing the current
    one - not reset here."""
    if user_id == current_user.id:
        raise ForbiddenError("Change your own password from your profile")
    user = db.get(User, user_id)
    if user is None:
        raise NotFoundError("User")
    password = temporary_password()
    user.hashed_password = hash_password(password)
    user.must_change_password = True
    db.commit()
    return PasswordResetOut(temporary_password=password)


# ─── DELETE /users/{user_id} ──────────────────────────────────────────────────
@router.delete(
    "/{user_id}",
    status_code=204,
    summary="Delete a user [superadmin only]",
)
def delete_user(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_superadmin),
) -> None:
    if user_id == current_user.id:
        raise ForbiddenError("Cannot delete your own account")
    user = db.get(User, user_id)
    if user is None:
        raise NotFoundError("User")
    avatar = user.avatar_key
    db.delete(user)
    db.commit()
    if avatar:
        storage.delete_object(avatar)
