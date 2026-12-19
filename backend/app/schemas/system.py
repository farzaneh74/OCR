"""Service health, as the status page reads it."""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class UptimeBucket(BaseModel):
    start: datetime
    checks: int
    up: int


class ServiceStatus(BaseModel):
    key: str
    label: str
    group: Literal["models", "app", "data"]
    status: Literal["up", "down", "unknown"]
    latency_ms: int | None = None
    last_checked_at: datetime | None = None
    last_error: str | None = None
    detail: str | None = None
    since: datetime | None = None
    uptime_24h: float | None = None
    uptime_30d: float | None = None
    hours: list[UptimeBucket]
    days: list[UptimeBucket]


class ServicesSummary(BaseModel):
    interval_seconds: int
    history_days: int
    checked_at: datetime | None = None
    # Across every service over the history, and the latest check that failed.
    availability: float | None = None
    last_outage_at: datetime | None = None
    services: list[ServiceStatus]

