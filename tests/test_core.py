from __future__ import annotations

import asyncio
from datetime import timedelta

from supext.common.models import Status, utcnow
from supext.core.connectors import build_connector
from supext.core.connectors.base import Connector
from supext.core.runner import CoreRunner


def runner(connectors: list[dict]) -> CoreRunner:
    return CoreRunner({"core_id": "c", "edge": {"url": "http://x", "token": "t"}, "connectors": connectors})


def test_connecteur_en_echec_garde_dernier_etat():
    r = runner([{"id": "demo", "type": "demo", "failure_rate": 0}])
    conn = r.connectors[0]
    asyncio.run(r.collect_once(conn))
    n = len(r.latest)
    assert r.latest[("supext", "connector:demo")].status == Status.OK

    async def boom():
        raise RuntimeError("API indisponible")
    conn.collect = boom  # type: ignore[method-assign]
    asyncio.run(r.collect_once(conn))

    assert len(r.latest) == n  # les états de sauvegarde précédents sont conservés
    health = r.latest[("supext", "connector:demo")]
    assert health.status == Status.WARNING and "API indisponible" in health.message


def test_veeam_mapping():
    v = build_connector({"id": "veeam", "type": "veeam", "url": "https://v", "username": "u", "password": "p"})
    recent = (utcnow() - timedelta(hours=2)).isoformat()
    old = (utcnow() - timedelta(hours=50)).isoformat()
    assert v._job_result({"id": "1", "name": "AD", "lastResult": "Success", "lastRun": recent}).status == Status.OK
    assert v._job_result({"id": "2", "name": "F", "lastResult": "Failed", "lastRun": recent}).status == Status.CRITICAL
    assert v._job_result({"id": "3", "name": "W", "lastResult": "Warning", "lastRun": recent}).status == Status.WARNING
    stale = v._job_result({"id": "4", "name": "Old", "lastResult": "Success", "lastRun": old})
    assert stale.status == Status.CRITICAL and "50 h" in stale.message
    assert v._job_result({"id": "5", "name": "Off", "status": "Disabled", "lastResult": "Failed"}) is None


def test_registre_connecteurs():
    assert isinstance(build_connector({"id": "d", "type": "demo"}), Connector)


def test_sante_mapping_des_feux():
    from datetime import datetime, timezone
    c = build_connector({"id": "sante", "type": "sante", "url": "https://x", "api_key": "k",
                         "categories": {"internet": "Réseau"}})
    now = datetime(2026, 12, 7, 17, 0, tzinfo=timezone.utc)
    payload = {"feu_global": "rouge", "indicateurs": [
        {"id": "reseau", "libelle": "Réseau (switchs)", "source": "dsihub", "feu": "vert",
         "resume": "197/197 switchs en ligne", "donnees_du": "2026-12-07T16:59:00Z",
         "details": {"switchs_total": 197}},
        {"id": "internet", "libelle": "Accès Internet", "feu": "orange", "resume": "1 sonde dégradée",
         "donnees_du": "2026-12-07T16:58:00Z"},
        {"id": "pare_feu", "libelle": "Pare-feu", "feu": "rouge", "donnees_du": "2026-12-07T16:59:30Z"},
        {"id": "lan", "libelle": "LAN", "feu": "vert", "resume": "4/4", "donnees_du": "2026-12-07T15:00:00Z"},
        {"id": "x", "libelle": "Bizarre", "feu": "violet"},
    ]}
    r = {x.key: x for x in c.parse(payload, now)}
    assert r["indicateur:reseau"].status == Status.OK
    assert r["indicateur:reseau"].category == "Réseau (switchs)"
    assert r["indicateur:reseau"].details == {"feu": "vert", "outil": "dsihub", "switchs_total": 197,
                                              "_compteur": {"ok": 0, "total": 197, "unite": "switchs"}}
    assert r["indicateur:internet"].status == Status.WARNING and r["indicateur:internet"].category == "Réseau"
    assert r["indicateur:pare_feu"].status == Status.CRITICAL
    lan = r["indicateur:lan"]
    assert lan.status == Status.UNKNOWN and "120 min" in lan.message  # données trop anciennes
    assert r["indicateur:x"].status == Status.UNKNOWN


def test_sante_compteur_sondes():
    from supext.core.connectors.sante import _compteur
    assert _compteur({"switchs_total": 197, "switchs_en_ligne": 195}) == {"ok": 195, "total": 197, "unite": "switchs"}
    assert _compteur({"sondes_total": 4, "sondes_en_panne": 1, "sondes_degradees": 1, "sondes_sans_mesure": 0})         == {"ok": 2, "total": 4, "unite": "sondes"}
    assert _compteur({"autre": 1}) is None
    apps = [{"nom": "A", "feu": "vert"}, {"nom": "B", "feu": "rouge"}]
    assert _compteur({"applications_total": 2, "en_ligne": 2, "applications": apps})         == {"ok": 1, "total": 2, "unite": "applications"}
    assert _compteur({"apis_total": 5, "disponibles": 4}) == {"ok": 4, "total": 5, "unite": "API"}


def test_sante_compteur_vue_globale_si():
    from supext.core.connectors.sante import _compteur
    assert _compteur({"total": 140, "en_ligne": 139}, "serveurs") == {"ok": 139, "total": 140, "unite": "serveurs en ligne", "info": True}
    assert _compteur({"total": 693, "en_ligne": 121}, "postes")["ok"] == 121
    assert _compteur({"reussies_24h": 14, "echecs_24h": 23}, "sauvegardes")["total"] == 37
    assert _compteur({"vm_total": 174, "vm_allumees": 155}, "virtualisation")["ok"] == 155
    assert _compteur({"total": 3, "joignables": 2}, "bases_de_donnees") == {"ok": 2, "total": 3, "unite": "bases"}
    assert _compteur({"sla_total": 841, "sla_en_depassement": 637}, "securite")["ok"] == 204
    assert _compteur({"total": 3, "joignables": 2}) is None  # sans id : pas de devinette


def test_sante_base_desactivee_non_comptee():
    """Une base désactivée dans Studio IRS n'est pas comptée injoignable (feu vert, 4/4)."""
    from supext.common.models import Status
    from supext.core.connectors.sante import SanteConnector

    c = SanteConnector({"id": "sante", "url": "http://x", "api_key": "k"})
    [r] = c.parse({"indicateurs": [{
        "id": "bases_de_donnees", "libelle": "Bases de données", "feu": "vert",
        "resume": "4/4 bases joignables · 2 désactivée(s) dans Studio IRS (non surveillée(s))",
        "details": {"total": 4, "joignables": 4, "injoignables": 0, "desactivees": 2, "bases_injoignables": []},
    }]})
    assert r.status == Status.OK
    assert r.details["_compteur"] == {"ok": 4, "total": 4, "unite": "bases"}


def test_sante_compteur_nas():
    from supext.core.connectors.sante import _compteur
    d = {"nas_total": 9, "nas_ok": 5, "nas_a_surveiller": 4, "nas_en_defaut": 0}
    assert _compteur(d, "nas") == {"ok": 5, "total": 9, "unite": "NAS sans anomalie"}


def test_sante_compteur_sauvegardes_veeam():
    from supext.core.connectors.sante import _compteur
    d = {"vm_protegees": 141, "vm_a_jour": 129, "irs_reussies_24h": 14, "irs_echecs_24h": 23}
    assert _compteur(d, "sauvegardes") == {"ok": 129, "total": 141, "unite": "VM sauvegardées dans leur délai"}
    # Ancien format (repli sans inventaire Veeam) toujours compris
    assert _compteur({"reussies_24h": 14, "echecs_24h": 23}, "sauvegardes")["total"] == 37


def test_sante_compteur_hyperviseur():
    from supext.core.connectors.sante import _compteur
    assert _compteur({"noeuds_total": 9, "noeuds_operationnels": 8}, "hyperviseur") == {
        "ok": 8, "total": 9, "unite": "nœuds opérationnels"}


def test_sante_compteurs_nouveaux_kpi():
    from supext.core.connectors.sante import _compteur
    assert _compteur({"certificats_sites": 63, "sites_expires_ou_7j": 1, "sites_moins_30j": 1}, "certificats") == {
        "ok": 61, "total": 63, "unite": "certificats de site valides"}
    assert _compteur({"sources_total": 19, "sources_a_jour": 15}, "fraicheur")["ok"] == 15
    assert _compteur({"comptes_total": 2641, "comptes_actifs": 2274}, "comptes_ad")["info"] is True
