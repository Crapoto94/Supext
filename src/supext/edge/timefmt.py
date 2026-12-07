"""Affichage des dates en heure de Paris (la base stocke tout en UTC)."""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

PARIS = ZoneInfo("Europe/Paris")


def to_paris(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(PARIS)


def paris(dt: datetime | str | None, fmt: str = "%d/%m/%Y %H:%M:%S") -> str:
    """Accepte aussi une date ISO 8601 (« 2026-12-07T18:09:46.972Z ») telle que renvoyée par les API."""
    if isinstance(dt, str):
        try:
            dt = datetime.fromisoformat(dt.replace("Z", "+00:00"))
        except ValueError:
            return dt
    return to_paris(dt).strftime(fmt) if dt else ""
