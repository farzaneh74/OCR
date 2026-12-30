"""One health check of one service the archive depends on.

Written by the checker in `app/services/health.py` once a minute, per service,
and read back as the status page's current state and uptime history. Rows
older than SERVICE_HISTORY_DAYS are pruned.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.types import UTCDateTime
from app.db.session import Base


class ServiceCheck(Base):
    __tablename__ = "service_checks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    service: Mapped[str] = mapped_column(String(32), nullable=False)
    ok: Mapped[bool] = mapped_column(Boolean, nullable=False)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # What the check saw besides up/down - "16 replicas" for a worker (0009).
    detail: Mapped[str | None] = mapped_column(String(200), nullable=True)
    checked_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)

    __table_args__ = (
        Index("ix_service_checks_service_checked_at", "service", "checked_at"),
        Index("ix_service_checks_checked_at", "checked_at"),
    )

    def __repr__(self) -> str:
        return f"<ServiceCheck {self.service} ok={self.ok} {self.checked_at:%H:%M}>"
