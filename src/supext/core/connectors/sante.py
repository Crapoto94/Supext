"""Backend de santé de la ville : GET {url}/v1/sante, authentifié par l'en-tête X-API-Key.

Le backend agrège lui-même les outils (dsihub, studio_irs...) et renvoie des
« feux » par indicateur :

    {"genere_le": "...", "feu_global": "vert",
     "indicateurs": [{"id": "reseau", "libelle": "Réseau (switchs)", "source": "dsihub",
                      "feu": "vert", "resume": "197/197 switchs en ligne",
                      "donnees_du": "...", "details": {...}}]}
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from supext.common.models import CheckResult, Status, utcnow

from .base import Connector

FEUX = {
    "vert": Status.OK,
    "orange": Status.WARNING,
    "jaune": Status.WARNING,
    "rouge": Status.CRITICAL,
}


class SanteConnector(Connector):
    """Configuration :
      url: https://chat.ivry94.fr/supext
      api_key: ${SUPEXT_API_KEY}
      use_system_proxy: false    # le proxy de la mairie ne laisse pas passer (HTTP 503)
      max_age_minutes: 30        # indicateur dont les données sont plus vieilles : inconnu
      categories:                # optionnel : id d'indicateur -> catégorie affichée
        reseau: Réseau           # par défaut : le libellé de l'indicateur
    """

    type_name = "sante"
    default_category = "Infrastructure"

    async def collect(self) -> list[CheckResult]:
        url = self.conf["url"].rstrip("/") + "/v1/sante"
        async with httpx.AsyncClient(timeout=self.conf.get("request_timeout", 20),
                                     trust_env=self.conf.get("use_system_proxy", False),
                                     verify=self.conf.get("verify_tls", True)) as client:
            resp = await client.get(url, headers={"X-API-Key": self.conf["api_key"],
                                                  "Accept": "application/json"})
        if resp.status_code != 200:
            # Le code HTTP remonte dans le contrôle « Connecteur » visible sur le tableau de bord.
            raise RuntimeError(f"HTTP {resp.status_code} sur {url} : {resp.text[:200]}")
        return self.parse(resp.json())

    def parse(self, payload: dict[str, Any], now: datetime | None = None) -> list[CheckResult]:
        now = now or utcnow()
        return [self._indicator(ind, now) for ind in payload.get("indicateurs", [])]

    def _indicator(self, ind: dict[str, Any], now: datetime) -> CheckResult:
        ind_id = str(ind.get("id", "?"))
        libelle = ind.get("libelle") or ind_id
        feu = str(ind.get("feu", "")).lower()
        status = FEUX.get(feu, Status.UNKNOWN)
        message = ind.get("resume") or f"Feu {feu or 'absent'}"

        measured = _parse_dt(ind.get("donnees_du")) or now
        max_age = timedelta(minutes=float(self.conf.get("max_age_minutes", 30)))
        if now - measured > max_age:
            minutes = int((now - measured).total_seconds() // 60)
            status = Status.UNKNOWN
            message = f"Données anciennes ({minutes} min) - dernier état : {feu or '?'}, {message}"

        details = {"feu": feu, "outil": ind.get("source"), **(ind.get("details") or {})}
        compteur = _compteur(details, ind_id)
        if compteur:
            details["_compteur"] = compteur
        return self.result(
            f"indicateur:{ind_id}",
            libelle,
            category=self.conf.get("categories", {}).get(ind_id, libelle),
            status=status,
            message=message,
            measured_at=measured,
            details=details,
        )


def _compteur(d: dict[str, Any], ind_id: str = "") -> dict[str, Any] | None:
    """Nombre d'éléments OK sur le total, affiché sur les tuiles (ex. 197/197 switchs).

    Convention Supext : details["_compteur"] = {"ok": int, "total": int, "unite": str}.
    """
    try:
        if "switchs_total" in d:
            return {"ok": int(d.get("switchs_en_ligne", 0)), "total": int(d["switchs_total"]), "unite": "switchs"}
        if "sondes_total" in d:
            total = int(d["sondes_total"])
            ko = sum(int(d.get(k, 0) or 0) for k in ("sondes_en_panne", "sondes_degradees", "sondes_sans_mesure"))
            return {"ok": max(total - ko, 0), "total": total, "unite": "sondes"}
        if "applications_total" in d:
            apps = d.get("applications") or []
            ok = sum(1 for a in apps if a.get("feu") == "vert") if apps else int(d.get("en_ligne", 0))
            return {"ok": ok, "total": int(d["applications_total"]), "unite": "applications"}
        if "apis_total" in d:
            return {"ok": int(d.get("disponibles", 0)), "total": int(d["apis_total"]), "unite": "API"}
        # Vue globale du SI (Studio IRS)
        # Serveurs, postes et VM : nombre en ligne / allumés, simple information (« info ») :
        # un poste éteint ou un serveur arrêté de longue date n'est pas un défaut.
        if ind_id == "serveurs" and "total" in d:
            return {"ok": int(d.get("en_ligne", 0)), "total": int(d["total"]), "unite": "serveurs en ligne", "info": True}
        if ind_id == "postes" and "total" in d:
            return {"ok": int(d.get("en_ligne", 0)), "total": int(d["total"]), "unite": "postes allumés", "info": True}
        if ind_id == "certificats" and "certificats_sites" in d:
            t = int(d["certificats_sites"])
            ko = int(d.get("sites_expires_ou_7j", 0) or 0) + int(d.get("sites_moins_30j", 0) or 0)
            return {"ok": max(t - ko, 0), "total": t, "unite": "certificats de site valides"}
        if ind_id == "fraicheur" and "sources_total" in d:
            return {"ok": int(d.get("sources_a_jour", 0)), "total": int(d["sources_total"]), "unite": "sources à jour"}
        if ind_id == "comptes_ad" and "comptes_total" in d:
            return {"ok": int(d.get("comptes_actifs", 0)), "total": int(d["comptes_total"]), "unite": "comptes actifs", "info": True}
        if ind_id == "hyperviseur" and "noeuds_total" in d:
            return {"ok": int(d.get("noeuds_operationnels", 0)), "total": int(d["noeuds_total"]), "unite": "nœuds opérationnels"}
        if ind_id == "sauvegardes" and "vm_protegees" in d:
            return {"ok": int(d.get("vm_a_jour", 0)), "total": int(d["vm_protegees"]), "unite": "VM sauvegardées dans leur délai"}
        if ind_id == "sauvegardes" and "reussies_24h" in d:
            ok = int(d.get("reussies_24h", 0))
            return {"ok": ok, "total": ok + int(d.get("echecs_24h", 0)), "unite": "sauvegardes (24 h)"}
        if ind_id == "virtualisation" and "vm_total" in d:
            return {"ok": int(d.get("vm_allumees", 0)), "total": int(d["vm_total"]), "unite": "VM allumées", "info": True}
        if ind_id == "bases_de_donnees" and "total" in d:
            return {"ok": int(d.get("joignables", 0)), "total": int(d["total"]), "unite": "bases"}
        if ind_id == "nas" and "nas_total" in d:
            return {"ok": int(d.get("nas_ok", 0)), "total": int(d["nas_total"]), "unite": "NAS sans anomalie"}
        if ind_id == "securite" and "sla_total" in d:
            total = int(d["sla_total"])
            return {"ok": max(total - int(d.get("sla_en_depassement", 0)), 0), "total": total, "unite": "SLA respectés"}
    except (TypeError, ValueError):
        return None
    return None


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
