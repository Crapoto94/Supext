"""Module Paramètres : protégé par un mot de passe dédié, distinct de l'accès au tableau de bord."""

from __future__ import annotations

import asyncio
import secrets
import time
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select

from .auth import current_user, ADMIN_COOKIE, ADMIN_SESSION_SECONDS, admin_cookie_valid, make_admin_cookie, verify_password
from .db import NotificationLog, naive_utc
from .rules import Notification

# L'accès au tableau de bord (ui_users) s'applique aussi ici, en plus du mot de passe Paramètres.
router = APIRouter(dependencies=[Depends(current_user)])


def _secret(request: Request) -> str:
    app = request.app
    if not getattr(app.state, "admin_secret", None):
        app.state.admin_secret = app.state.settings.secret_key or secrets.token_hex(32)
    return app.state.admin_secret


def _is_admin(request: Request) -> bool:
    return admin_cookie_valid(_secret(request), request.cookies.get(ADMIN_COOKIE), time.time())


def _back(msg: str, ok: bool = True) -> RedirectResponse:
    return RedirectResponse(f"/parametres?{'ok' if ok else 'err'}={quote(msg)}", status_code=303)


@router.get("/parametres", response_class=HTMLResponse)
def parametres(request: Request, ok: str | None = None, err: str | None = None):  # type: ignore[no-untyped-def]
    from .app import templates
    settings = request.app.state.settings
    if not _is_admin(request):
        return templates.TemplateResponse(request, "login.html", {
            "err": err, "configured": bool(settings.admin_password_hash)})
    with request.app.state.sessions() as session:
        logs = list(session.scalars(select(NotificationLog).order_by(NotificationLog.at.desc()).limit(20)))
    sms = settings.notifiers.sms
    return templates.TemplateResponse(request, "parametres.html", {
        "ok": ok, "err": err, "settings": settings, "sms": sms, "logs": logs,
        "email_configured": settings.notifiers.email is not None,
    })


@router.post("/parametres/login")
async def login(request: Request, password: str = Form(...)) -> RedirectResponse:
    stored = request.app.state.settings.admin_password_hash
    if not stored or not verify_password(password, stored):
        await asyncio.sleep(1)  # freine les essais en série
        return RedirectResponse(f"/parametres?err={quote('Mot de passe incorrect')}", status_code=303)
    resp = RedirectResponse("/parametres", status_code=303)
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
