"""Moteur de règles : décide qui prévenir, par quel canal, et quand escalader.

Cycle de vie d'une alerte (une par couple règle × contrôle) :
  ouverture  -> l'état atteint min_status depuis au moins for_minutes ; un orange (avertissement)
                ou un gris (inconnu) n'est jamais un incident : seul le rouge (critique) alerte
  étapes     -> chaque étape part quand after_minutes est écoulé depuis l'ouverture,
                sauf si le contrôle a été acquitté (l'escalade s'arrête)
  fermeture  -> l'état repasse sous le seuil ; message de rétablissement
                aux destinataires déjà prévenus
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from fnmatch import fnmatchcase

from sqlalchemy import select
from sqlalchemy.orm import Session

from supext.common.models import Status

from .db import Alert, CheckState
from .settings import EdgeSettings, Match, Rule, Step
from .timefmt import paris

STATUS_FR = {"ok": "OK", "warning": "AVERTISSEMENT", "critical": "CRITIQUE", "unknown": "INCONNU"}


@dataclass
class Notification:
    channel: str
    targets: list[str]
    subject: str
    body: str
    severity: str
    alert_id: int | None = None
    extra: dict = field(default_factory=dict)


def matches(m: Match, s: CheckState) -> bool:
    if m.checks is not None and f"{s.source}/{s.key}" not in m.checks:
        return False
    for attr in ("source", "category", "key", "name"):
        pattern = getattr(m, attr)
        if pattern is not None and not fnmatchcase(getattr(s, attr) or "", pattern):
            return False
    return True


# Un orange est un point d'attention, pas un incident : quel que soit le seuil d'une règle,
# seul un contrôle critique ouvre une alerte.
SEUIL_INCIDENT = Status.CRITICAL


def seuil_effectif(min_status: Status) -> int:
    return max(min_status.severity, SEUIL_INCIDENT.severity)


def _is_active(rule: Rule, s: CheckState, now: datetime) -> bool:
    return (Status(s.status).severity >= seuil_effectif(rule.match.min_status)
            and now - s.status_since >= timedelta(minutes=rule.for_minutes))


def evaluate(session: Session, settings: EdgeSettings, now: datetime) -> list[Notification]:
    """Met à jour les alertes en base et renvoie les notifications à envoyer."""
    out: list[Notification] = []
    states = list(session.scalars(select(CheckState)))
    open_alerts = {(a.rule, a.source, a.key): a
                   for a in session.scalars(select(Alert).where(Alert.closed_at.is_(None)))}

    for rule in settings.rules:
        for s in states:
            if not matches(rule.match, s):
                continue
            alert = open_alerts.pop((rule.name, s.source, s.key), None)
            if _is_active(rule, s, now):
                if alert is None:
                    alert = Alert(rule=rule.name, source=s.source, key=s.key, status=s.status, opened_at=now)
                    session.add(alert)
                    session.flush()
                elif Status(s.status).severity > Status(alert.status).severity:
                    alert.status, alert.opened_at, alert.next_step = s.status, now, 0
                else:
                    alert.status = s.status
                if s.ack_at is None:
                    out += _due_steps(settings, rule, alert, s, now)
            elif alert is not None:
                alert.closed_at = now
                if rule.notify_recovery and alert.next_step > 0:
                    out += _notify(settings, rule.steps[: alert.next_step], s, alert, recovery=True)

    # Alertes restantes : leur contrôle a disparu ou la règle a été retirée.
    for alert in open_alerts.values():
        alert.closed_at = now
    return out


def _due_steps(settings: EdgeSettings, rule: Rule, alert: Alert, s: CheckState, now: datetime) -> list[Notification]:
    out: list[Notification] = []
    while alert.next_step < len(rule.steps):
        step = rule.steps[alert.next_step]
        if now - alert.opened_at < timedelta(minutes=step.after_minutes):
            break
        out += _notify(settings, [step], s, alert, recovery=False, escalation=alert.next_step > 0)
        alert.next_step += 1
        alert.last_notified_at = now
    return out


def _notify(settings: EdgeSettings, steps: list[Step], s: CheckState, alert: Alert, *,
            recovery: bool, escalation: bool = False) -> list[Notification]:
    status_fr = STATUS_FR.get(s.status, s.status.upper())
    if recovery:
        prefix = "RÉTABLI" if s.status == Status.OK else f"AMÉLIORATION ({status_fr})"
    else:
        prefix = ("ESCALADE " if escalation else "") + status_fr
    subject = f"[Supext] {prefix} - {s.name}"
    since = paris(s.status_since, "%d/%m/%Y %H:%M")
    body = "\n".join(line for line in [
        f"{s.name} ({s.category})",
        f"État : {status_fr} depuis {since}",
        f"Détail : {s.message}" if s.message else "",
        f"Règle : {alert.rule}",
        f"Tableau de bord : {settings.public_url}",
    ] if line)
    sms = f"Supext {prefix} - {s.name} : {s.message}"[:300]

    out: list[Notification] = []
    for channel in dict.fromkeys(c for st in steps for c in st.channels):
        groups = dict.fromkeys(g for st in steps if channel in st.channels for g in st.groups)
        targets = _targets(settings, channel, list(groups))
        if targets:
            out.append(Notification(channel=channel, targets=targets, subject=subject,
                                    body=sms if channel == "sms" else body,
                                    severity="ok" if recovery else s.status, alert_id=alert.id))
    return out


def _targets(settings: EdgeSettings, channel: str, groups: list[str]) -> list[str]:
    targets: list[str] = []
    for gname in groups:
        group = settings.groups[gname]
        if channel == "teams":
            if group.teams_webhook:
                targets.append(group.teams_webhook)
            continue
        for cid in group.members:
            c = settings.contact(cid)
            value = c.email if channel == "email" else c.phone
            if value:
                targets.append(value)
    return list(dict.fromkeys(targets))
