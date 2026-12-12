"""Faux positifs déclarés à la main dans Supext (la source n'est jamais modifiée)."""

from __future__ import annotations

from supext.common.models import CheckResult, IngestPayload, Status

from .conftest import TOKEN

AUTH = {"Authorization": f"Bearer {TOKEN}"}


def _securite(client, incidents, alertes_orange=True):
    d = {"incidents_critiques": len(incidents),
         "incidents_critiques_liste": [{"ref": r, "nom": n, "feu": "rouge"} for r, n in incidents],
         "vulnerabilites_critiques_top": [{"nom": "CVE-1", "feu": "rouge"}],
         "_surcharge": {"feu_base": "orange" if alertes_orange else "vert", "listes": ["incidents_critiques_liste"]}}
    p = IngestPayload(core_id="core-test", results=[CheckResult(
        source="sante", key="indicateur:securite", name="Sécurité", category="Sécurité",
        status=Status.CRITICAL if incidents else Status.WARNING, message=f"{len(incidents)} incident(s)", details=d)])
    client.post("/api/v1/ingest", json=p.model_dump(mode="json"), headers=AUTH)


def _etat(client):
    return next(c for c in client.get("/api/v1/checks").json() if c["key"] == "indicateur:securite")


def _declarer(client, ref="i-1", nom="Campagne d'attaque IPL20", motif="Préparation du poste par le technicien"):
    return client.post("/ui/faux-positif", data={"source": "sante", "key": "indicateur:securite",
                                                 "liste": "incidents_critiques_liste", "ref": ref, "nom": nom, "motif": motif},
                       follow_redirects=False)


def test_faux_positif_cycle_complet(expert_client):
    c = expert_client
    _securite(c, [("i-1", "Campagne d'attaque IPL20")])
    assert _etat(c)["status"] == "critical"
    page = c.get("/").text
    assert "Faux positif ?" in page            # proposé sur l'incident…
    assert page.count("Faux positif ?") == 1   # …mais pas sur les vulnérabilités, qui ne pilotent pas le feu

    assert _declarer(c).status_code == 303
    e = _etat(c)
    assert e["status"] == "warning"           # retombe sur le feu de base (alertes critiques)
    assert "1 faux positif déclaré dans Supext" in e["message"]
    page = c.get("/").text
    assert "Faux positifs déclarés à la main" in page and "Préparation du poste par le technicien" in page
    assert "1 faux positif déclaré à la main" in page   # rappel dans l'en-tête

    # Un nouveau relevé de la source garde la surcharge.
    _securite(c, [("i-1", "Campagne d'attaque IPL20")])
    assert _etat(c)["status"] == "warning"
    # Un second incident, lui, n'est pas couvert.
    _securite(c, [("i-1", "Campagne d'attaque IPL20"), ("i-2", "Autre")])
    assert _etat(c)["status"] == "critical"

    # Retrait : l'état reçu revient.
    from supext.edge.db import Surcharge
    with c.app.state.sessions() as s:
        sid = s.query(Surcharge).one().id
    c.post(f"/ui/faux-positif/{sid}/retirer", follow_redirects=False)
    assert _etat(c)["status"] == "critical" and "faux positif" not in _etat(c)["message"]
    assert "Faux positifs déclarés à la main" not in c.get("/").text


def test_faux_positif_sans_motif_ou_sans_droit(client, expert_client):
    _securite(expert_client, [("i-1", "X")])
    _declarer(expert_client, motif="   ")
    assert _etat(expert_client)["status"] == "critical"     # motif obligatoire
    # Sans le mot de passe des Paramètres : refusé.
    _securite(client, [("i-1", "X")])
    r = _declarer(client)
    assert r.status_code == 303 and r.headers["location"].startswith("/parametres")
    assert _etat(client)["status"] == "critical"


def test_surcharge_n_aggrave_jamais(expert_client):
    """feu_base plus grave que l'état reçu : l'état reçu est conservé."""
    c = expert_client
    p = IngestPayload(core_id="core-test", results=[CheckResult(
        source="sante", key="indicateur:securite", name="Sécurité", category="Sécurité", status=Status.WARNING,
        message="m", details={"incidents_critiques_liste": [{"ref": "i-1", "nom": "X", "feu": "orange"}],
                              "_surcharge": {"feu_base": "rouge", "listes": ["incidents_critiques_liste"]}})])
    c.post("/api/v1/ingest", json=p.model_dump(mode="json"), headers=AUTH)
    _declarer(c, nom="X")
    assert _etat(c)["status"] == "warning"


def test_violet_tant_que_la_source_signale(expert_client):
    c = expert_client
    _securite(c, [("i-1", "Campagne d'attaque IPL20")])
    assert 'class="srow s-surch"' not in c.get("/").text
    _declarer(c)
    page = c.get("/").text
    assert 'class="srow s-surch"' in page and "Faux positif déclaré · Avertissement" in page
    assert 'dot d-surch' in page
    # Studio IRS éteint l'incident de lui-même : plus de violet, la surcharge est signalée à retirer.
    _securite(c, [])
    page = c.get("/").text
    assert 'class="srow s-surch"' not in page and "Faux positifs déclarés à la main" in page
