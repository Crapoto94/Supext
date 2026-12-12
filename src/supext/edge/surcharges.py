"""Faux positifs déclarés à la main : écartent un élément d'une liste du calcul du feu.

La source n'est jamais modifiée. L'indicateur publie dans details["_surcharge"] :
  feu_base : le feu qu'il aurait sans aucun élément de liste ;
  listes   : les listes dont les éléments pilotent le feu.
Supext recalcule alors le feu sur les éléments restants, sans jamais l'aggraver.
L'état reçu est conservé dans details["_source"] pour réappliquer à chaque changement.
"""

from __future__ import annotations

import copy
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from supext.common.models import Status

from .db import Surcharge

FEU_STATUT = {"vert": Status.OK, "orange": Status.WARNING, "jaune": Status.WARNING,
              "rouge": Status.CRITICAL, "gris": Status.UNKNOWN}


def ref_element(it: dict[str, Any]) -> str:
    return str(it.get("ref") or it.get("nom") or it.get("titre") or "")


def est_surcharge(details: dict[str, Any] | None) -> bool:
    """Vrai si un faux positif déclaré à la main couvre un élément que la source signale toujours."""
    return any(isinstance(it, dict) and it.get("faux_positif")
               for k in listes_surchargeables(details) for it in (details or {}).get(k) or [])


def listes_surchargeables(details: dict[str, Any] | None) -> list[str]:
    cfg = (details or {}).get("_surcharge")
    return list(cfg.get("listes") or []) if isinstance(cfg, dict) else []


def appliquer(session: Session, source: str, key: str, status: Status, message: str,
              details: dict[str, Any] | None, now: datetime) -> tuple[Status, str, dict[str, Any] | None]:
    if not listes_surchargeables(details):
        return status, message, details
    d = copy.deepcopy(details)
    d["_source"] = {"status": status.value, "message": message}
    for v in d.values():
        if isinstance(v, list):
            for it in v:
                if isinstance(it, dict):
                    it.pop("faux_positif", None)
    surch = list(session.scalars(select(Surcharge).where(Surcharge.source == source, Surcharge.key == key)))
    if not surch:
        return status, message, d
    index = {(s.liste, s.ref): s for s in surch}
    trouves = 0
    for k in listes_surchargeables(d):
        for it in d.get(k) or []:
            if isinstance(it, dict) and (s := index.get((k, ref_element(it)))):
                it["faux_positif"] = {"id": s.id, "par": s.auteur, "le": s.cree_le.isoformat() + "Z", "motif": s.motif}
                s.vu_le = now
                trouves += 1
    if not trouves:
        return status, message, d
    cfg = d["_surcharge"]
    feux = [cfg.get("feu_base") or "vert"] + [
        it.get("feu") for k in listes_surchargeables(d) for it in d.get(k) or []
        if isinstance(it, dict) and it.get("feu") and not it.get("faux_positif")]
    calcule = Status.worst([FEU_STATUT.get(f, Status.UNKNOWN) for f in feux])
    # Une surcharge écarte, elle n'aggrave jamais l'état reçu.
    nouveau = calcule if calcule.severity < status.severity else status
    message = f"{message} · {trouves} faux positif{'s' if trouves > 1 else ''} déclaré{'s' if trouves > 1 else ''} dans Supext"
    return nouveau, message, d
