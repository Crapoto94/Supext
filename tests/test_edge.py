from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

from supext.common.models import CheckResult, IngestPayload, Status
from supext.edge.app import run_cycle
from supext.edge.db import naive_utc
from supext.edge.settings import EdgeSettings

from .conftest import TOKEN, make_settings

AUTH = {"Authorization": f"Bearer {TOKEN}"}


def payload(status: Status, category: str = "Sauvegardes") -> dict:
    p = IngestPayload(core_id="core-test", results=[
        CheckResult(source="veeam", key="job:ad", name="Sauvegarde AD", category=category,
                    status=status, message="test", details={"depot": "NAS1"}),
    ])
    return p.model_dump(mode="json")


# -- Ingestion ----------------------------------------------------------------

def test_ingest_refuse_sans_jeton(client):
    assert client.post("/api/v1/ingest", json=payload(Status.OK)).status_code == 401
    assert client.post("/api/v1/ingest", json=payload(Status.OK),
                       headers={"Authorization": "Bearer faux"}).status_code == 401


def test_ingest_refuse_mauvais_core(client):
    p = payload(Status.OK)
    p["core_id"] = "autre-core"
    assert client.post("/api/v1/ingest", json=p, headers=AUTH).status_code == 403


def test_ingest_et_historique(client):
    assert client.post("/api/v1/ingest", json=payload(Status.OK), headers=AUTH).json() == {"received": 1}
    client.post("/api/v1/ingest", json=payload(Status.OK), headers=AUTH)
    client.post("/api/v1/ingest", json=payload(Status.CRITICAL), headers=AUTH)

    checks = client.get("/api/v1/checks").json()
    assert checks[0]["status"] == "critical" and checks[0]["details"] == {"depot": "NAS1"}
    # Une ligne d'historique par changement d'état, pas par réception.
    hist = client.get("/api/v1/history", params={"source": "veeam", "key": "job:ad"}).json()
    assert [h["status"] for h in hist] == ["critical", "ok"]

    summary = client.get("/api/v1/summary").json()
    assert summary["status"] == "critical"
    assert summary["categories"][0]["counts"]["critical"] == 1


def test_dashboard_s_affiche(client):
    client.post("/api/v1/ingest", json=payload(Status.CRITICAL), headers=AUTH)
    html = client.get("/").text
    assert "Sauvegarde AD" in html and "CRITIQUE" in html


# -- Règles et escalade --------------------------------------------------------

def cycle(app, minutes_later: float = 0) -> None:
    asyncio.run(run_cycle(app, naive_utc() + timedelta(minutes=minutes_later)))


def test_alerte_escalade_et_retablissement(app, client, dispatcher):
    client.post("/api/v1/ingest", json=payload(Status.CRITICAL), headers=AUTH)

    cycle(app)
    assert {(n.channel, tuple(n.targets)) for n in dispatcher.sent} == {
        ("email", ("a@example.fr",)), ("teams", ("https://teams.example/hook",))}

    dispatcher.sent.clear()
    cycle(app, 10)
    assert dispatcher.sent == []  # rien de neuf avant l'escalade

    cycle(app, 31)
    assert [(n.channel, n.targets) for n in dispatcher.sent] == [("email", ["d@example.fr"])]
    assert "ESCALADE" in dispatcher.sent[0].subject

    dispatcher.sent.clear()
    client.post("/api/v1/ingest", json=payload(Status.OK), headers=AUTH)
    cycle(app, 32)
    # Rétablissement envoyé à tous ceux déjà prévenus, sur leurs canaux.
    targets = sorted(t for n in dispatcher.sent for t in n.targets)
    assert targets == ["a@example.fr", "d@example.fr", "https://teams.example/hook"]
    assert all("RÉTABLI" in n.subject for n in dispatcher.sent)
    assert client.get("/api/v1/alerts").json() == []
    assert len(client.get("/api/v1/notifications").json()) == 6


def test_acquittement_stoppe_escalade(app, client, dispatcher):
    client.post("/api/v1/ingest", json=payload(Status.CRITICAL), headers=AUTH)
    cycle(app)
    assert client.post("/api/v1/ack", json={"source": "veeam", "key": "job:ad", "comment": "je regarde"}).json() \
        == {"acknowledged": True}
    dispatcher.sent.clear()
    cycle(app, 60)
    assert dispatcher.sent == []


def test_regle_hors_perimetre(app, client, dispatcher):
    client.post("/api/v1/ingest", json=payload(Status.CRITICAL, category="Réseau"), headers=AUTH)
    client.post("/api/v1/ingest", json=payload(Status.WARNING), headers=AUTH)
    cycle(app)
    assert dispatcher.sent == []


def test_for_minutes_evite_faux_positifs(dispatcher):
    from fastapi.testclient import TestClient

    from supext.edge.app import create_app
    settings = make_settings()
    settings.rules[0].for_minutes = 5
    app = create_app(settings, dispatcher=dispatcher, run_loop=False)
    with TestClient(app) as c:
        c.post("/api/v1/ingest", json=payload(Status.CRITICAL), headers=AUTH)
        cycle(app, 1)
        assert dispatcher.sent == []
        cycle(app, 6)
        assert len(dispatcher.sent) == 2


# -- Surveillance du Core ------------------------------------------------------

def test_core_silencieux_alerte(dispatcher):
    from fastapi.testclient import TestClient

    from supext.edge.app import create_app
    settings = make_settings(rules=[{
        "name": "Core injoignable",
        "match": {"source": "supext", "key": "core:*", "min_status": "critical"},
        "steps": [{"after_minutes": 0, "groups": ["astreinte"], "channels": ["sms"]}],
    }])
    app = create_app(settings, dispatcher=dispatcher, run_loop=False)
    with TestClient(app) as c:
        c.post("/api/v1/ingest", json=payload(Status.OK), headers=AUTH)
        cycle(app, 1)
        assert dispatcher.sent == []
        cycle(app, 10)  # 10 min de silence > 300 s
        assert [(n.channel, n.targets) for n in dispatcher.sent] == [("sms", ["+33600000000"])]
        # Le dernier état connu reste consultable.
        assert any(ch["key"] == "job:ad" for ch in c.get("/api/v1/checks").json())


# -- Configuration -------------------------------------------------------------

def test_config_groupe_inconnu_refusee():
    with pytest.raises(ValueError, match="groupe inconnu"):
        make_settings(rules=[{"name": "x", "steps": [{"groups": ["nexistepas"], "channels": ["email"]}]}])


def test_ui_users_protege_interface(dispatcher):
    from fastapi.testclient import TestClient

    from supext.edge.app import create_app
    from supext.edge.auth import hash_password
    app = create_app(make_settings(ui_users={"marc": hash_password("secret")}), dispatcher=dispatcher, run_loop=False)
    with TestClient(app) as c:
        assert c.get("/").status_code == 401
        assert c.get("/", auth=("marc", "mauvais")).status_code == 401
        assert c.get("/", auth=("marc", "secret")).status_code == 200
        assert c.get("/healthz").status_code == 200


def test_exemple_de_config_valide(monkeypatch):
    from supext.common.config import load_yaml
    monkeypatch.setenv("SUPEXT_INGEST_TOKEN", "x")
    EdgeSettings.model_validate(load_yaml("config/edge.example.yaml"))


# -- Module Paramètres -----------------------------------------------------------

def _admin_app(dispatcher):
    from fastapi.testclient import TestClient

    from supext.edge.app import create_app
    from supext.edge.auth import hash_password
    app = create_app(make_settings(admin_password_hash=hash_password("mot-de-passe-de-test")),
                     dispatcher=dispatcher, run_loop=False)
    return TestClient(app)


def test_parametres_proteges_par_mot_de_passe(dispatcher):
    with _admin_app(dispatcher) as c:
        assert "Mot de passe" in c.get("/parametres").text
        r = c.post("/parametres/login", data={"password": "faux"}, follow_redirects=False)
        assert "err=" in r.headers["location"]
        # Sans session, aucun envoi possible.
        c.post("/parametres/sms/test-envoi", data={"mobile": "0601020304"})
        assert dispatcher.sent == []

        c.post("/parametres/login", data={"password": "mot-de-passe-de-test"})
        page = c.get("/parametres").text
        assert "Envoyer un SMS de test" in page and "Règles d'alerte" in page

        r = c.post("/parametres/sms/test-envoi", data={"mobile": "06 01 02 03 04", "message": "coucou"},
                   follow_redirects=False)
        assert "ok=" in r.headers["location"]
        assert [(n.channel, n.targets, n.body) for n in dispatcher.sent] == [("sms", ["06 01 02 03 04"], "coucou")]

        c.post("/parametres/logout")
        assert "Mot de passe" in c.get("/parametres").text


def test_cookie_admin_falsifie_refuse():
    from supext.edge.auth import admin_cookie_valid, make_admin_cookie
    cookie = make_admin_cookie("secret", 1000)
    assert admin_cookie_valid("secret", cookie, 1001)
    assert not admin_cookie_valid("autre", cookie, 1001)
    assert not admin_cookie_valid("secret", cookie, 1000 + 7200)  # expiré
    assert not admin_cookie_valid("secret", "9999999999.abc", 1001)


def test_frizbi_format_mobile():
    from supext.edge.notifiers import frizbi_mobile
    assert frizbi_mobile("+33 6 01 02 03 04") == "0601020304"
    assert frizbi_mobile("0033601020304") == "0601020304"
    assert frizbi_mobile("06.01.02.03.04") == "0601020304"


def test_tuile_affiche_compteur(client):
    p = IngestPayload(core_id="core-test", results=[CheckResult(
        source="sante", key="indicateur:reseau", name="Réseau (switchs)", category="Réseau (switchs)",
        status=Status.OK, details={"_compteur": {"ok": 195, "total": 197, "unite": "switchs"},
                                   "sites": [{"site": "École A", "switchs_hors_ligne": 2}]})])
    client.post("/api/v1/ingest", json=p.model_dump(mode="json"), headers=AUTH)
    summary = client.get("/api/v1/summary").json()
    assert summary["categories"][0]["compteurs"] == {"switchs": {"ok": 195, "total": 197}}
    html = client.get("/").text
    assert "195/197" in html and "École A" in html and "heure de Paris" in html


def test_jeton_vide_refuse(dispatcher):
    from fastapi.testclient import TestClient

    from supext.edge.app import create_app
    app = create_app(make_settings(ingest_tokens={"core-test": ""}), dispatcher=dispatcher, run_loop=False)
    with TestClient(app) as c:
        assert c.post("/api/v1/ingest", json=payload(Status.OK), headers={"Authorization": "Bearer "}).status_code == 401


def test_version_affichee(client):
    from supext import __version__
    assert client.get("/healthz").json()["version"].startswith(__version__)
    html = client.get("/").text
    assert f"v{__version__}" in html
