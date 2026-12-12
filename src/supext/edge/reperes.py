"""Petits feux d'accueil (Robespierre, GIPC, Mairie, LinkT) calculés sur la liste des switchs du réseau.

La liste vient du détail de l'indicateur réseau (details["switchs"], publiée par le backend de santé) :
chaque switch a un nom, un alias éventuel, un feu (vert/orange/rouge) et un état (en_ligne/hors_ligne…).
"""

from __future__ import annotations

from typing import Any

from supext.common.models import Status

from .db import CheckState
from .settings import Repere

FEU_STATUT = {"vert": Status.OK, "orange": Status.WARNING, "jaune": Status.WARNING, "rouge": Status.CRITICAL}


def _switchs(states: list[CheckState]) -> list[dict[str, Any]]:
    for s in states:
        liste = (s.details or {}).get("switchs")
        if isinstance(liste, list) and liste and isinstance(liste[0], dict) and "nom" in liste[0]:
            return [x for x in liste if isinstance(x, dict)]
    return []


def _alias(sw: dict[str, Any]) -> str:
    a = sw.get("alias")
    return " ".join(a.values()) if isinstance(a, dict) else str(a or "")


def _statut(sw: dict[str, Any]) -> Status:
    return FEU_STATUT.get(str(sw.get("feu", "")).lower(), Status.UNKNOWN)


def calcul(reperes: list[Repere], states: list[CheckState]) -> list[dict[str, str]]:
    """Un dictionnaire {nom, status, detail} par repère, dans l'ordre de la configuration,
    puis l'accès Internet (indicateur « internet » du backend de santé) en cinquième feu."""
    out = _calcul_switchs(reperes, states)
    net = next((s for s in states if s.key == "indicateur:internet"), None)
    if net is not None and not any(r.nom.lower().startswith("internet") for r in reperes):
        out.append({"nom": "Internet", "status": net.status, "detail": net.message or "", "categorie": net.category})
    return out


def _calcul_switchs(reperes: list[Repere], states: list[CheckState]) -> list[dict[str, str]]:
    switchs = _switchs(states)
    out: list[dict[str, str]] = []
    for r in reperes:
        if not switchs:
            out.append({"nom": r.nom, "status": Status.UNKNOWN.value, "detail": "Liste des switchs indisponible"})
            continue
        if r.switch:
            sw = next((x for x in switchs if str(x.get("nom", "")).lower() == r.switch.lower()), None)
            if sw is None:
                out.append({"nom": r.nom, "status": Status.UNKNOWN.value, "detail": f"Switch {r.switch} introuvable"})
                continue
            etat = str(sw.get("etat", "")).replace("_", " ")
            out.append({"nom": r.nom, "status": _statut(sw).value, "detail": f"{sw['nom']} : {etat or 'état inconnu'}"})
            continue
        motif = (r.motif or "").lower()
        trouves = [x for x in switchs if motif in f"{x.get('nom', '')} {_alias(x)}".lower()]
        if not trouves:
            out.append({"nom": r.nom, "status": Status.UNKNOWN.value, "detail": f"Aucun switch « {r.motif} » trouvé"})
            continue
        ok = [x for x in trouves if _statut(x) == Status.OK]
        if len(ok) == len(trouves):
            statut = Status.OK
        elif not ok:
            statut = Status.CRITICAL
        else:
            statut = Status.WARNING
        out.append({"nom": r.nom, "status": statut.value,
                    "detail": f"{len(ok)}/{len(trouves)} switchs {r.motif} en ligne"})
    return out
