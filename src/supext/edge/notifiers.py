"""Envoi des notifications : mail (SMTP), SMS (Frizbi, OVH ou API HTTP générique), Teams (Workflows).

Tous les canaux sont appelés depuis l'Edge, hors du SI : ils doivent rester
utilisables quand le SI interne est indisponible (SMTP externe, API SMS
externe, Teams en ligne).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import smtplib
import ssl
import time
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr

import httpx

from .rules import Notification
from .settings import EmailSettings, NotifierSettings, SmsSettings

log = logging.getLogger("supext.notify")

_TEAMS_COLORS = {"critical": "Attention", "warning": "Warning", "unknown": "Accent", "ok": "Good"}


@dataclass
class Delivery:
    channel: str
    target: str
    ok: bool
    error: str | None = None


class Dispatcher:
    def __init__(self, settings: NotifierSettings):
        self.settings = settings

    async def send(self, n: Notification) -> list[Delivery]:
        try:
            if n.channel == "email":
                return await self._email(n)
            if n.channel == "sms":
                return await self._sms(n)
            if n.channel == "teams":
                return await self._teams(n)
            raise ValueError(f"Canal inconnu : {n.channel}")
        except Exception as e:  # noqa: BLE001 - un canal en panne ne doit pas bloquer les autres
            log.exception("Échec d'envoi %s", n.channel)
            return [Delivery(n.channel, t, False, f"{type(e).__name__}: {e}") for t in n.targets]

    # -- Mail ---------------------------------------------------------------

    async def _email(self, n: Notification) -> list[Delivery]:
        conf = self.settings.email
        if conf is None:
            log.warning("[mail non configuré] %s -> %s\n%s", n.subject, n.targets, n.body)
            return [Delivery("email", t, False, "SMTP non configuré") for t in n.targets]
        try:
            await asyncio.to_thread(_smtp_send, conf, n)
        except Exception as e:  # noqa: BLE001
            log.warning("Échec de l'envoi du mail %s : %s", n.subject, e)
            return [Delivery("email", t, False, str(e)[:300]) for t in n.targets]
        return [Delivery("email", t, True) for t in n.targets]

    async def test_email_connection(self) -> str:
        """Connexion et authentification SMTP, sans envoyer de mail."""
        conf = self.settings.email
        if conf is None:
            raise RuntimeError("Mail non configuré (BREVO_SMTP_LOGIN, BREVO_SMTP_KEY et SUPEXT_MAIL_FROM dans le .env)")

        def _test() -> None:
            with _smtp_open(conf):
                pass
        await asyncio.to_thread(_test)
        return f"Connexion SMTP réussie ({conf.host}:{conf.port}" + (", authentifié)" if conf.username else ")")

    # -- SMS ----------------------------------------------------------------

    async def _sms(self, n: Notification) -> list[Delivery]:
        conf = self.settings.sms
        if conf.provider == "console":
            log.warning("[SMS console] %s -> %s", n.body, n.targets)
            return [Delivery("sms", t, True, "console (aucun envoi réel)") for t in n.targets]
        async with httpx.AsyncClient(timeout=20) as client:
            if conf.provider == "frizbi":
                await _frizbi_sms(client, conf, n.targets, n.body, n.subject)
                return [Delivery("sms", t, True) for t in n.targets]
            if conf.provider == "ovh":
                await _ovh_sms(client, conf, n.targets, n.body)
                return [Delivery("sms", t, True) for t in n.targets]
            out = []
            for t in n.targets:
                r = await client.post(conf.url, json={"to": t, "message": n.body}, headers=conf.headers)
                out.append(Delivery("sms", t, r.is_success, None if r.is_success else f"HTTP {r.status_code}"))
            return out

    async def test_sms_connection(self) -> str:
        """Vérifie les identifiants du fournisseur SMS sans envoyer de message."""
        conf = self.settings.sms
        if conf.provider != "frizbi":
            return f"Fournisseur « {conf.provider} » : pas de test de connexion disponible."
        async with httpx.AsyncClient(timeout=20) as client:
            await _frizbi_login(client, conf)
        return f"Connexion à Frizbi réussie ({conf.api_url})."

    # -- Teams --------------------------------------------------------------

    async def _teams(self, n: Notification) -> list[Delivery]:
        card = {
            "type": "message",
            "attachments": [{
                "contentType": "application/vnd.microsoft.card.adaptive",
                "content": {
                    "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                    "type": "AdaptiveCard",
                    "version": "1.4",
                    "body": [
                        {"type": "TextBlock", "text": n.subject, "weight": "Bolder", "size": "Medium",
                         "wrap": True, "color": _TEAMS_COLORS.get(n.severity, "Default")},
                        {"type": "TextBlock", "text": n.body.replace("\n", "\n\n"), "wrap": True},
                    ],
                },
            }],
        }
        out = []
        async with httpx.AsyncClient(timeout=20) as client:
            for url in n.targets:
                r = await client.post(url, json=card)
                out.append(Delivery("teams", _mask(url), r.is_success,
                                    None if r.is_success else f"HTTP {r.status_code}: {r.text[:200]}"))
        return out


@contextlib.contextmanager
def _smtp_open(conf: EmailSettings):  # type: ignore[no-untyped-def]
    """Connexion SMTP prête à envoyer (TLS puis authentification)."""
    ctx = ssl.create_default_context()
    smtp_cls = smtplib.SMTP_SSL if conf.ssl else smtplib.SMTP
    kwargs = {"context": ctx} if conf.ssl else {}
    with smtp_cls(conf.host, conf.port, timeout=30, **kwargs) as smtp:
        if conf.starttls and not conf.ssl:
            smtp.starttls(context=ctx)
        if conf.username:
            smtp.login(conf.username, conf.password or "")
        yield smtp


def _smtp_send(conf: EmailSettings, n: Notification) -> None:
    msg = EmailMessage()
    msg["Subject"] = n.subject
    msg["From"] = formataddr((conf.sender_name, conf.sender)) if conf.sender_name else conf.sender
    msg["To"] = ", ".join(n.targets)
    msg.set_content(n.body)
    with _smtp_open(conf) as smtp:
        smtp.send_message(msg)


async def _frizbi_login(client: httpx.AsyncClient, conf: SmsSettings) -> str:
    """Frizbi (apiv2.lesmsagile.net) : POST /api/auth/login {login, password} -> {token}."""
    if not conf.login or not conf.password:
        raise RuntimeError("Identifiants Frizbi manquants (FRIZBI_LOGIN / FRIZBI_PASSWORD)")
    r = await client.post(f"{conf.api_url.rstrip('/')}/api/auth/login",
                          json={"login": conf.login, "password": conf.password})
    if r.status_code >= 300:
        raise RuntimeError(f"Authentification Frizbi refusée : HTTP {r.status_code} {r.text[:200]}")
    token = (r.json() or {}).get("token")
    if not token:
        raise RuntimeError("Frizbi n'a pas renvoyé de jeton")
    return token


def frizbi_mobile(number: str) -> str:
    """Frizbi attend le format national (0601020304) : +33 6 01... -> 0601..."""
    n = "".join(ch for ch in number if ch.isdigit() or ch == "+")
    if n.startswith("+33"):
        n = "0" + n[3:]
    elif n.startswith("0033"):
        n = "0" + n[4:]
    return n


async def _frizbi_sms(client: httpx.AsyncClient, conf: SmsSettings, targets: list[str], text: str,
                      title: str) -> None:
    """Même format que l'envoi d'APM (API Frizbi v2, POST /api/sms/send)."""
    token = await _frizbi_login(client, conf)
    stamp = int(time.time() * 1000)
    payload = {
        "customerSmsId": f"supext_{stamp}",
        "title": title[:100] or "Supext",
        "message": text,
        "customerSenderId": conf.sender or "SUPEXT",
        "tpoa": conf.tpoa,
        "smsContacts": [{"customerSmsContactId": f"supext_{stamp}_{i}", "mobile": frizbi_mobile(t)}
                        for i, t in enumerate(targets)],
    }
    r = await client.post(f"{conf.api_url.rstrip('/')}/api/sms/send", json=payload,
                          headers={"Authorization": f"Bearer {token}"})
    data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.status_code >= 300 or data.get("status") != "success":
        detail = data.get("details") or data.get("message") or r.text[:200]
        raise RuntimeError(f"Frizbi a refusé l'envoi : HTTP {r.status_code} {detail}")


async def _ovh_sms(client: httpx.AsyncClient, conf: SmsSettings, targets: list[str], text: str) -> None:
    """API OVHcloud SMS (signature « $1$ » des API OVH). À valider avec votre compte SMS."""
    url = f"{conf.endpoint}/sms/{conf.service_name}/jobs"
    body = json.dumps({"message": text, "receivers": targets, "sender": conf.sender,
                       "noStopClause": True, "priority": "high"})
    ts = str(int(time.time()))
    raw = "+".join([conf.application_secret or "", conf.consumer_key or "", "POST", url, body, ts])
    headers = {
        "X-Ovh-Application": conf.application_key or "",
        "X-Ovh-Consumer": conf.consumer_key or "",
        "X-Ovh-Timestamp": ts,
        "X-Ovh-Signature": "$1$" + hashlib.sha1(raw.encode()).hexdigest(),
        "Content-Type": "application/json",
    }
    r = await client.post(url, content=body, headers=headers)
    r.raise_for_status()


def _mask(url: str) -> str:
    """Les URL de webhook Teams contiennent un secret : on ne les journalise pas en entier."""
    return url[:40] + "…" if len(url) > 40 else url
