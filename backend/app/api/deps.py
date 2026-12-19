from fastapi import Depends, Request
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError
from sqlalchemy.orm import Session

from app.core.exceptions import CredentialsError, ForbiddenError
from app.core.security import decode_access_token
from app.db.session import get_db
from app.models.user import User

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login")

# What an account that still owes a password change may reach: who it is, the
# change itself, and signing out. Everything else answers 403 with
# PASSWORD_CHANGE_REQUIRED until the owner has chosen their own password - the
# panel's forced-change screen is the tidy half of this, and a token used from
# anywhere else meets the same wall.
PASSWORD_CHANGE_REQUIRED = "Password change required"
_ALLOWED_BEFORE_PASSWORD_CHANGE = (
    "/api/v1/users/me",
    "/api/v1/auth/change-password",
    "/api/v1/auth/logout",
)


def get_current_user(
    request: Request,
    token: str = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
) -> User:
    try:
        payload = decode_access_token(token)
        user_id: str = payload.get("sub")
        if user_id is None:
            raise CredentialsError()
    except JWTError:
        raise CredentialsError("Token invalid or expired")

    user = db.get(User, int(user_id))
    if user is None:
        raise CredentialsError("User not found")
    if not user.is_active:
        raise CredentialsError("User is inactive")
    if user.must_change_password and request.url.path.rstrip("/") \
            not in _ALLOWED_BEFORE_PASSWORD_CHANGE:
        raise ForbiddenError(PASSWORD_CHANGE_REQUIRED)
    return user


def get_current_active_user(current_user: User = Depends(get_current_user)) -> User:
    """Alias — ensures user is active (already checked above)."""
    return current_user


def require_superadmin(current_user: User = Depends(get_current_user)) -> User:
    if current_user.role != "superadmin":
        raise ForbiddenError("Superadmin role required")
    return current_user


def require_admin_or_above(current_user: User = Depends(get_current_user)) -> User:
    if current_user.role not in ("superadmin", "admin"):
        raise ForbiddenError("Admin role required")
    return current_user
