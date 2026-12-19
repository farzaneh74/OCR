from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from jose import JWTError
from sqlalchemy.orm import Session

from app.api.deps import get_current_active_user
from app.core.exceptions import CredentialsError, UnprocessableError
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_refresh_token,
    hash_password,
    password_problems,
    verify_password,
)
from app.core.config import get_settings
from app.db.session import get_db
from app.models.user import User
from app.schemas.auth import (
    ChangePasswordRequest,
    LoginRequest,
    RefreshRequest,
    TokenResponse,
)

router = APIRouter(prefix="/auth", tags=["auth"])
settings = get_settings()


# ─── POST /auth/login ─────────────────────────────────────────────────────────
@router.post("/login", response_model=TokenResponse, summary="Login with username & password")
def login(body: LoginRequest, db: Session = Depends(get_db)) -> TokenResponse:
    user: User | None = (
        db.query(User).filter(User.username == body.username).first()
    )
    if user is None or not verify_password(body.password, user.hashed_password):
        raise CredentialsError("Invalid username or password")
    if not user.is_active:
        raise CredentialsError("Account is disabled")

    # Shown on the users page and the profile. A refresh is not a sign-in.
    user.last_login_at = datetime.now(timezone.utc)
    db.commit()

    access = create_access_token(user.id, user.username)
    refresh = create_refresh_token(user.id)
    return TokenResponse(
        access_token=access,
        refresh_token=refresh,
        expires_in=settings.access_token_expire_minutes * 60,
    )


# ─── POST /auth/refresh ───────────────────────────────────────────────────────
@router.post("/refresh", response_model=TokenResponse, summary="Obtain a new access token")
def refresh_token(body: RefreshRequest, db: Session = Depends(get_db)) -> TokenResponse:
    try:
        payload = decode_refresh_token(body.refresh_token)
        user_id = int(payload["sub"])
    except (JWTError, KeyError, ValueError):
        raise CredentialsError("Invalid or expired refresh token")

    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise CredentialsError("User not found or inactive")

    access = create_access_token(user.id, user.username)
    new_refresh = create_refresh_token(user.id)
    return TokenResponse(
        access_token=access,
        refresh_token=new_refresh,
        expires_in=settings.access_token_expire_minutes * 60,
    )


# ─── POST /auth/logout ────────────────────────────────────────────────────────
@router.post("/logout", summary="Logout (client should discard tokens)")
def logout(_: User = Depends(get_current_active_user)) -> dict:
    # Stateless JWT: actual invalidation would require a token blacklist (Redis).
    # For this project scope we keep it simple — the client discards the tokens.
    return {"detail": "Logged out successfully"}


# ─── POST /auth/change-password ───────────────────────────────────────────────
@router.post("/change-password", summary="Change own password")
def change_password(
    body: ChangePasswordRequest,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
) -> dict:
    if not verify_password(body.current_password, current_user.hashed_password):
        raise CredentialsError("Current password is incorrect")
    if body.current_password == body.new_password:
        raise UnprocessableError("New password must differ from the current one")
    # The policy the panel ticks off as the password is typed. Held here too,
    # so a client that skips the checklist meets the same rules.
    problems = password_problems(body.new_password, current_user.username)
    if problems:
        raise UnprocessableError("The new password needs " + ", ".join(problems))

    current_user.hashed_password = hash_password(body.new_password)
    current_user.password_changed_at = datetime.now(timezone.utc)
    # Chosen by its owner now, so the panel opens up again.
    current_user.must_change_password = False
    db.commit()
    return {"detail": "Password changed successfully"}
