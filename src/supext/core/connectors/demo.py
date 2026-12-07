"""Connecteur de démonstration : produit des états fictifs pour tester la chaîne de bout en bout."""

from __future__ import annotations

import random

from supext.common.models import CheckResult, Status

from .base import Connector

_SAMPLES = [
    ("Sauvegardes", "job:backup-ad", "Sauvegarde AD"),
    ("Sauvegardes", "job:backup-fichiers", "Sauvegarde serveurs de fichiers"),
    ("Sauvegardes", "job:backup-erp", "Sauvegarde ERP finances"),
    ("Réseau", "lien:fibre-hdv", "Lien fibre Hôtel de Ville"),
    ("Réseau", "lien:ecoles", "VPN écoles"),
    ("Serveurs", "esx:cluster-1", "Cluster ESX principal"),
    ("Téléphonie", "toip:ipbx", "IPBX"),
    ("Applications", "app:etat-civil", "Logiciel état civil"),
]


class DemoConnector(Connector):
    type_name = "demo"

    async def collect(self) -> list[CheckResult]:
        failure_rate = float(self.conf.get("failure_rate", 0.15))
        results = []
        for category, key, name in _SAMPLES:
            roll = random.random()
            if roll < failure_rate / 2:
                status, msg = Status.CRITICAL, "Échec simulé"
            elif roll < failure_rate:
                status, msg = Status.WARNING, "Dégradation simulée"
            else:
                status, msg = Status.OK, "OK"
            results.append(self.result(key, name, category=category, status=status, message=msg))
        return results
