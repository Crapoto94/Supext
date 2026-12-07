"""Veeam Backup & Replication via son API REST (v12+, port 9419 par défaut).

À valider sur votre serveur : version d'API (x-api-version) et droits du
compte de service (un compte en lecture seule « Veeam Backup Viewer » suffit).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx

from supext.common.models import CheckResult, Status, utcnow

from .base import Connector

_RESULT_MAP = {
    "Success": Status.OK,
    "Warning": Status.WARNING,
    "Failed": Status.CRITICAL,
    "None": Status.UNKNOWN,
}


class VeeamConnector(Connector):
    """Configuration :
      url: https://veeam.mairie.local:9419
      username: ${VEEAM_USER}
      password: ${VEEAM_PASSWORD}
      api_version: 1.1-rev2
      max_age_hours: 26        # au-delà sans exécution réussie : critique
      include_disabled: false
      verify_tls: false        # certificat auto-signé fréquent sur Veeam
    """

    type_name = "veeam"
    default_category = "Sauvegardes"

    async def collect(self) -> list[CheckResult]:
        headers = {"x-api-version": self.conf.get("api_version", "1.1-rev2")}
        async with httpx.AsyncClient(base_url=self.conf["url"], headers=headers,
                                     verify=self.conf.get("verify_tls", True), timeout=30) as client:
            token = await self._login(client)
            resp = await client.get("/api/v1/jobs/states", params={"limit": 1000},
                                    headers={"Authorization": f"Bearer {token}"})
            resp.raise_for_status()
            jobs = resp.json().get("data", [])
        return [r for job in jobs if (r := self._job_result(job)) is not None]

    async def _login(self, client: httpx.AsyncClient) -> str:
        resp = await client.post("/api/oauth2/token", data={
            "grant_type": "password",
            "username": self.conf["username"],
            "password": self.conf["password"],
        })
        resp.raise_for_status()
        return resp.json()["access_token"]

    def _job_result(self, job: dict) -> CheckResult | None:
        disabled = str(job.get("status", "")).lower() == "disabled"
        if disabled and not self.conf.get("include_disabled", False):
            return None

        last_result = str(job.get("lastResult", "None"))
        status = _RESULT_MAP.get(last_result, Status.UNKNOWN)
        last_run = _parse_dt(job.get("lastRun"))
        message = f"Dernier résultat : {last_result}"

        max_age = timedelta(hours=float(self.conf.get("max_age_hours", 26)))
        if not disabled and last_run and utcnow() - last_run > max_age:
            hours = int((utcnow() - last_run).total_seconds() // 3600)
            status, message = Status.CRITICAL, f"Aucune exécution depuis {hours} h ({last_result})"
        elif disabled:
            status, message = Status.OK, "Job désactivé"

        return self.result(
            f"job:{job.get('id', job.get('name'))}",
            job.get("name", "?"),
            status=status,
            message=message,
            details={
                "type": job.get("type"),
                "etat": job.get("status"),
                "dernier_resultat": last_result,
                "derniere_execution": job.get("lastRun"),
                "prochaine_execution": job.get("nextRun"),
                "depot": job.get("repositoryName"),
                "objets": job.get("objectsCount"),
            },
        )


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
