"""Seuils réglables dans l'administration de Supext (Paramètres → Seuils).

Postes allumés hors horaires : le feu suit le pourcentage du parc de postes resté allumé
(details["pct_parc"], publié par le DSIHUB) ; par défaut orange dès 10 %, rouge dès 20 %.
Pendant les heures ouvrées (details["heures_ouvrees"] vrai), l'indicateur reste vert.
Appliqués à la réception (ingest.apply_result), après les faux positifs.
"""

from __future__ import annotations

import copy
from typing import Any

from sqlalchemy.orm import Session

from supext.common.models import Status

from .db import Reglage

CLE_POSTES_NUIT = "indicateur:postes_nuit"
DEFAUTS: dict[str, float] = {"postes_nuit_orange_pct": 10.0, "postes_nuit_rouge_pct": 20.0}


def lire(session: Session) -> dict[str, float]:
    out = dict(DEFAUTS)
    for cle in DEFAUTS:
        r = session.get(Reglage, cle)
        if r is not None:
            try:
                out[cle] = float(r.valeur)
            except (TypeError, ValueError):
                pass
    return out


def ecrire(session: Session, valeurs: dict[str, float]) -> None:
    for cle, v in valeurs.items():
        if cle not in DEFAUTS:
            continue
        r = session.get(Reglage, cle)
        if r is None:
            session.add(Reglage(cle=cle, valeur=str(v)))
        else:
            r.valeur = str(v)


def _fr(v: float) -> str:
    return f"{v:g}".replace(".", ",")


def appliquer(session: Session, key: str, status: Status, message: str,
              details: dict[str, Any] | None) -> tuple[Status, str, dict[str, Any] | None]:
    if key != CLE_POSTES_NUIT or not isinstance(details, dict):
        return status, message, details
    s = lire(session)
    orange, rouge = s["postes_nuit_orange_pct"], s["postes_nuit_rouge_pct"]
    d = copy.deepcopy(details)
    d["seuils_pct"] = {"orange": orange, "rouge": rouge}
    if d.get("heures_ouvrees") is not False:
        return Status.OK, message, d
    try:
        pct = float(d.get("pct_parc"))
    except (TypeError, ValueError):
        return status, message, d
    nouveau = Status.CRITICAL if pct >= rouge else Status.WARNING if pct >= orange else Status.OK
    n = d.get("postes_allumes", "?")
    if nouveau == Status.OK:
        d["_pourquoi"] = []
    else:
        seuil = f"rouge de {_fr(rouge)}" if nouveau == Status.CRITICAL else f"orange de {_fr(orange)}"
        d["_pourquoi"] = [f"{n} postes allumés hors des heures ouvrées, soit {_fr(pct)} % du parc : seuil {seuil} % atteint"]
    return nouveau, message, d
