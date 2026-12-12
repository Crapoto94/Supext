"""Supext : supervision externe de la ville."""

from __future__ import annotations

import subprocess
from functools import lru_cache

# Version unique du projet (reprise par pyproject.toml). À augmenter à chaque livraison.
__version__ = "0.9.12"


@lru_cache(maxsize=1)
def build_info() -> str:
    """Version affichée, complétée du commit git déployé s'il est connu (ex. « 0.2.0 (c216089) »).

    Sur le serveur, le service tourne dans le dépôt cloné (/opt/supext) : le commit
    permet de savoir d'un coup d'œil si la dernière mise à jour a bien été appliquée.
    """
    try:
        commit = subprocess.run(["git", "-c", "safe.directory=*", "rev-parse", "--short", "HEAD"], capture_output=True,
                                text=True, timeout=3).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        commit = ""
    return f"{__version__} ({commit})" if commit else __version__
