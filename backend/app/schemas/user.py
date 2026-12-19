from datetime import datetime
from typing import Any

from pydantic import BaseModel, EmailStr, Field, field_validator


def _blank_to_none(value: Any) -> Any:
    """Treat an empty string as "not provided" on an optional field.

    An HTML form has no way to express "absent". An untouched optional input
    submits `""`, which is what every form in this panel sends and what any
    other client will send too — and `EmailStr` rejects it, so creating a user
    without an email answered 422 with a validation error naming a field the
    operator had deliberately left blank.

    The alternative was making every caller strip its own empty strings, which
    is the same fix written once per form and forgotten on the next one.
    """
    if isinstance(value, str) and not value.strip():
        return None
    return value


class UserBase(BaseModel):
    username: str = Field(..., min_length=3, max_length=64)
    full_name: str | None = Field(None, max_length=128)
    email: EmailStr | None = None
    role: str = Field("admin", pattern="^(superadmin|admin|viewer)$")
    is_active: bool = True

    _blank_optionals = field_validator("full_name", "email", mode="before")(_blank_to_none)


class UserCreate(UserBase):
    # A temporary password: the IT expert hands it over, and the owner is made
    # to replace it on first sign-in unless this says otherwise.
    password: str = Field(..., min_length=8, max_length=128)
    must_change_password: bool = True


class UserUpdate(BaseModel):
    full_name: str | None = Field(None, max_length=128)
    email: EmailStr | None = None
    role: str | None = Field(None, pattern="^(superadmin|admin|viewer)$")
    is_active: bool | None = None

    # Same reasoning as UserBase: an edit form that clears a field sends "",
    # and that has to mean "no email" rather than "invalid email".
    _blank_optionals = field_validator("full_name", "email", mode="before")(_blank_to_none)


class UserOut(UserBase):
    id: int
    created_at: datetime
    updated_at: datetime
    last_login_at: datetime | None = None
    password_changed_at: datetime | None = None
    must_change_password: bool = False
    # A path the panel fetches with its token, or null for the initial.
    avatar_url: str | None = None

    model_config = {"from_attributes": True}

    @classmethod
    def of(cls, user: Any) -> "UserOut":
        out = cls.model_validate(user)
        if getattr(user, "avatar_key", None):
            # The version in the query string changes with every upload, so a
            # browser that cached the old picture fetches the new one.
            stamp = int(user.updated_at.timestamp()) if user.updated_at else 0
            out.avatar_url = f"/api/v1/users/{user.id}/avatar?v={stamp}"
        return out


class UserMe(UserOut):
    """Returned to the currently-authenticated user — same as UserOut for now."""
    pass


class UserMeUpdate(BaseModel):
    """What anyone may change about their own account. The username and the
    role are the IT expert's to change."""
    full_name: str | None = Field(None, max_length=128)
    email: EmailStr | None = None

    _blank_optionals = field_validator("full_name", "email", mode="before")(_blank_to_none)


class PasswordResetOut(BaseModel):
    """Shown once, to the IT expert who reset it, to hand over."""
    temporary_password: str
