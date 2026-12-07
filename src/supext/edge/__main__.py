"""Lancement :
    python -m supext.edge --config config/edge.yaml            # serveur
    python -m supext.edge hash-password                        # générer un mot de passe pour ui_users
"""

from __future__ import annotations

import argparse
import getpass
import logging

import uvicorn

from .app import create_app
from .auth import hash_password
from .settings import load_settings


def main() -> None:
    parser = argparse.ArgumentParser(description="Supext Edge (serveur externe)")
    parser.add_argument("command", nargs="?", default="serve", choices=["serve", "hash-password"])
    parser.add_argument("--config", default="config/edge.yaml")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()

    if args.command == "hash-password":
        pwd = getpass.getpass("Mot de passe : ")
        if pwd != getpass.getpass("Confirmation : "):
            raise SystemExit("Les mots de passe ne correspondent pas.")
        print(hash_password(pwd))
        return

    logging.basicConfig(level=args.log_level, format="%(asctime)s %(levelname)s %(name)s : %(message)s")
    app = create_app(load_settings(args.config))
    # Derrière un reverse proxy (nginx, Caddy) qui assure le HTTPS.
    uvicorn.run(app, host=args.host, port=args.port, proxy_headers=True, log_level=args.log_level.lower())


if __name__ == "__main__":
    main()
