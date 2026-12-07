"""Boucle principale du Core : collecte périodique et envoi vers l'Edge."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from supext.common.models import CheckResult, IngestPayload, Status

from .connectors import Connector, build_connector

log = logging.getLogger("supext.core")


class CoreRunner:
    def __init__(self, settings: dict[str, Any]):
        self.core_id: str = settings["core_id"]
        edge = settings["edge"]
        self.edge_url: str = edge["url"].rstrip("/")
        self.edge_token: str = edge["token"]
        self.push_interval: float = float(edge.get("push_interval", 60))
        self.verify_tls = edge.get("verify_tls", True)
        self.connectors: list[Connector] = [build_connector(c) for c in settings.get("connectors", [])]
        # Dernier état connu, par (source, clé). Un connecteur en échec garde ses
        # derniers résultats : un état de sauvegarde ancien vaut mieux que rien.
        self.latest: dict[tuple[str, str], CheckResult] = {}

    # -- Collecte -----------------------------------------------------------

    async def collect_once(self, connector: Connector) -> None:
        try:
            results = await asyncio.wait_for(connector.collect(), timeout=connector.timeout)
        except Exception as e:  # noqa: BLE001 - un connecteur ne doit jamais arrêter le Core
            log.warning("Connecteur %s en échec : %s", connector.id, e)
            self._set_connector_health(connector, Status.WARNING, f"Collecte en échec : {type(e).__name__} {e}")
            return

        for key in [k for k in self.latest if k[0] == connector.id]:
            del self.latest[key]  # les objets disparus de la source disparaissent aussi ici
        for r in results:
            self.latest[(r.source, r.key)] = r
        self._set_connector_health(connector, Status.OK, f"{len(results)} contrôle(s) collecté(s)")

    def _set_connector_health(self, connector: Connector, status: Status, message: str) -> None:
        r = CheckResult(source="supext", key=f"connector:{connector.id}",
                        name=f"Connecteur {connector.id} ({connector.type_name})",
                        category="Supervision", status=status, message=message)
        self.latest[(r.source, r.key)] = r

    async def _connector_loop(self, connector: Connector) -> None:
        while True:
            await self.collect_once(connector)
            await asyncio.sleep(connector.interval)

    # -- Envoi --------------------------------------------------------------

    def snapshot(self) -> IngestPayload:
        return IngestPayload(core_id=self.core_id, results=list(self.latest.values()))

    async def push_once(self, client: httpx.AsyncClient) -> bool:
        payload = self.snapshot()
        try:
            resp = await client.post(f"{self.edge_url}/api/v1/ingest",
                                     content=payload.model_dump_json(),
                                     headers={"Authorization": f"Bearer {self.edge_token}",
                                              "Content-Type": "application/json"})
            resp.raise_for_status()
        except httpx.HTTPError as e:
            log.error("Envoi vers l'Edge impossible : %s", e)
            return False
        log.info("Instantané envoyé : %d contrôle(s)", len(payload.results))
        return True

    async def _push_loop(self) -> None:
        async with httpx.AsyncClient(verify=self.verify_tls, timeout=30) as client:
            # Laisse aux connecteurs le temps d'une première collecte.
            await asyncio.sleep(min(5, self.push_interval))
            while True:
                await self.push_once(client)
                await asyncio.sleep(self.push_interval)

    async def run(self) -> None:
        from supext import build_info
        log.info("Supext Core v%s", build_info())
        log.info("Core %s démarré : %d connecteur(s), envoi vers %s toutes les %ss",
                 self.core_id, len(self.connectors), self.edge_url, self.push_interval)
        tasks = [asyncio.create_task(self._connector_loop(c)) for c in self.connectors]
        tasks.append(asyncio.create_task(self._push_loop()))
        await asyncio.gather(*tasks)
