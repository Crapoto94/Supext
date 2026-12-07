"""Vérification de disponibilité d'URL (sites, applications web, API)."""

from __future__ import annotations

import asyncio
import time

import httpx

from supext.common.models import CheckResult, Status

from .base import Connector


class HttpConnector(Connector):
    """Configuration :
      targets:
        - name: Site de la ville
          url: https://www.ville.fr
          expect_status: 200        # optionnel, sinon tout code < 400 est OK
          warn_ms: 2000             # optionnel, temps de réponse au-delà duquel on passe en alerte
      verify_tls: true
    """

    type_name = "http"
    default_category = "Applications"

    async def collect(self) -> list[CheckResult]:
        verify = self.conf.get("verify_tls", True)
        async with httpx.AsyncClient(verify=verify, timeout=self.conf.get("request_timeout", 15),
                                     follow_redirects=True) as client:
            return list(await asyncio.gather(*(self._check(client, t) for t in self.conf.get("targets", []))))

    async def _check(self, client: httpx.AsyncClient, target: dict) -> CheckResult:
        name, url = target["name"], target["url"]
        key = f"url:{url}"
        start = time.perf_counter()
        try:
            resp = await client.get(url)
        except httpx.HTTPError as e:
            return self.result(key, name, status=Status.CRITICAL,
                               message=f"Injoignable : {type(e).__name__} {e}".strip(),
                               details={"url": url})
        elapsed_ms = round((time.perf_counter() - start) * 1000)
        expected = target.get("expect_status")
        ok_code = resp.status_code == expected if expected else resp.status_code < 400
        if not ok_code:
            status, msg = Status.CRITICAL, f"HTTP {resp.status_code}"
        elif target.get("warn_ms") and elapsed_ms > target["warn_ms"]:
            status, msg = Status.WARNING, f"Lent : {elapsed_ms} ms"
        else:
            status, msg = Status.OK, f"HTTP {resp.status_code} en {elapsed_ms} ms"
        return self.result(key, name, status=status, message=msg, value=elapsed_ms,
                           details={"url": url, "http_status": resp.status_code})
