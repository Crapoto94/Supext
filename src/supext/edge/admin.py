"""Module Paramètres : protégé par un mot de passe dédié, distinct de l'accès au tableau de bord."""

from __future__ import annotations

import os

import asyncio
import re
import secrets
import time
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select

from .auth import current_user, ADMIN_COOKIE, ADMIN_SESSION_SECONDS, admin_cookie_valid, make_admin_cookie, verify_password
from collections import defaultdict

from .db import AlertContact, AlertRule, CheckState, NotificationLog, naive_utc
from .rules import STATUS_FR, Notification
from . import seuils as seuils_kpi
from .ui_rules import SEUILS, normalize_phone

# L'accès au tableau de bord (ui_users) s'applique aussi ici, en plus du mot de passe Paramètres.
router = APIRouter(dependencies=[Depends(current_user)])


def _secret_persistant() -> str:
    """Clé de signature des sessions gardée dans data/ : une session expert survit aux redémarrages et mises à jour."""
    p = Path(os.environ.get("SUPEXT_SECRET_FILE", "data/admin_secret"))
    try:
        if p.exists() and len(v := p.read_text(encoding="utf-8").strip()) >= 32:
            return v
        p.parent.mkdir(parents=True, exist_ok=True)
        v = secrets.token_hex(32)
        p.write_text(v, encoding="utf-8")
        os.chmod(p, 0o600)
        return v
    except OSError:
        return secrets.token_hex(32)


def _secret(request: Request) -> str:
    app = request.app
    if not getattr(app.state, "admin_secret", None):
        app.state.admin_secret = app.state.settings.secret_key or _secret_persistant()
    return app.state.admin_secret


def _is_admin(request: Request) -> bool:
    return admin_cookie_valid(_secret(request), request.cookies.get(ADMIN_COOKIE), time.time())


is_admin = _is_admin  # utilisé aussi par le tableau de bord (mode expert)


def _safe_next(target: str | None) -> str:
    """Adresse de retour après connexion : un chemin du site seulement (pas d'URL externe)."""
    t = (target or "").strip()
    interdits = (chr(92), chr(13), chr(10))  # antislash, retours à la ligne : détournement de l'adresse
    ok = t.startswith("/") and not t.startswith("//") and not any(c in t for c in interdits)
    return t if ok else ""


def _back(msg: str, ok: bool = True, anchor: str = "") -> RedirectResponse:
    url = f"/parametres?{'ok' if ok else 'err'}={quote(msg)}" + (f"#{anchor}" if anchor else "")
    return RedirectResponse(url, status_code=303)


@router.get("/parametres", response_class=HTMLResponse)
def parametres(request: Request, ok: str | None = None, err: str | None = None,
               next: str | None = None):  # type: ignore[no-untyped-def]
    from .app import templates
    settings = request.app.state.settings
    retour = _safe_next(next)
    if _is_admin(request):
        if retour:  # déjà connecté : on poursuit directement (ex. bouton « Mode expert »)
            return RedirectResponse(retour, status_code=303)
    else:
        return templates.TemplateResponse(request, "login.html", {
            "err": err, "configured": bool(settings.admin_password_hash), "next": retour})
    with request.app.state.sessions() as session:
        logs = list(session.scalars(select(NotificationLog).order_by(NotificationLog.at.desc()).limit(20)))
        contacts = list(session.scalars(select(AlertContact).order_by(AlertContact.name)))
        rules = list(session.scalars(select(AlertRule).order_by(AlertRule.name)))
        names = {f"{c.source}/{c.key}": c.name for c in session.scalars(select(CheckState))}
        reglages = seuils_kpi.lire(session)
    sms = settings.notifiers.sms
    return templates.TemplateResponse(request, "parametres.html", {
        "ok": ok, "err": err, "settings": settings, "sms": sms, "logs": logs,
        "email_configured": settings.notifiers.email is not None, "mail": settings.notifiers.email,
        "contacts": contacts, "contacts_by_id": {c.id: c for c in contacts}, "rules": rules,
        "check_names": names, "seuils": SEUILS, "maj": _etat_maj(request), "reglages": reglages,
    })


@router.post("/parametres/login")
async def login(request: Request, password: str = Form(...), next: str = Form("")) -> RedirectResponse:
    stored = request.app.state.settings.admin_password_hash
    retour = _safe_next(next)
    if not stored or not verify_password(password, stored):
        await asyncio.sleep(1)  # freine les essais en série
        suite = f"&next={quote(retour, safe='')}" if retour else ""
        return RedirectResponse(f"/parametres?err={quote('Mot de passe incorrect')}{suite}", status_code=303)
    resp = RedirectResponse(retour or "/parametres", status_code=303)
    resp.set_cookie(ADMIN_COOKIE, make_admin_cookie(_secret(request), time.time()), max_age=ADMIN_SESSION_SECONDS,
                    httponly=True, samesite="strict", secure=request.url.scheme == "https")
    return resp


@router.post("/parametres/logout")
def logout() -> RedirectResponse:
    resp = RedirectResponse("/", status_code=303)
    resp.delete_cookie(ADMIN_COOKIE)
    return resp


@router.post("/parametres/sms/test-connexion")
async def sms_test_connection(request: Request) -> RedirectResponse:
    if not _is_admin(request):
        return RedirectResponse("/parametres", status_code=303)
    try:
        return _back(await request.app.state.dispatcher.test_sms_connection())
    except Exception as e:  # noqa: BLE001
        return _back(f"Échec : {e}", ok=False)


@router.post("/parametres/sms/test-envoi")
async def sms_test_send(request: Request, mobile: str = Form(...),
                        message: str = Form("Test Supext : l'envoi de SMS fonctionne.")) -> RedirectResponse:
    if not _is_admin(request):
        return RedirectResponse("/parametres", status_code=303)
    mobile = mobile.strip()
    if not mobile:
        return _back("Numéro manquant", ok=False)
    n = Notification(channel="sms", targets=[mobile], subject="Test Supext", body=message[:300], severity="ok")
    deliveries = await request.app.state.dispatcher.send(n)
    with request.app.state.sessions() as session, session.begin():
        for d in deliveries:
            session.add(NotificationLog(alert_id=None, at=naive_utc(), channel="sms", target=d.target,
                                        subject="Test manuel (Paramètres)", ok=d.ok, error=d.error))
    d = deliveries[0]
    if d.ok:
        return _back(f"SMS envoyé à {mobile}" + (f" ({d.error})" if d.error else ""))
    return _back(f"Échec de l'envoi à {mobile} : {d.error}", ok=False)


@router.post("/parametres/mail/test-connexion")
async def mail_test_connection(request: Request) -> RedirectResponse:
    if not _is_admin(request):
        return RedirectResponse("/parametres", status_code=303)
    try:
        return _back(await request.app.state.dispatcher.test_email_connection(), anchor="mail")
    except Exception as e:  # noqa: BLE001
        return _back(f"Échec : {e}", ok=False, anchor="mail")


@router.post("/parametres/mail/test-envoi")
async def mail_test_send(request: Request, destinataire: str = Form(...)) -> RedirectResponse:
    if not _is_admin(request):
        return RedirectResponse("/parametres", status_code=303)
    dest = destinataire.strip()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", dest):
        return _back("Adresse mail invalide", ok=False, anchor="mail")
    n = Notification(channel="email", targets=[dest], subject="Test Supext : envoi de mail",
                     body="Ce mail de test confirme que Supext peut envoyer des alertes par mail.\n\n— Supext",
                     severity="ok")
    deliveries = await request.app.state.dispatcher.send(n)
    with request.app.state.sessions() as session, session.begin():
        for d in deliveries:
            session.add(NotificationLog(alert_id=None, at=naive_utc(), channel="email", target=d.target,
                                        subject="Test manuel (Paramètres)", ok=d.ok, error=d.error))
    d = deliveries[0]
    if d.ok:
        return _back(f"Mail de test envoyé à {dest}", anchor="mail")
    return _back(f"Échec de l'envoi à {dest} : {d.error}", ok=False, anchor="mail")


# ---------------------------------------------------------------------------
# Mise à jour depuis Paramètres
# ---------------------------------------------------------------------------
# Le bouton dépose data/maj/demande ; systemd (deploy/install-update-unit.sh) lance alors
# deploy/update.sh en root. L'application ne choisit pas la commande : elle ne fait que demander.

UNITE_MAJ = Path("/etc/systemd/system/supext-update.path")


def _dossier_maj(request: Request) -> Path:
    return getattr(request.app.state, "maj_dir", None) or Path("data/maj")


def _lire(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


# Version publiée sur GitHub (dépôt public), relue au plus toutes les 10 minutes.
DEPOT_GIT = os.environ.get("SUPEXT_DEPOT", "Crapoto94/Supext")
BRANCHE_GIT = os.environ.get("SUPEXT_BRANCHE", "main")
_git_cache: dict = {}


def _commit_local() -> str:
    import subprocess
    try:
        return subprocess.run(["git", "-c", "safe.directory=*", "rev-parse", "HEAD"], capture_output=True,
                              text=True, timeout=3).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _version_git(local: str) -> dict:
    """Dernière version publiée : numéro, commit, date et nouveautés depuis le commit en service."""
    import re
    import time

    import httpx
    if os.environ.get("SUPEXT_SANS_GIT"):  # tests, serveur sans accès Internet
        return {}
    cle = (DEPOT_GIT, BRANCHE_GIT, local)
    if (c := _git_cache.get(cle)) and time.time() - c[0] < 600:
        return c[1]
    api = f"https://api.github.com/repos/{DEPOT_GIT}"
    try:
        with httpx.Client(timeout=5, headers={"Accept": "application/vnd.github+json", "User-Agent": "supext"}) as h:
            dernier = h.get(f"{api}/commits/{BRANCHE_GIT}").raise_for_status().json()
            init = h.get(f"https://raw.githubusercontent.com/{DEPOT_GIT}/{dernier['sha']}/src/supext/__init__.py").text
            m = re.search(r'__version__\s*=\s*"([^"]+)"', init)
            info = {"version": m.group(1) if m else "?", "commit": dernier["sha"][:7],
                    "date": dernier["commit"]["committer"]["date"], "a_jour": bool(local) and dernier["sha"] == local,
                    "nouveautes": []}
            if local and not info["a_jour"]:
                comp = h.get(f"{api}/compare/{local}...{dernier['sha']}")
                if comp.status_code == 200:
                    info["nouveautes"] = [x["commit"]["message"].splitlines()[0]
                                          for x in reversed(comp.json().get("commits", []))][:15]
                    info["retard"] = comp.json().get("ahead_by")
    except (httpx.HTTPError, KeyError, ValueError) as e:
        info = {"erreur": f"GitHub injoignable ({type(e).__name__})"}
    _git_cache[cle] = (time.time(), info)
    return info


def _etat_maj(request: Request) -> dict:
    from supext import build_info
    d = _dossier_maj(request)
    unite = getattr(request.app.state, "maj_unit", None) or UNITE_MAJ
    debut, fin, code = _lire(d / "debut"), _lire(d / "fin"), _lire(d / "code")
    en_cours = (d / "demande").exists() or bool(debut and (not fin or fin < debut))
    journal = _lire(d / "journal.log").splitlines()[-15:]
    lire_git = getattr(request.app.state, "maj_git", None) or _version_git
    return {"installee": unite.exists(), "en_cours": en_cours, "version": build_info(),
            "fin": fin, "reussie": code == "0" if code else None, "journal": "\n".join(journal),
            "git": lire_git(_commit_local())}


@router.post("/parametres/maj")
def maj_demander(request: Request) -> RedirectResponse:
    if not _is_admin(request):
        return RedirectResponse("/parametres", status_code=303)
    etat = _etat_maj(request)
    if not etat["installee"]:
        return _back("Mise à jour depuis l'application pas encore installée sur ce serveur", ok=False, anchor="maj")
    if etat["en_cours"]:
        return _back("Une mise à jour est déjà en cours", ok=False, anchor="maj")
    d = _dossier_maj(request)
    try:
        d.mkdir(parents=True, exist_ok=True)
        (d / "demande").write_text(naive_utc().isoformat() + "Z", encoding="utf-8")
    except OSError as e:
        return _back(f"Impossible de demander la mise à jour : {e}", ok=False, anchor="maj")
    return _back("Mise à jour lancée : Supext redémarre dans une à deux minutes, rechargez ensuite la page",
                 anchor="maj")


# ---------------------------------------------------------------------------
# Personnes à prévenir
# ---------------------------------------------------------------------------

def _refuse(request: Request) -> RedirectResponse | None:
    return None if _is_admin(request) else RedirectResponse("/parametres", status_code=303)


@router.post("/parametres/personnes")
def contact_add(request: Request, name: str = Form(...), phone: str = Form(...)) -> RedirectResponse:
    if r := _refuse(request):
        return r
    try:
        phone = normalize_phone(phone)
    except ValueError as e:
        return _back(str(e), ok=False, anchor="personnes")
    with request.app.state.sessions() as session, session.begin():
        session.add(AlertContact(name=name.strip(), phone=phone))
    return _back(f"{name.strip()} ajouté(e)", anchor="personnes")


@router.post("/parametres/personnes/{cid}/modifier")
def contact_edit(request: Request, cid: int, name: str = Form(...), phone: str = Form(...)) -> RedirectResponse:
    if r := _refuse(request):
        return r
    try:
        phone = normalize_phone(phone)
    except ValueError as e:
        return _back(str(e), ok=False, anchor="personnes")
    with request.app.state.sessions() as session, session.begin():
        c = session.get(AlertContact, cid)
        if c:
            c.name, c.phone = name.strip(), phone
    return _back(f"{name.strip()} modifié(e)", anchor="personnes")


@router.post("/parametres/personnes/{cid}/supprimer")
def contact_delete(request: Request, cid: int) -> RedirectResponse:
    if r := _refuse(request):
        return r
    with request.app.state.sessions() as session, session.begin():
        c = session.get(AlertContact, cid)
        if c:
            for rule in session.scalars(select(AlertRule)):
                if cid in (rule.contact_ids or []):
                    rule.contact_ids = [i for i in rule.contact_ids if i != cid]
            session.delete(c)
    return _back("Personne supprimée", anchor="personnes")


# ---------------------------------------------------------------------------
# Règles d'envoi SMS
# ---------------------------------------------------------------------------

@router.get("/parametres/regles/{rid}", response_class=HTMLResponse)
def rule_form(request: Request, rid: str):  # type: ignore[no-untyped-def]
    from .app import templates
    if r := _refuse(request):
        return r
    with request.app.state.sessions() as session:
        rule = session.get(AlertRule, int(rid)) if rid.isdigit() else None
        if rule is None:
            rule = AlertRule(name="", active=True, all_checks=False, checks=[], contact_ids=[],
                             min_status="critical", for_minutes=0, notify_recovery=True)
        contacts = list(session.scalars(select(AlertContact).order_by(AlertContact.name)))
        by_cat: dict[str, list[CheckState]] = defaultdict(list)
        for c in session.scalars(select(CheckState).order_by(CheckState.category, CheckState.name)):
            by_cat[c.category].append(c)
    return templates.TemplateResponse(request, "regle.html", {
        "rule": rule, "contacts": contacts, "by_cat": dict(sorted(by_cat.items())),
        "seuils": SEUILS, "status_fr": STATUS_FR,
    })


@router.post("/parametres/seuils/enregistrer")
def seuils_save(request: Request, postes_nuit_orange_pct: float = Form(...), postes_nuit_rouge_pct: float = Form(...)) -> RedirectResponse:
    if r := _refuse(request):
        return r
    if not (0 <= postes_nuit_orange_pct <= 100 and 0 <= postes_nuit_rouge_pct <= 100):
        return _back("Les seuils sont des pourcentages entre 0 et 100", ok=False, anchor="seuils")
    if postes_nuit_rouge_pct < postes_nuit_orange_pct:
        return _back("Le seuil rouge doit être supérieur ou égal au seuil orange", ok=False, anchor="seuils")
    from .ingest import reappliquer
    with request.app.state.sessions() as session, session.begin():
        seuils_kpi.ecrire(session, {"postes_nuit_orange_pct": postes_nuit_orange_pct, "postes_nuit_rouge_pct": postes_nuit_rouge_pct})
        session.flush()
        for st in list(session.scalars(select(CheckState).where(CheckState.key == seuils_kpi.CLE_POSTES_NUIT))):
            reappliquer(session, st.source, st.key, naive_utc())
    return _back("Seuils enregistrés", anchor="seuils")


@router.post("/parametres/regles/enregistrer")
def rule_save(request: Request, rid: str = Form(""), name: str = Form(...), active: bool = Form(False),
              all_checks: bool = Form(False), checks: list[str] = Form(default=[]),
              contacts: list[int] = Form(default=[]), min_status: str = Form("critical"),
              for_minutes: float = Form(0), notify_recovery: bool = Form(False)) -> RedirectResponse:
    if r := _refuse(request):
        return r
    # Seul le rouge alerte (un orange n'est pas un incident) : tout autre seuil, y compris celui
    # d'un ancien formulaire, est ramené à « critique ».
    if min_status not in SEUILS:
        min_status = "critical"
    if not all_checks and not checks:
        return _back("Cochez au moins un indicateur, ou « Tous les indicateurs »", ok=False, anchor="regles")
    with request.app.state.sessions() as session, session.begin():
        rule = session.get(AlertRule, int(rid)) if rid.isdigit() else None
        if rule is None:
            rule = AlertRule()
            session.add(rule)
        rule.name = name.strip() or "Règle sans nom"
        rule.active = active
        rule.all_checks = all_checks
        rule.checks = [] if all_checks else checks
        rule.contact_ids = contacts
        rule.min_status = min_status
        rule.for_minutes = max(0.0, for_minutes)
        rule.notify_recovery = notify_recovery
    return _back(f"Règle « {name.strip()} » enregistrée", anchor="regles")


@router.post("/parametres/regles/{rid}/activer")
def rule_toggle(request: Request, rid: int) -> RedirectResponse:
    if r := _refuse(request):
        return r
    with request.app.state.sessions() as session, session.begin():
        rule = session.get(AlertRule, rid)
        if rule:
            rule.active = not rule.active
            msg = f"Règle « {rule.name} » {'activée' if rule.active else 'désactivée'}"
    return _back(msg if rule else "Règle introuvable", anchor="regles")


@router.post("/parametres/regles/{rid}/supprimer")
def rule_delete(request: Request, rid: int) -> RedirectResponse:
    if r := _refuse(request):
        return r
    with request.app.state.sessions() as session, session.begin():
        rule = session.get(AlertRule, rid)
        if rule:
            session.delete(rule)
    return _back("Règle supprimée", anchor="regles")


@router.post("/parametres/regles/{rid}/tester")
async def rule_test(request: Request, rid: int) -> RedirectResponse:
    """Envoie tout de suite un SMS de test aux destinataires de la règle, avec l'état actuel."""
    if r := _refuse(request):
        return r
    with request.app.state.sessions() as session:
        rule = session.get(AlertRule, rid)
        if rule is None:
            return _back("Règle introuvable", ok=False, anchor="regles")
        phones = [c.phone for c in session.scalars(select(AlertContact)) if c.id in (rule.contact_ids or [])]
        states = list(session.scalars(select(CheckState)))
        watched = states if rule.all_checks else [s for s in states if f"{s.source}/{s.key}" in (rule.checks or [])]
        from supext.common.models import Status
        from .rules import seuil_effectif
        seuil = seuil_effectif(Status(rule.min_status) if rule.min_status in {st.value for st in Status} else Status.CRITICAL)
        hors = [s for s in watched if Status(s.status).severity >= seuil]
        name = rule.name
    if not phones:
        return _back(f"La règle « {name} » n'a aucun destinataire", ok=False, anchor="regles")
    etat = ("tout est OK" if not hors else
            f"{len(hors)} indicateur(s) hors seuil : " + ", ".join(f"{s.name} ({STATUS_FR[s.status]})" for s in hors))
    body = f"Supext TEST de la règle « {name} » ({len(watched)} indicateur(s) suivi(s)) : {etat}"[:300]
    n = Notification(channel="sms", targets=phones, subject=f"Test de la règle {name}", body=body, severity="ok")
    deliveries = await request.app.state.dispatcher.send(n)
    with request.app.state.sessions() as session, session.begin():
        for d in deliveries:
            session.add(NotificationLog(alert_id=None, at=naive_utc(), channel="sms", target=d.target,
                                        subject=f"Test de la règle « {name} »", ok=d.ok, error=d.error))
    ko = [d for d in deliveries if not d.ok]
    if ko:
        return _back(f"Échec du test : {ko[0].error}", ok=False, anchor="regles")
    return _back(f"SMS de test envoyé à {len(deliveries)} personne(s)", anchor="regles")
