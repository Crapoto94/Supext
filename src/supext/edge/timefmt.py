"""Affichage des dates en heure de Paris (la base stocke tout en UTC)."""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

PARIS = ZoneInfo("Europe/Paris")


def to_paris(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(PARIS)


def paris(dt: datetime | None, fmt: str = "%d/%m/%Y %H:%M:%S") -> str:
    return to_paris(dt).strftime(fmt) if dt else ""
