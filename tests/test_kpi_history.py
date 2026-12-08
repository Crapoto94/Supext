from __future__ import annotations

from supext.common.models import Status
from supext.edge.kpi_history import LEVELS, MAX_SERIES, KpiHistory, samples

from .test_edge import AUTH, payload

T0 = 1_800_000_000  # instant fixe


def test_samples_compteur_et_chiffres_du_detail():
    s = samples({"_compteur": {"ok": 8, "total": 10, "unite": "x"}, "backlog": 5, "feu": "vert", "oui": True}, None)
    assert ("", 8.0, 10.0) in s and ("backlog", 5.0, None) in s
    assert all(m != "oui" and m != "feu" for m, _, _ in s)


def test_fusion_dans_un_meme_seau():
    h = KpiHistory(":memory:")
    for i, (sev, v) in enumerate([(0, 10), (2, 4), (0, 7)]):
        h.record("sante", "k", sev, {"backlog": v}, None, now=T0 + i * 30)
    (p,) = h.history("sante", "k", "backlog", "24h", now=T0 + 100)
    assert p["sev"] == 2 and p["min"] == 4 and p["max"] == 10 and p["v"] == 7


def test_taille_fixe_tampon_circulaire():
    h = KpiHistory(":memory:")
    # 3 ans de mesures toutes les 10 minutes : bien au-delà de la capacité de chaque niveau.
    for i in range(0, 3 * 365 * 144, 3):
        h.record("sante", "k", 0, {}, float(i), now=T0 + i * 600)
    cap = sum(c for _, _, c in LEVELS)
    assert h.stats()["points"] <= cap  # une seule série
    last = T0 + (3 * 365 * 144 - 3) * 600
    jour = h.history("sante", "k", "", "24h", now=last)
    an = h.history("sante", "k", "", "1an", now=last)
    assert jour and an and len(an) <= 400
    assert an[-1]["v"] == jour[-1]["v"]


def test_plafond_de_series():
    h = KpiHistory(":memory:", max_series=3)
    for i in range(10):
        h.record("sante", f"k{i}", 0, {}, 1.0, now=T0)
    assert h.stats()["series"] == 3
    assert MAX_SERIES >= 100


def test_ingest_alimente_l_historique_et_routes(client, app):
    client.post("/api/v1/ingest", json=payload(Status.OK), headers=AUTH)
    client.post("/api/v1/ingest", json=payload(Status.CRITICAL), headers=AUTH)
    src, key = "test", "sauvegarde"
    # La clé réelle vient du jeu de test : on la lit dans l'état courant.
    st = client.get("/api/v1/checks").json()[0]
    m = client.get("/api/v1/kpi/metrics", params={"source": st["source"], "key": st["key"]}).json()
    assert m and m[0]["metric"] == ""
    # Un chiffre du détail devient une courbe, avec son libellé lisible.
    p = payload(Status.OK)
    p["results"][0]["details"] = {"backlog": 12, "majeurs": 1}
    client.post("/api/v1/ingest", json=p, headers=AUTH)
    m = client.get("/api/v1/kpi/metrics", params={"source": st["source"], "key": st["key"]}).json()
    assert [x["metric"] for x in m] == ["", "backlog", "majeurs"] and m[1]["label"] == "Backlog"
    r = client.get("/api/v1/kpi/history", params={"source": st["source"], "key": st["key"], "range": "24h"}).json()
    assert r["points"] and r["points"][-1]["sev"] == Status.CRITICAL.severity
    assert client.get("/api/v1/kpi/history", params={"source": src, "key": key, "range": "x"}).status_code == 400


def test_fichier_dans_le_dossier_de_la_base(tmp_path):
    from supext.edge.app import _history_path
    from .conftest import make_settings
    s = make_settings(database=f"sqlite:///{tmp_path.as_posix()}/supext.db")
    assert _history_path(s).replace("\\", "/") == f"{tmp_path.as_posix()}/kpi_history.db"


def test_derniers_tickets_dans_l_ordre_recu(expert_client):
    p = payload(Status.OK)
    p["results"][0]["details"] = {"derniers_tickets": [
        {"titre": "Premier", "demandeur": "A B", "ouvert_le": "2026-12-08T09:00:00Z", "etat": "Nouveau", "feu": "orange"},
        {"titre": "Second", "demandeur": "C D", "ouvert_le": "2026-12-07T09:00:00Z", "etat": "Résolu", "feu": "vert"},
        {"titre": "Troisième", "demandeur": "E F", "ouvert_le": "2026-12-06T09:00:00Z", "etat": "Nouveau", "feu": "orange"}]}
    expert_client.post("/api/v1/ingest", json=p, headers=AUTH)
    html = expert_client.get("/").text
    assert "10 derniers tickets" in html and "Demandé par A B" in html
    assert html.index("Premier") < html.index("Second") < html.index("Troisième")
    assert "en anomalie" not in html.split("10 derniers tickets")[1].split("</summary>")[0]
