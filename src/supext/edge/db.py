"""Base locale de l'Edge : dernier état connu, historique, alertes, journal d'envoi.

SQLite par défaut (un fichier, rien à administrer) ; PostgreSQL possible en
changeant l'URL `database`. Toutes les dates sont stockées en UTC naïf.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker


def naive_utc(dt: datetime | None = None) -> datetime:
    dt = dt or datetime.now(timezone.utc)
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


class Base(DeclarativeBase):
    pass


class CheckState(Base):
    """Dernier état connu de chaque contrôle : c'est lui qui reste consultable quand tout est coupé."""

    __tablename__ = "check_state"

    source: Mapped[str] = mapped_column(String(100), primary_key=True)
    key: Mapped[str] = mapped_column(String(300), primary_key=True)
    core_id: Mapped[str | None] = mapped_column(String(100))
    name: Mapped[str] = mapped_column(String(300))
    category: Mapped[str] = mapped_column(String(100), index=True)
    status: Mapped[str] = mapped_column(String(20), index=True)
    message: Mapped[str] = mapped_column(Text, default="")
    value: Mapped[float | None] = mapped_column(Float)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    measured_at: Mapped[datetime] = mapped_column(DateTime)
    received_at: Mapped[datetime] = mapped_column(DateTime)
    status_since: Mapped[datetime] = mapped_column(DateTime)
    ack_by: Mapped[str | None] = mapped_column(String(100))
    ack_at: Mapped[datetime | None] = mapped_column(DateTime)
    ack_comment: Mapped[str | None] = mapped_column(Text)


class Surcharge(Base):
    """Faux positif déclaré à la main dans Supext, sur un élément d'une liste d'un indicateur.

    Ne modifie jamais la source (Studio IRS…) : l'élément reste remonté, Supext l'écarte du feu.
    vu_le : dernière fois que l'élément a été retrouvé dans un relevé (sinon, surcharge à retirer).
    """

    __tablename__ = "surcharge"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(100), index=True)
    key: Mapped[str] = mapped_column(String(300), index=True)
    liste: Mapped[str] = mapped_column(String(100))
    ref: Mapped[str] = mapped_column(String(500))
    nom: Mapped[str] = mapped_column(String(500))
    motif: Mapped[str] = mapped_column(Text, default="")
    auteur: Mapped[str] = mapped_column(String(100))
    cree_le: Mapped[datetime] = mapped_column(DateTime)
    vu_le: Mapped[datetime | None] = mapped_column(DateTime)


class Reglage(Base):
    """Réglage modifiable dans l'administration (ex. seuils en % des postes allumés hors horaires)."""

    __tablename__ = "reglage"

    cle: Mapped[str] = mapped_column(String(100), primary_key=True)
    valeur: Mapped[str] = mapped_column(Text, default="")


class CheckHistory(Base):
    """Un enregistrement par changement d'état (pas par mesure)."""

    __tablename__ = "check_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(100), index=True)
    key: Mapped[str] = mapped_column(String(300), index=True)
    status: Mapped[str] = mapped_column(String(20))
    message: Mapped[str] = mapped_column(Text, default="")
    at: Mapped[datetime] = mapped_column(DateTime, index=True)


class CoreHeartbeat(Base):
    __tablename__ = "core_heartbeat"

    core_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    last_seen: Mapped[datetime] = mapped_column(DateTime)
    last_count: Mapped[int] = mapped_column(Integer, default=0)


class Alert(Base):
    __tablename__ = "alert"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    rule: Mapped[str] = mapped_column(String(200), index=True)
    source: Mapped[str] = mapped_column(String(100))
    key: Mapped[str] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(20))
    opened_at: Mapped[datetime] = mapped_column(DateTime)
    next_step: Mapped[int] = mapped_column(Integer, default=0)
    last_notified_at: Mapped[datetime | None] = mapped_column(DateTime)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)


class NotificationLog(Base):
    __tablename__ = "notification_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    alert_id: Mapped[int | None] = mapped_column(ForeignKey("alert.id"))
    at: Mapped[datetime] = mapped_column(DateTime, index=True)
    channel: Mapped[str] = mapped_column(String(20))
    target: Mapped[str] = mapped_column(String(500))
    subject: Mapped[str] = mapped_column(String(500))
    ok: Mapped[bool] = mapped_column(Boolean)
    error: Mapped[str | None] = mapped_column(Text)


class AlertContact(Base):
    """Personne à prévenir, gérée depuis le menu Paramètres."""

    __tablename__ = "alert_contact"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    phone: Mapped[str] = mapped_column(String(40))


class AlertRule(Base):
    """Règle d'envoi SMS gérée depuis le menu Paramètres.

    checks : liste de « source/clé » surveillés (ignorée si all_checks) ;
    contact_ids : liste d'identifiants AlertContact.
    """

    __tablename__ = "alert_rule"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    all_checks: Mapped[bool] = mapped_column(Boolean, default=False)
    checks: Mapped[list[str]] = mapped_column(JSON, default=list)
    contact_ids: Mapped[list[int]] = mapped_column(JSON, default=list)
    min_status: Mapped[str] = mapped_column(String(20), default="unknown")
    for_minutes: Mapped[float] = mapped_column(Float, default=0)
    notify_recovery: Mapped[bool] = mapped_column(Boolean, default=True)


def make_engine(url: str) -> Engine:
    if url.startswith("sqlite:///") and not url.startswith("sqlite:///:memory:"):
        Path(url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    kwargs: dict[str, Any] = {}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
        if ":memory:" in url:
            from sqlalchemy.pool import StaticPool
            kwargs["poolclass"] = StaticPool
    engine = create_engine(url, **kwargs)
    if url.startswith("sqlite"):
        @event.listens_for(engine, "connect")
        def _pragmas(dbapi_conn, _):  # type: ignore[no-untyped-def]
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()
    Base.metadata.create_all(engine)
    return engine


def make_sessionmaker(engine: Engine) -> sessionmaker:
    return sessionmaker(engine, expire_on_commit=False)
