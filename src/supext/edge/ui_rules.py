"""Règles et personnes gérées dans l'interface (menu Paramètres), fusionnées avec celles du fichier YAML.

Le moteur d'alerte (rules.py) ne connaît qu'un format : chaque règle de l'interface
est traduite en règle « fichier » équivalente, avec un groupe dédié qui contient
ses destinataires. On garde ainsi un seul moteur (escalade, rétablissement, acquittement).
"""

from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from supext.common.models import Status

from .db import AlertContact, AlertRule
from .settings import Contact, EdgeSettings, Group, Match, Rule, Step

# Seuils proposés dans l'interface : « n'est pas vert » = tout sauf OK.
SEUILS = {
    Status.UNKNOWN.value: "N'est pas vert (inconnu, avertissement ou critique)",
    Status.WARNING.value: "Avertissement ou critique",
    Status.CRITICAL.value: "Critique uniquement",
}


def rule_name(r: AlertRule) -> str:
    # L'identifiant garde l'alerte stable même si la règle est renommée.
    return f"[Règle #{r.id}] {r.name}"


def contact_key(c: AlertContact) -> str:
    return f"ui-{c.id}"


def normalize_phone(phone: str) -> str:
    """Garde chiffres et « + » : « 06 12 34 56 78 » -> « 0612345678 »."""
    p = re.sub(r"[^\d+]", "", phone)
    if not re.fullmatch(r"\+?\d{8,15}", p):
        raise ValueError(f"Numéro de téléphone invalide : {phone!r}")
    return p


def to_rule(r: AlertRule) -> Rule:
    return Rule(
        name=rule_name(r),
        match=Match(min_status=Status(r.min_status), checks=None if r.all_checks else list(r.checks or [])),
        for_minutes=r.for_minutes or 0,
        steps=[Step(after_minutes=0, groups=[f"ui-regle-{r.id}"], channels=["sms"])],
        notify_recovery=r.notify_recovery,
    )


def effective_settings(session: Session, base: EdgeSettings) -> EdgeSettings:
    """Configuration du fichier + personnes et règles actives saisies dans l'interface."""
    contacts = {c.id: c for c in session.scalars(select(AlertContact))}
    rules = [r for r in session.scalars(select(AlertRule)) if r.active]
    if not contacts and not rules:
        return base
    ui_contacts = [Contact(id=contact_key(c), name=c.name, phone=c.phone) for c in contacts.values()]
    ui_groups = {f"ui-regle-{r.id}": Group(members=[contact_key(contacts[i]) for i in (r.contact_ids or [])
                                                    if i in contacts])
                 for r in rules}
    return base.model_copy(update={
        "contacts": [*base.contacts, *ui_contacts],
        "groups": {**base.groups, **ui_groups},
        "rules": [*base.rules, *(to_rule(r) for r in rules)],
    })
