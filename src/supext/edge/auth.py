"""Authentification minimale : jeton par Core pour l'ingestion, HTTP Basic pour l'interface.

L'interface est exposée sur Internet : en production, ajouter une authentification
forte (SSO Entra ID / MFA) devant, par exemple via le reverse proxy.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

from fastapi import HTTPException, Request, status
from fastapi.security import HTTPBasic

_ITERATIONS = 600_000
basic = HTTPBasic(auto_error=False, realm="Supext")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _ITERATIONS)
    return f"pbkdf2_sha256${_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iterations, salt_hex, hash_hex = stored.split("$")
    except ValueError:
        return False
    if algo != "pbkdf2_sha256":
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), int(iterations))
    return hmac.compare_digest(digest.hex(), hash_hex)


def core_for_token(tokens: dict[str, str], header: str | None) -> str:
    """Renvoie le core_id correspondant au jeton Bearer, ou lève 401."""
    if header and header.lower().startswith("bearer "):
        token = header[7:].strip()
        for core_id, expected in tokens.items():
            # Un jeton vide (variable non renseignée) n'ouvre jamais l'accès.
            if token and expected and hmac.compare_digest(token.encode(), expected.encode()):
                return core_id
    raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Jeton invalide")


async def current_user(request: Request) -> str:
    users: dict[str, str] = request.app.state.settings.ui_users
    if not users:
        return "anonyme"
    creds = await basic(request)
    if creds and creds.username in users and verify_password(creds.password, users[creds.username]):
        return creds.username
    raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Authentification requise",
                        headers={"WWW-Authenticate": 'Basic realm="Supext"'})


# ---------------------------------------------------------------------------
# Session du module Paramètres (cookie signé HMAC, sans stockage serveur)
# ---------------------------------------------------------------------------

ADMIN_COOKIE = "supext_admin"
ADMIN_SESSION_SECONDS = 7 * 86400  # une semaine


def _sign(secret: str, payload: str) -> str:
    return hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()


def make_admin_cookie(secret: str, now: float) -> str:
    expiry = str(int(now) + ADMIN_SESSION_SECONDS)
    return f"{expiry}.{_sign(secret, expiry)}"


def admin_cookie_valid(secret: str, value: str | None, now: float) -> bool:
    if not value or "." not in value:
        return False
    expiry, sig = value.split(".", 1)
    if not hmac.compare_digest(sig, _sign(secret, expiry)):
        return False
    return expiry.isdigit() and int(expiry) > now
