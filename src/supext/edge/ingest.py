"""Intégration des instantanés reçus du Core, surveillance du Core et purge."""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from supext.common.models import CheckResult, IngestPayload, Status

from .db import CheckHistory, CheckState, CoreHeartbeat, naive_utc
from . import seuils
from .surcharges import appliquer


def apply_result(session: Session, r: CheckResult, now: datetime, core_id: str | None) -> CheckState:
    # Faux positifs déclarés à la main : appliqués avant tout (feu, règles d'alerte, historique).
    statut, message, details = appliquer(session, r.source, r.key, r.status, r.message, r.details, now)
    # Seuils réglés dans l'administration (ex. % du parc allumé hors horaires).
    statut, message, details = seuils.appliquer(session, r.key, statut, message, details)
    state = session.get(CheckState, (r.source, r.key))
    changed = state is None or state.status != statut.value
    if state is None:
        state = CheckState(source=r.source, key=r.key, status_since=now)
        session.add(state)
    elif changed:
        state.status_since = now
        # Un acquittement vaut pour un incident : il tombe au changement d'état.
        state.ack_by = state.ack_at = state.ack_comment = None

    state.core_id = core_id
    state.name = r.name
    state.category = r.category
    state.status = statut.value
    state.message = message
    state.value = r.value
    state.details = details
    state.measured_at = naive_utc(r.measured_at)
    state.received_at = now

    if changed:
        session.add(CheckHistory(source=r.source, key=r.key, status=statut.value, message=message, at=now))
    return state


def reappliquer(session: Session, source: str, key: str, now: datetime) -> None:
    """Recalcule un contrôle depuis l'état reçu (details["_source"]) après l'ajout ou le retrait d'un faux positif."""
    state = session.get(CheckState, (source, key))
    if state is None:
        return
    d = dict(state.details or {})
    src = d.pop("_source", None) or {"status": state.status, "message": state.message}
    apply_result(session, CheckResult(source=source, key=key, name=state.name, category=state.category,
                                      status=Status(src["status"]), message=src["message"], value=state.value,
                                      details=d, measured_at=state.measured_at), now, state.core_id)


# Indicateurs retirés à la demande de la DSI (« Fraîcheur des sources », 12/12/2026).
RETIRES = {"indicateur:fraicheur"}


def apply_payload(session: Session, payload: IngestPayload, now: datetime | None = None) -> int:
    now = now or naive_utc()
    hb = session.get(CoreHeartbeat, payload.core_id)
    if hb is None:
        hb = CoreHeartbeat(core_id=payload.core_id, last_seen=now)
        session.add(hb)
    hb.last_seen = now
    hb.last_count = len(payload.results)
    for r in payload.results:
        if r.key in RETIRES:
            continue
        apply_result(session, r, now, payload.core_id)
    # Indicateurs retirés du tableau de bord : effacés sans attendre la purge (30 j).
    session.execute(delete(CheckState).where(CheckState.key.in_(RETIRES)))
    return len(payload.results)


def check_heartbeats(session: Session, timeout_s: float, now: datetime) -> None:
    """Crée un contrôle synthétique par Core : critique si le Core se tait.

    Le silence du Core est souvent le premier signe d'un incident grave
    (panne réseau, salle serveur, attaque) : c'est l'Edge, hors SI, qui alerte.
    """
    for hb in session.scalars(select(CoreHeartbeat)):
        silence = (now - hb.last_seen).total_seconds()
        if silence > timeout_s:
            status = Status.CRITICAL
            msg = f"Aucune nouvelle depuis {int(silence // 60)} min : données affichées figées"
        else:
            status, msg = Status.OK, f"Dernier envoi il y a {int(silence)} s ({hb.last_count} contrôles)"
        apply_result(session, CheckResult(source="supext", key=f"core:{hb.core_id}",
                                          name=f"Liaison avec le Core {hb.core_id}",
                                          category="Supervision", status=status, message=msg,
                                          measured_at=now), now, None)


def purge_stale(session: Session, older_than_days: float, now: datetime) -> int:
    """Supprime les contrôles qui ne remontent plus (objet retiré de la source).

    On ne supprime jamais à la réception : un Core qui redémarre envoie
    d'abord un instantané partiel, et on perdrait le dernier état connu.
    """
    limit = now - timedelta(days=older_than_days)
    # Ne purge pas pendant une coupure du Core : c'est justement là qu'on a besoin des données.
    alive = {hb.core_id for hb in session.scalars(select(CoreHeartbeat)) if hb.last_seen > limit}
    res = session.execute(delete(CheckState).where(CheckState.received_at < limit, CheckState.core_id.in_(alive)))
    return res.rowcount or 0
