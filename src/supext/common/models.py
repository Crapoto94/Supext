"""Modèle de données commun échangé entre le Core (interne) et l'Edge (externe)."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class Status(StrEnum):
    OK = "ok"
    WARNING = "warning"
    CRITICAL = "critical"
    UNKNOWN = "unknown"

    @property
    def severity(self) -> int:
        """Ordre de gravité, utilisé pour comparer et agréger les états."""
        return _SEVERITY[self]

    @classmethod
    def worst(cls, statuses: list["Status"]) -> "Status":
        return max(statuses, key=lambda s: s.severity, default=cls.OK)


# UNKNOWN est plus grave que OK mais moins que WARNING : une donnée absente
# doit se voir, sans réveiller l'astreinte la nuit à elle seule.
_SEVERITY = {Status.OK: 0, Status.UNKNOWN: 1, Status.WARNING: 2, Status.CRITICAL: 3}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class CheckResult(BaseModel):
    """Un point de contrôle normalisé, quelle que soit sa source."""

    source: str = Field(description="Identifiant du connecteur (ex. 'veeam')")
    key: str = Field(description="Identifiant unique dans la source (ex. 'job:Backup-AD')")
    name: str = Field(description="Libellé lisible")
    category: str = Field(default="Divers", description="Domaine affiché (Sauvegardes, Réseau...)")
    status: Status
    message: str = ""
    value: float | None = None
    measured_at: datetime = Field(default_factory=utcnow)
    details: dict[str, Any] = Field(default_factory=dict)


class IngestPayload(BaseModel):
    """Instantané complet poussé par le Core vers l'Edge.

    Chaque envoi contient l'état courant de tous les contrôles : un envoi
    perdu n'a donc aucune conséquence, le suivant rattrape. Chaque envoi
    sert aussi de battement de cœur (heartbeat) du Core.
    """

    core_id: str
    sent_at: datetime = Field(default_factory=utcnow)
    results: list[CheckResult] = Field(default_factory=list)
