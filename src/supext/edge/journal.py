"""Journal des changements d'état (mode expert) : chaque passage d'un contrôle d'un feu à un autre.

Lu dans check_history, qui reçoit une ligne par changement d'état (pas par mesure).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select

from .admin import is_admin
from .auth import current_user
from .db import CheckHistory, CheckState

router = APIRouter(dependencies=[Depends(current_user)])

LIMITE = 300
STATUS_FR = {"ok": "OK", "warning": "Avertissement", "critical": "Critique", "unknown": "Inconnu"}


def lire_journal(session, categorie: str | None = None, limite: int = LIMITE) -> list[dict]:
    """Derniers changements, du plus récent au plus ancien, avec l'état précédent du même contrôle."""
    prec = func.lag(CheckHistory.status).over(
        partition_by=(CheckHistory.source, CheckHistory.key), order_by=(CheckHistory.at, CheckHistory.id))
    sous = select(CheckHistory.id, CheckHistory.source, CheckHistory.key, CheckHistory.status,
                  CheckHistory.message, CheckHistory.at, prec.label("avant")).subquery()
    q = (select(sous, CheckState.name, CheckState.category)
         .join(CheckState, (CheckState.source == sous.c.source) & (CheckState.key == sous.c.key), isouter=True))
    if categorie:
        q = q.where(CheckState.category == categorie)
    q = q.order_by(sous.c.at.desc(), sous.c.id.desc()).limit(limite)
    return [{
        "at": r.at, "nom": r.name or r.key, "categorie": r.category or "", "etat": r.status, "avant": r.avant,
        "etat_fr": STATUS_FR.get(r.status, r.status), "avant_fr": STATUS_FR.get(r.avant, r.avant) if r.avant else "",
        "message": r.message or "",
    } for r in session.execute(q)]


@router.get("/journal", response_class=HTMLResponse)
def journal(request: Request, domaine: str | None = None):  # type: ignore[no-untyped-def]
    if not is_admin(request):
        return RedirectResponse("/parametres?next=/journal", status_code=303)
    from .app import templates
    with request.app.state.sessions() as session:
        lignes = lire_journal(session, domaine or None)
        domaines = sorted(c for c in session.scalars(select(CheckState.category).distinct()) if c)
    return templates.TemplateResponse(request, "journal.html", {
        "lignes": lignes, "domaines": domaines, "domaine": domaine or "", "limite": LIMITE})
