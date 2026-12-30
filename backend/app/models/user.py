from datetime import datetime, timezone

from sqlalchemy import Boolean, Index, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.types import UTCDateTime, utcnow
from app.db.session import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    hashed_password: Mapped[str] = mapped_column(String(256), nullable=False)
    full_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # Unique among the users that have one: see __table_args__.
    email: Mapped[str | None] = mapped_column(String(128), nullable=True)
    role: Mapped[str] = mapped_column(String(32), nullable=False, default="admin")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    # ── Account lifecycle (0010) ─────────────────────────────────────────────
    # When the account last signed in - the users page and the profile show it.
    last_login_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # When the password was last set by its owner. A reset by an IT expert does
    # not count: that password was chosen by somebody else.
    password_changed_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime(), nullable=True)
    # The password was set by somebody else - the account was just created, or
    # an IT expert reset it - so the owner must choose their own before using
    # the panel. `get_current_user` holds every other route closed until then.
    must_change_password: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0")
    # The profile picture, in object storage. Served through the API like scans.
    avatar_key: Mapped[str | None] = mapped_column(String(512), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), server_default=utcnow(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        server_default=utcnow(),
        onupdate=utcnow(),
        nullable=False,
    )

    __table_args__ = (
        # Unique among the users that HAVE an email. PostgreSQL and SQLite let
        # any number of NULLs into a unique index; SQL Server lets in one, so
        # there it is filtered to the non-empty ones - the same rule.
        Index("ix_users_email", "email", unique=True,
              mssql_where=text("email IS NOT NULL")),
    )

    def __repr__(self) -> str:
        return f"<User id={self.id} username={self.username!r} role={self.role!r}>"
