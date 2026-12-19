from collections.abc import Generator

from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    pass


# ── Engine and session factory ────────────────────────────────────────────────
# Built lazily on first call so tests can substitute a SQLite engine before
# the real PostgreSQL URL is needed.
_engine = None
_SessionLocal = None


def _ensure_engine():
    global _engine
    if _engine is None:
        from app.core.config import get_settings
        s = get_settings()
        _engine = create_engine(
            s.database_url,
            pool_pre_ping=True,
            pool_size=s.pg_pool_size,
            max_overflow=s.pg_max_overflow,
            echo=False,
        )
    return _engine


def _ensure_session_factory():
    global _SessionLocal
    if _SessionLocal is None:
        _SessionLocal = sessionmaker(
            autocommit=False,
            autoflush=False,
            bind=_ensure_engine(),
        )
    return _SessionLocal


# Convenient aliases — tests override these directly before importing app code
engine = None          # set to real engine by _ensure_engine()
SessionLocal = None    # set to real factory by _ensure_session_factory()


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency — yields a DB session and always closes it."""
    factory = _ensure_session_factory()
    db = factory()
    try:
        yield db
    finally:
        db.close()


def check_db_connection() -> bool:
    try:
        with _ensure_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False