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


def test_dashboard_s_affiche(expert_client):
    client = expert_client
    client.post("/api/v1/ingest", json=payload(Status.CRITICAL), headers=AUTH)
    html = client.get("/").text
    assert "Sauvegarde AD" in html and "Critique" in html and "Incident en cours" in html


def test_dashboard_listes_detaillees(expert_client):
    client = expert_client
    """Listes du backend santé : anomalies en tête, regroupement par groupe, dates en heure de Paris."""
    apis = [{"nom": "Zeta", "groupe": "Applications vibecodées", "feu": "vert", "etat": "ok",
             "derniere_mesure": "2026-07-01T10:00:00Z"},
            {"nom": "Alpha", "groupe": "Applications vibecodées", "feu": "rouge", "etat": "injoignable"},
            {"nom": "APM", "groupe": "API externes du hub", "feu": "vert", "etat": "ok"}]
    p = IngestPayload(core_id="core-test", results=[
        CheckResult(source="sante", key="indicateur:api", name="API du DSIHUB", category="API",
                    status=Status.CRITICAL, message="2/3", details={"apis_total": 3, "apis": apis})])
    client.post("/api/v1/ingest", json=p.model_dump(mode="json"), headers=AUTH)
    html = client.get("/").text
    assert "Applications vibecodées · 2" in html and "API externes du hub · 1" in html
    assert "1 en anomalie" in html
    assert html.index("Alpha") < html.index("Zeta")          # anomalie en tête
    assert ">01/07/2026<" in html                                # mesure d'un autre jour : la date, pas l'heure


def test_liste_motif_long_et_oranges(expert_client):
    """Un motif long passe sous le nom (le nom garde sa largeur) ; des oranges seuls sont « à surveiller »."""
    from datetime import datetime, timezone
    motif = "jamais relevé par Studio IRS, connexion refusée (identifiants à vérifier)"
    nas = [{"nom": "NAS-FTP", "feu": "orange", "etat": motif},
           {"nom": "NAS-OK", "feu": "vert", "etat": "ok",
            "derniere_mesure": datetime.now(timezone.utc).replace(hour=10, minute=0).isoformat()}]
    p = IngestPayload(core_id="core-test", results=[
        CheckResult(source="sante", key="indicateur:nas", name="NAS (stockage)", category="NAS",
                    status=Status.WARNING, message="1/2", details={"nas_total": 2, "nas": nas})])
    expert_client.post("/api/v1/ingest", json=p.model_dump(mode="json"), headers=AUTH)
    html = expert_client.get("/").text
    assert "1 à surveiller" in html and "en anomalie" not in html
    assert f'<div class="r-sub">{motif}' in html and f'<span class="etat">{motif}' not in html
    assert '<span class="etat">OK</span>' in html or '<span class="etat">ok</span>' in html


def _ingere(client, *couples):
    for cat, st in couples:
        p = IngestPayload(core_id="core-test", results=[CheckResult(
            source="x", key=cat, name=cat, category=cat, status=st, message="détail du contrôle")])
        client.post("/api/v1/ingest", json=p.model_dump(mode="json"), headers=AUTH)


def test_vue_simple_sans_mot_de_passe(client):
    """Sans mot de passe : seule la vue simple est servie (un feu et un nom par domaine, les plus graves d'abord)."""
    _ingere(client, ("Réseau", Status.OK), ("Sauvegardes", Status.CRITICAL))
    html = client.get("/").text
    assert 'class="simple v-simple" data-expert="0"' in html
    assert html.index("Sauvegardes") < html.index("Réseau")        # le plus grave en premier
    assert "détail du contrôle" not in html                         # le détail n'est PAS dans la page
    assert 'class="v-expert"' not in html
    assert 'id="mode-btn"' in html and "Mode expert" in html
    assert '<span class="sub">depuis ' in html                       # date du passage au rouge
    assert "class=\"sub\">Critique" not in html                    # plus de libellé d'état


def test_mode_expert_apres_connexion(expert_client):
    _ingere(expert_client, ("Réseau", Status.OK), ("Sauvegardes", Status.CRITICAL))
    html = expert_client.get("/").text
    assert 'data-expert="1"' in html and 'class="v-expert"' in html
    assert "détail du contrôle" in html


def test_bouton_expert_demande_le_mot_de_passe(client):
    """Le bouton mène à la connexion, avec retour vers la vue expert ; l'adresse de retour reste interne."""
    from supext.edge.auth import hash_password
    from fastapi.testclient import TestClient
    from supext.edge.app import create_app

    from .conftest import ADMIN_PASSWORD
    app = create_app(make_settings(admin_password_hash=hash_password(ADMIN_PASSWORD)), run_loop=False)
    with TestClient(app) as c:
        page = c.get("/parametres", params={"next": "/?mode=expert"}).text
        assert "Accès au mode expert" in page and 'name="next" value="/?mode=expert"' in page
        faux = c.post("/parametres/login", data={"password": "faux", "next": "/?mode=expert"}, follow_redirects=False)
        assert faux.headers["location"].startswith("/parametres?err=") and "next=%2F%3Fmode%3Dexpert" in faux.headers["location"]
        ok = c.post("/parametres/login", data={"password": ADMIN_PASSWORD, "next": "/?mode=expert"}, follow_redirects=False)
        assert ok.status_code == 303 and ok.headers["location"] == "/?mode=expert"
        # une adresse extérieure est ignorée
        for mauvais in ("https://pirate.example", "//pirate.example", "/\pirate"):
            r = c.post("/parametres/login", data={"password": ADMIN_PASSWORD, "next": mauvais}, follow_redirects=False)
            assert r.headers["location"] == "/parametres"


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


def test_orange_jamais_un_incident(dispatcher):
    """Même une règle de configuration réglée sur « warning » n'alerte pas sur un orange."""
    from fastapi.testclient import TestClient

    from supext.edge.app import create_app
    settings = make_settings(rules=[{
        "name": "Tout", "match": {"min_status": "warning"},
        "steps": [{"after_minutes": 0, "groups": ["astreinte"], "channels": ["sms"]}],
    }])
    app = create_app(settings, dispatcher=dispatcher, run_loop=False)
    with TestClient(app) as c:
        c.post("/api/v1/ingest", json=payload(Status.WARNING), headers=AUTH)
        cycle(app)
        assert dispatcher.sent == [] and c.get("/api/v1/alerts").json() == []
        c.post("/api/v1/ingest", json=payload(Status.CRITICAL), headers=AUTH)
        cycle(app)
        assert len(dispatcher.sent) == 1


def test_tableau_orange_en_point_d_attention(dispatcher):
    app, c = _admin_client(dispatcher)
    _ingest_indicateurs(c, Status.WARNING)
    page = c.get("/?mode=expert").text
    assert "Points d'attention" in page and "aucun incident" in page
    assert "Incidents en cours" not in page and "Je m'en occupe" not in page
    _ingest_indicateurs(c, Status.WARNING, internet=Status.CRITICAL)
    page = c.get("/?mode=expert").text
    assert "Incidents en cours" in page and "1 incident" in page and "1 point d'attention" in page
    # Points d'attention en fin de page, après le détail des domaines
    assert page.index('id="t-pb"') < page.index('id="t-dom"') < page.index('id="t-att"')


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
    assert not admin_cookie_valid("secret", cookie, 1000 + 8 * 86400)  # expiré (au-delà d'une semaine)
    assert not admin_cookie_valid("secret", "9999999999.abc", 1001)


def test_frizbi_format_mobile():
    from supext.edge.notifiers import frizbi_mobile
    assert frizbi_mobile("+33 6 01 02 03 04") == "0601020304"
    assert frizbi_mobile("0033601020304") == "0601020304"
    assert frizbi_mobile("06.01.02.03.04") == "0601020304"


def test_tuile_affiche_compteur(expert_client):
    client = expert_client
    p = IngestPayload(core_id="core-test", results=[CheckResult(
        source="sante", key="indicateur:reseau", name="Réseau (switchs)", category="Réseau (switchs)",
        status=Status.OK, details={"_compteur": {"ok": 195, "total": 197, "unite": "switchs"},
                                   "sites": [{"site": "École A", "switchs_hors_ligne": 2}]})])
    client.post("/api/v1/ingest", json=p.model_dump(mode="json"), headers=AUTH)
    summary = client.get("/api/v1/summary").json()
    assert summary["categories"][0]["compteurs"] == {"switchs": {"ok": 195, "total": 197, "info": False}}
    html = client.get("/").text
    assert '195<span class="of">/197' in html and "École A" in html and "1 en défaut" not in html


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


# -- Personnes et règles gérées dans l'interface ----------------------------------

def _admin_client(dispatcher):
    from fastapi.testclient import TestClient

    from supext.edge.app import create_app
    from supext.edge.auth import hash_password
    app = create_app(make_settings(rules=[], admin_password_hash=hash_password("x")),
                     dispatcher=dispatcher, run_loop=False)
    c = TestClient(app)
    c.__enter__()
    c.post("/parametres/login", data={"password": "x"})
    return app, c


def _ingest_indicateurs(c, reseau: Status, internet: Status = Status.OK):
    p = IngestPayload(core_id="core-test", results=[
        CheckResult(source="sante", key="indicateur:reseau", name="Réseau (switchs)", category="Réseau",
                    status=reseau, message="190/197 switchs en ligne"),
        CheckResult(source="sante", key="indicateur:internet", name="Accès Internet", category="Internet",
                    status=internet, message="3/3"),
    ])
    c.post("/api/v1/ingest", json=p.model_dump(mode="json"), headers=AUTH)


def _contact_id(app, name):
    from supext.edge.db import AlertContact
    with app.state.sessions() as s:
        return next(x.id for x in s.query(AlertContact) if x.name == name)


def test_personne_ajout_et_numero_invalide(dispatcher):
    app, c = _admin_client(dispatcher)
    r = c.post("/parametres/personnes", data={"name": "Marc", "phone": "06 12 34 56 78"}, follow_redirects=False)
    assert "ok=" in r.headers["location"]
    r = c.post("/parametres/personnes", data={"name": "X", "phone": "abc"}, follow_redirects=False)
    assert "err=" in r.headers["location"]
    page = c.get("/parametres").text
    assert "Marc" in page and "0612345678" in page


def test_regle_sms_sur_indicateur_coche(dispatcher):
    app, c = _admin_client(dispatcher)
    c.post("/parametres/personnes", data={"name": "Marc", "phone": "0612345678"})
    cid = _contact_id(app, "Marc")
    _ingest_indicateurs(c, Status.OK)
    c.post("/parametres/regles/enregistrer", data={
        "name": "Réseau", "active": "true", "checks": ["sante/indicateur:reseau"],
        "contacts": [str(cid)], "min_status": "unknown", "for_minutes": "0", "notify_recovery": "true"})
    assert "Réseau" in c.get("/parametres").text

    cycle(app)
    assert dispatcher.sent == []  # tout est vert

    _ingest_indicateurs(c, Status.OK, internet=Status.CRITICAL)  # indicateur non coché
    cycle(app)
    assert dispatcher.sent == []

    # Un orange n'est pas un incident : pas d'alerte, même si la règle a été demandée à « unknown »
    _ingest_indicateurs(c, Status.WARNING)
    cycle(app)
    assert dispatcher.sent == []

    _ingest_indicateurs(c, Status.CRITICAL)
    cycle(app)
    assert [(n.channel, n.targets) for n in dispatcher.sent] == [("sms", ["0612345678"])]
    assert "Réseau (switchs)" in dispatcher.sent[0].body and dispatcher.sent[0].body.startswith("Supext")

    dispatcher.sent.clear()
    _ingest_indicateurs(c, Status.OK)
    cycle(app)
    assert len(dispatcher.sent) == 1 and "RÉTABLI" in dispatcher.sent[0].body


def test_regle_inactive_et_globale(dispatcher):
    from supext.edge.db import AlertRule
    app, c = _admin_client(dispatcher)
    c.post("/parametres/personnes", data={"name": "Marc", "phone": "0612345678"})
    cid = _contact_id(app, "Marc")
    c.post("/parametres/regles/enregistrer", data={
        "name": "Globale", "all_checks": "true", "contacts": [str(cid)], "min_status": "critical"})  # inactive
    _ingest_indicateurs(c, Status.OK, internet=Status.CRITICAL)
    cycle(app)
    assert dispatcher.sent == []

    with app.state.sessions() as s:
        rid = s.query(AlertRule).one().id
    c.post(f"/parametres/regles/{rid}/activer")
    cycle(app)
    assert [(n.targets, "Accès Internet" in n.body) for n in dispatcher.sent] == [(["0612345678"], True)]


def test_bouton_tester_regle(dispatcher):
    from supext.edge.db import AlertRule
    app, c = _admin_client(dispatcher)
    c.post("/parametres/personnes", data={"name": "Marc", "phone": "0612345678"})
    cid = _contact_id(app, "Marc")
    _ingest_indicateurs(c, Status.CRITICAL)
    c.post("/parametres/regles/enregistrer", data={
        "name": "Réseau", "active": "true", "checks": ["sante/indicateur:reseau"],
        "contacts": [str(cid)], "min_status": "unknown"})
    with app.state.sessions() as s:
        rid = s.query(AlertRule).one().id
    r = c.post(f"/parametres/regles/{rid}/tester", follow_redirects=False)
    assert "ok=" in r.headers["location"]
    assert dispatcher.sent[0].targets == ["0612345678"]
    assert "TEST" in dispatcher.sent[0].body and "Réseau (switchs) (CRITIQUE)" in dispatcher.sent[0].body

    # Supprimer la personne la retire de la règle.
    c.post(f"/parametres/personnes/{cid}/supprimer")
    with app.state.sessions() as s:
        assert s.query(AlertRule).one().contact_ids == []


def test_regle_sans_indicateur_refusee(dispatcher):
    app, c = _admin_client(dispatcher)
    r = c.post("/parametres/regles/enregistrer", data={"name": "Vide", "active": "true"}, follow_redirects=False)
    assert "err=" in r.headers["location"]


def test_formulaire_regle_affiche_indicateurs(dispatcher):
    app, c = _admin_client(dispatcher)
    _ingest_indicateurs(c, Status.OK)
    html = c.get("/parametres/regles/nouvelle").text
    assert "Réseau (switchs)" in html and "Tous les indicateurs" in html


def test_favicon_public_et_version_dans_entete(client):
    r = client.get("/favicon.ico")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
    assert client.get("/favicon.svg").content.startswith(b"<svg")


# -- Petits feux d'accueil -----------------------------------------------------

def _reseau(switchs):
    return IngestPayload(core_id="core-test", results=[CheckResult(
        source="sante", key="indicateur:reseau", name="Réseau (switchs)", category="Réseau (switchs)",
        status=Status.OK, message="x", details={"switchs": switchs})]).model_dump(mode="json")


def _sw(nom, feu="vert", alias=None):
    return {"nom": nom, "alias": alias, "feu": feu, "etat": "en_ligne" if feu == "vert" else "hors_ligne"}


def test_reperes_switch_et_linkt(client):
    client.post("/api/v1/ingest", headers=AUTH, json=_reseau([
        _sw("SW-ROB-1ET-LTA-01"), _sw("SW-GIPC-01", "rouge"), _sw("COEUR", alias={"5_m1": "COEUR - HDV - M1"}),
        _sw("SW-ECOLE-1", "rouge", "ECOLE 1 - LINKT"), _sw("SW-ECOLE-2", "vert", "ECOLE 2 - LinkT")]))
    html = client.get("/").text
    zone = html[html.index('class="reperes"'):html.index("</ul>", html.index('class="reperes"'))]
    assert 'repere s-ok" title="SW-ROB-1ET-LTA-01 : en ligne"' in zone           # Robespierre
    assert 'repere s-critical" title="SW-GIPC-01 : hors ligne"' in zone          # GIPC
    assert 'repere s-ok" title="COEUR : en ligne"' in zone                       # Mairie
    assert 'repere s-warning" title="1/2 switchs linkt en ligne"' in zone        # LinkT : 1 sur 2 (casse ignorée)


def test_reperes_inconnus_sans_liste_de_switchs(client):
    html = client.get("/").text
    assert html.count("repere s-unknown") == 4 and "Liste des switchs indisponible" in html


def test_repere_internet_en_cinquieme(dispatcher):
    app, c = _admin_client(dispatcher)
    _ingest_indicateurs(c, Status.OK, internet=Status.WARNING)
    html = c.get("/").text
    zone = html[html.index('class="reperes"'):html.index("</ul>", html.index('class="reperes"'))]
    assert "--nr: 5" in zone and 'repere s-warning lien" title="3/3"' in zone and "Internet" in zone
    assert 'data-cible="dom-Internet"' in zone
    simple = html[html.index('class="simple v-simple"'):html.index("</section>", html.index('class="simple v-simple"'))]
    assert "dom-Internet" not in simple and "dom-Réseau" in simple


def test_repere_linkt_rouge_si_tous_hors_ligne(client):
    client.post("/api/v1/ingest", headers=AUTH, json=_reseau([_sw("A", "rouge", "X - LINKT"), _sw("B", "rouge", "Y - LINKT")]))
    assert 'repere s-critical" title="0/2 switchs linkt en ligne"' in client.get("/").text


def test_mail_brevo_depuis_env(monkeypatch):
    from supext.edge.settings import BREVO_SMTP_HOST, NotifierSettings
    monkeypatch.setenv("BREVO_SMTP_LOGIN", "login@smtp-brevo.com")
    monkeypatch.setenv("BREVO_SMTP_KEY", "xsmtpsib-test")
    monkeypatch.setenv("SUPEXT_MAIL_FROM", "supervision@example.fr")
    mail = NotifierSettings().email
    assert mail and mail.provider == "brevo" and mail.host == BREVO_SMTP_HOST and mail.port == 587 and mail.starttls
    monkeypatch.delenv("BREVO_SMTP_KEY")
    assert NotifierSettings().email is None  # incomplet : pas de mail


def test_mail_test_envoi_parametres(dispatcher):
    app, c = _admin_client(dispatcher)
    r = c.post("/parametres/mail/test-envoi", data={"destinataire": "pas-une-adresse"}, follow_redirects=False)
    assert "err=" in r.headers["location"]
    r = c.post("/parametres/mail/test-envoi", data={"destinataire": "dsi@example.fr"}, follow_redirects=False)
    assert "ok=" in r.headers["location"] and r.headers["location"].endswith("#mail")
    assert dispatcher.sent[-1].channel == "email" and dispatcher.sent[-1].targets == ["dsi@example.fr"]
    assert 'id="mail"' in c.get("/parametres").text


def test_smtp_envoi_brevo(monkeypatch):
    """Le message part par STARTTLS + login, avec le nom d'expéditeur."""
    import asyncio

    from supext.edge import notifiers
    from supext.edge.rules import Notification
    from supext.edge.settings import EmailSettings, NotifierSettings
    calls = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=30, **kw):
            calls.append(("connect", host, port))
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def starttls(self, context=None):
            calls.append(("starttls",))
        def login(self, u, p):
            calls.append(("login", u))
        def send_message(self, msg):
            calls.append(("send", msg["From"], msg["To"]))

    monkeypatch.setattr(notifiers.smtplib, "SMTP", FakeSMTP)
    conf = EmailSettings(provider="brevo", username="l@smtp-brevo.com", password="k", sender="s@example.fr", sender_name="Supext")
    d = notifiers.Dispatcher(NotifierSettings(email=conf))
    out = asyncio.run(d.send(Notification(channel="email", targets=["a@example.fr"], subject="S", body="B", severity="ok")))
    assert out[0].ok
    assert calls == [("connect", "smtp-relay.brevo.com", 587), ("starttls",), ("login", "l@smtp-brevo.com"),
                     ("send", "Supext <s@example.fr>", "a@example.fr")]
    assert "réussie" in asyncio.run(d.test_email_connection())


def test_depuis_jour_meme_ou_date():
    from datetime import datetime
    from supext.edge.app import _depuis
    now = datetime(2026, 12, 7, 15, 0)
    assert _depuis(datetime(2026, 12, 7, 13, 32), now) == "depuis 14:32"
    assert _depuis(datetime(2026, 12, 5, 9, 5), now) == "depuis 05/12 10:05"


def test_mise_a_jour_depuis_parametres(dispatcher, tmp_path):
    """Le bouton ne fait que déposer data/maj/demande ; systemd lance update.sh."""
    app, c = _admin_client(dispatcher)
    app.state.maj_dir = tmp_path / "maj"
    app.state.maj_unit = tmp_path / "supext-update.path"
    # Unité absente : pas de bouton, refus explicite.
    assert "install-update-unit.sh" in c.get("/parametres").text
    r = c.post("/parametres/maj", follow_redirects=False)
    assert "err=" in r.headers["location"] and not (tmp_path / "maj" / "demande").exists()
    # Unité installée : la demande est déposée, une seconde est refusée tant qu'elle est en cours.
    app.state.maj_unit.write_text("x")
    assert 'action="/parametres/maj"' in c.get("/parametres").text
    r = c.post("/parametres/maj", follow_redirects=False)
    assert "ok=" in r.headers["location"] and r.headers["location"].endswith("#maj")
    assert (tmp_path / "maj" / "demande").exists()
    r = c.post("/parametres/maj", follow_redirects=False)
    assert "err=" in r.headers["location"]
    # Terminée : date et résultat affichés.
    (tmp_path / "maj" / "demande").unlink()
    for nom, val in (("debut", "2026-12-08T09:00:00Z"), ("fin", "2026-12-08T09:01:30Z"), ("code", "0"),
                     ("journal.log", "Already up to date.")):
        (tmp_path / "maj" / nom).write_text(val)
    html = c.get("/parametres").text
    assert "08/12/2026 10:01 : réussie" in html and "Already up to date." in html


def test_mise_a_jour_refusee_sans_mot_de_passe(client, tmp_path):
    client.app.state.maj_dir = tmp_path
    r = client.post("/parametres/maj", follow_redirects=False)
    assert r.headers["location"] == "/parametres" and not (tmp_path / "demande").exists()


def test_journal_des_changements(dispatcher):
    """Mode expert : chaque changement de feu, avec l'état précédent ; refusé sans mot de passe."""
    app, c = _admin_client(dispatcher)
    for st in (Status.OK, Status.CRITICAL, Status.CRITICAL, Status.OK):
        c.post("/api/v1/ingest", json=payload(st), headers=AUTH)
    html = c.get("/journal").text
    assert html.count('class="je"') == 3                      # 3 changements (la mesure identique ne compte pas)
    assert "Premier relevé" in html and 'f-critical">Critique</span> →' in html
    assert 'href="/journal"' in c.get("/").text
    assert c.get("/journal?domaine=Inexistant").text.count('class="je"') == 0


def test_journal_refuse_sans_mot_de_passe(client):
    r = client.get("/journal", follow_redirects=False)
    assert r.status_code == 303 and "/parametres" in r.headers["location"]


def test_mise_a_jour_affiche_version_git(dispatcher):
    app, c = _admin_client(dispatcher)
    app.state.maj_git = lambda local: {"version": "9.9.9", "commit": "abc1234", "date": "2026-12-12T17:00:00Z",
                                       "a_jour": False, "retard": 2,
                                       "nouveautes": ["v9.9.8 : premier ajout", "v9.9.9 : second ajout"]}
    html = c.get("/parametres").text
    assert "Disponible sur GitHub" in html and "9.9.9 (abc1234) du 12/12/2026 à 18:00" in html
    assert "nouvelle version · 2 modifications" in html and "v9.9.9 : second ajout" in html
    app.state.maj_git = lambda local: {"version": "9.9.9", "commit": "abc1234", "date": "2026-12-12T17:00:00Z",
                                       "a_jour": True, "nouveautes": []}
    assert "à jour</span>" in c.get("/parametres").text
    app.state.maj_git = lambda local: {"erreur": "GitHub injoignable (ConnectError)"}
    assert "GitHub injoignable" in c.get("/parametres").text


def test_parcs_et_4h(expert_client):
    tout = {"total": 912, "en_ligne": 125, "hors_ligne": 787, "pct_en_ligne": 13.7, "windows_11": 802, "windows_10": 110}
    parcs = {"choix": [
        {"id": "total", "libelle": "Total", "defaut": False, "metric": "", "kpis": tout},
        {"id": "ville", "libelle": "Ville", "defaut": True, "metric": "ville_en_ligne", "kpis": dict(tout, total=747, en_ligne=104)},
        {"id": "ecoles", "libelle": "Écoles", "defaut": True, "metric": "ecoles_en_ligne", "kpis": dict(tout, total=165, en_ligne=21)}],
        "pct": {"pct_en_ligne": ["en_ligne", "total"]}, "masquer": ["ville_en_ligne", "ecoles_en_ligne"]}
    p = IngestPayload(core_id="core-test", results=[CheckResult(
        source="sante", key="indicateur:postes", name="Postes de travail", category="Postes", status=Status.OK,
        message="125/912", details={**tout, "ville_en_ligne": 104, "ecoles_en_ligne": 21, "_parcs": parcs})])
    expert_client.post("/api/v1/ingest", json=p.model_dump(mode="json"), headers=AUTH)
    html = expert_client.get("/").text
    # Total décoché par défaut, Ville et Écoles cochés ; tuiles repérées pour suivre le parc choisi
    assert 'class="parc-cb" value="total" >' in html
    assert 'class="parc-cb" value="ville" checked>' in html and 'class="parc-cb" value="ecoles" checked>' in html
    assert 'data-k="en_ligne"' in html and 'data-k="ville_en_ligne"' not in html   # séries de parc masquées des tuiles
    assert 'data-range="4h"' in html and "&#34;pct_en_ligne&#34;" in html
    r = expert_client.get("/api/v1/kpi/history", params={"source": "sante", "key": "indicateur:postes",
                                                         "metric": "ecoles_en_ligne", "range": "4h"}).json()
    assert r["points"] and r["points"][-1]["v"] == 21


def test_pourquoi_et_session_d_une_semaine(expert_client):
    from supext.edge.auth import ADMIN_SESSION_SECONDS
    assert ADMIN_SESSION_SECONDS == 7 * 86400
    p = IngestPayload(core_id="core-test", results=[
        CheckResult(source="sante", key="indicateur:postes", name="Postes de travail", category="Postes", status=Status.WARNING,
                    message="125/912", details={"_pourquoi": ["110 poste(s) encore sous Windows 10"]}),
        CheckResult(source="sante", key="indicateur:nas", name="NAS", category="NAS", status=Status.WARNING,
                    message="1/2", details={"nas": [{"nom": "NAS-FTP", "feu": "orange", "etat": "jamais relevé"},
                                                    {"nom": "NAS-OK", "feu": "vert"}]})])
    expert_client.post("/api/v1/ingest", json=p.model_dump(mode="json"), headers=AUTH)
    html = expert_client.get("/").text
    assert "Pourquoi cet avertissement" in html and "110 poste(s) encore sous Windows 10" in html
    assert "<li>NAS-FTP : jamais relevé</li>" in html and "<li>NAS-OK" not in html   # repli : éléments en anomalie


def test_noeuds_hyperviseur_lisibles(expert_client):
    noeuds = [{"nom": "vxrail01", "modele": "VxRail S670", "feu": "vert", "etat": "normal", "cpu_pct": 59.9, "ram_pct": 57.2,
               "cpu_coeurs": 16, "cpu_ghz": 46.3, "ram_utilisee_go": 293, "ram_go": 511, "vm": 18}]
    p = IngestPayload(core_id="core-test", results=[CheckResult(
        source="sante", key="indicateur:hyperviseur", name="Hyperviseur", category="Hyperviseur", status=Status.OK,
        message="9/9", details={"noeuds_total": 1, "noeuds": noeuds})])
    expert_client.post("/api/v1/ingest", json=p.model_dump(mode="json"), headers=AUTH)
    html = expert_client.get("/").text
    assert "CPU 60 % · RAM 57 % (293/511 Go) · 16 cœurs · 46.3 GHz · 18 VM allumées" in html


def test_listes_nominatives_reservees_au_mode_expert(client):
    p = IngestPayload(core_id="core-test", results=[CheckResult(
        source="sante", key="indicateur:comptes_ad", name="Comptes AD", category="Comptes Active Directory", status=Status.WARNING,
        message="x", details={"comptes_total": 3, "privilegies_inactifs_liste": [{"nom": "adm-x", "derniere_connexion": "jamais", "feu": "orange"}]})])
    client.post("/api/v1/ingest", json=p.model_dump(mode="json"), headers=AUTH)
    d = next(c for c in client.get("/api/v1/checks").json() if c["key"] == "indicateur:comptes_ad")["details"]
    assert "privilegies_inactifs_liste" not in d and d["comptes_total"] == 3


def _postes_nuit(c, pct, ouvre=False):
    p = IngestPayload(core_id="core-test", results=[CheckResult(
        source="sante", key="indicateur:postes_nuit", name="Postes allumés hors horaires", category="Postes allumés hors horaires",
        status=Status.OK, message="x", details={"heures_ouvrees": ouvre, "postes_allumes": 120, "parc_total": 1000, "pct_parc": pct})])
    c.post("/api/v1/ingest", json=p.model_dump(mode="json"), headers=AUTH)
    return next(x for x in c.get("/api/v1/checks").json() if x["key"] == "indicateur:postes_nuit")


def test_seuils_postes_nuit_par_defaut_et_admin(expert_client):
    assert _postes_nuit(expert_client, 9.9)["status"] == "ok"
    assert _postes_nuit(expert_client, 12)["status"] == "warning"
    assert _postes_nuit(expert_client, 25)["status"] == "critical"
    assert _postes_nuit(expert_client, 25, ouvre=True)["status"] == "ok"
    assert 'name="postes_nuit_orange_pct"' in expert_client.get("/parametres").text
    r = expert_client.post("/parametres/seuils/enregistrer", data={"postes_nuit_orange_pct": "30", "postes_nuit_rouge_pct": "40"})
    assert r.status_code in (200, 303)
    etat = next(x for x in expert_client.get("/api/v1/checks").json() if x["key"] == "indicateur:postes_nuit")
    assert etat["status"] == "ok" and etat["details"]["seuils_pct"] == {"orange": 30.0, "rouge": 40.0}   # 25 % < 30 % : recalculé
    assert _postes_nuit(expert_client, 35)["status"] == "warning"
    bad = expert_client.post("/parametres/seuils/enregistrer", data={"postes_nuit_orange_pct": "50", "postes_nuit_rouge_pct": "40"}, follow_redirects=False)
    assert "rouge" in bad.headers.get("location", "")


def test_indicateur_fraicheur_retire(client):
    p = IngestPayload(core_id="core-test", results=[CheckResult(
        source="sante", key="indicateur:fraicheur", name="Fraîcheur des sources", category="Fraîcheur des sources",
        status=Status.WARNING, message="x", details={"sources_total": 2})])
    client.post("/api/v1/ingest", json=p.model_dump(mode="json"), headers=AUTH)
    assert all(c["key"] != "indicateur:fraicheur" for c in client.get("/api/v1/checks").json())


def test_postes_hors_horaires_bouton_attributaires(expert_client):
    postes = [{"nom": "PO1", "groupe": "Ville", "usager": "DUPONT JEAN", "lieu": "Mairie"},
              {"nom": "IAE01", "groupe": "Écoles", "usager": "sans usager GLPI", "lieu": "École Einstein"}]
    p = IngestPayload(core_id="core-test", results=[CheckResult(
        source="sante", key="indicateur:postes_nuit", name="Postes allumés hors horaires", category="Postes allumés hors horaires",
        status=Status.OK, message="x", details={"heures_ouvrees": False, "postes_allumes": 2, "parc_total": 100, "pct_parc": 2,
                                                 "postes_allumes_liste": postes})])
    expert_client.post("/api/v1/ingest", json=p.model_dump(mode="json"), headers=AUTH)
    html = expert_client.get("/").text
    assert "Voir les 2 postes allumés et leurs attributaires" in html
    assert "DUPONT JEAN · Mairie" in html and "Écoles · 1" in html


def test_export_csv_postes_hors_horaires(expert_client, client):
    postes = [{"nom": "PO1", "groupe": "Ville", "usager": "DUPONT JEAN", "lieu": "Mairie", "email": "jdupont@example.fr"}]
    p = IngestPayload(core_id="core-test", results=[CheckResult(
        source="sante", key="indicateur:postes_nuit", name="Postes allumés hors horaires", category="Postes allumés hors horaires",
        status=Status.OK, message="x", details={"heures_ouvrees": False, "postes_allumes": 1, "parc_total": 100, "pct_parc": 1,
                                                 "postes_allumes_liste": postes})])
    expert_client.post("/api/v1/ingest", json=p.model_dump(mode="json"), headers=AUTH)
    assert "Exporter en CSV (Excel)" in expert_client.get("/").text
    r = expert_client.get("/export/liste.csv", params={"source": "sante", "key": "indicateur:postes_nuit", "liste": "postes_allumes_liste"})
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    lignes = r.content.decode("utf-8-sig").splitlines()
    assert lignes[0] == "Nom;Parc;Usager;Lieu;Adresse mail" and lignes[1] == "PO1;Ville;DUPONT JEAN;Mairie;jdupont@example.fr"
    assert client.get("/export/liste.csv", params={"source": "sante", "key": "indicateur:postes_nuit", "liste": "postes_allumes_liste"}).status_code == 403


def test_application_installable(client):
    """PWA : manifeste, icônes et service worker publics ; le service worker ne garde jamais la page en cache."""
    m = client.get("/manifest.webmanifest")
    assert m.status_code == 200 and m.headers["content-type"].startswith("application/manifest+json")
    j = m.json()
    assert j["display"] == "standalone" and j["start_url"] == "/" and j["theme_color"]
    assert any(i.get("purpose") == "maskable" for i in j["icons"])
    for i in j["icons"]:
        assert client.get(i["src"]).status_code == 200
    sw = client.get("/sw.js")
    assert sw.status_code == 200 and "javascript" in sw.headers["content-type"]
    assert "__VERSION__" not in sw.text and "caches.open(CACHE).then((k) => k.put('/'" not in sw.text
    assert client.get("/static/inexistant.png").status_code == 404
    html = client.get("/").text
    assert 'rel="manifest" href="/manifest.webmanifest"' in html and 'id="theme-btn"' in html


def test_raison_publique_sans_noms(client):
    """Vue simple : la raison d'une alerte s'affiche sans les noms qui suivent « : » ni le message du contrôle."""
    p = IngestPayload(core_id="core-test", results=[
        CheckResult(source="sante", key="indicateur:comptes_ad", name="Comptes Active Directory", category="Comptes Active Directory",
                    status=Status.WARNING, message="message secret",
                    details={"_pourquoi": ["3 compte(s) à privilèges inutilisé(s) depuis plus de 90 jours : adm-secret (jamais)"]}),
        CheckResult(source="sante", key="indicateur:nas", name="NAS", category="NAS", status=Status.WARNING, message="m",
                    details={"nas": [{"nom": "NAS-CACHE", "feu": "orange"}, {"nom": "NAS-OK", "feu": "vert"}]}),
        CheckResult(source="sante", key="indicateur:postes", name="Postes", category="Postes", status=Status.WARNING, message="m",
                    details={"_pourquoi": ["110 poste(s) sous Windows 10 (ville : 21, écoles : 89)"]})])
    client.post("/api/v1/ingest", json=p.model_dump(mode="json"), headers=AUTH)
    html = client.get("/").text
    assert "3 compte(s) à privilèges inutilisé(s) depuis plus de 90 jours</li>" in html
    assert "adm-secret" not in html and "message secret" not in html and "NAS-CACHE" not in html
    assert "1</span> à surveiller" in html
    assert "110 poste(s) sous Windows 10</li>" in html
    assert 'onclick="voirRaison(this)"' in html and "En savoir plus en mode expert" in html
