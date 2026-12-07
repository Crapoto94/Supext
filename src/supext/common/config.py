"""Chargement de fichiers YAML avec substitution des variables d'environnement.

Les secrets (mots de passe, jetons) ne doivent pas être écrits dans les
fichiers de configuration : on y met ${NOM_VARIABLE} et on les fournit par
l'environnement. ${NOM:-defaut} donne une valeur par défaut.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml

_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def _expand(value: Any) -> Any:
    if isinstance(value, str):
        def repl(m: re.Match[str]) -> str:
            name, default = m.group(1), m.group(2)
            if name in os.environ:
                return os.environ[name]
            if default is not None:
                return default
            raise KeyError(f"Variable d'environnement manquante : {name}")

        return _VAR.sub(repl, value)
    if isinstance(value, dict):
        return {k: _expand(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand(v) for v in value]
    return value


def load_dotenv(path: str | Path = ".env") -> None:
    """Charge un fichier .env (NOM=valeur) sans écraser les variables déjà définies."""
    p = Path(path)
    if not p.is_file():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        os.environ.setdefault(name.strip(), value.strip().strip('"').strip("'"))


def load_yaml(path: str | Path) -> dict[str, Any]:
    load_dotenv(Path(path).resolve().parent.parent / ".env")
    load_dotenv(".env")
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return _expand(data)
