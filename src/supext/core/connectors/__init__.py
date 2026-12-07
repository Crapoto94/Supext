"""Registre des connecteurs. Pour ajouter un outil : créer un module ici et l'ajouter à REGISTRY."""

from __future__ import annotations

from typing import Any

from .base import Connector
from .demo import DemoConnector
from .http import HttpConnector
from .sante import SanteConnector
from .veeam import VeeamConnector

REGISTRY: dict[str, type[Connector]] = {
    cls.type_name: cls for cls in (DemoConnector, HttpConnector, SanteConnector, VeeamConnector)
}


def build_connector(conf: dict[str, Any]) -> Connector:
    type_name = conf.get("type")
    if type_name not in REGISTRY:
        raise ValueError(f"Type de connecteur inconnu : {type_name!r} (connus : {sorted(REGISTRY)})")
    return REGISTRY[type_name](conf)


__all__ = ["Connector", "REGISTRY", "build_connector"]
