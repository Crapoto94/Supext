"""Application FastAPI de l'Edge : API, tableau de bord, boucle d'évaluation des alertes."""

from __future__ import annotations

import asyncio
import json
import contextlib
import logging
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from supext import __version__, build_info
from supext.common.models import IngestPayload, Status

from .auth import core_for_token, current_user
from .db import Alert, CheckHistory, CheckState, CoreHeartbeat, NotificationLog, Surcharge, make_engine, make_sessionmaker, naive_utc
from .ingest import apply_payload, check_heartbeats, purge_stale, reappliquer
from .surcharges import est_surcharge, listes_surchargeables
from .kpi_history import RANGES, KpiHistory
from .notifiers import Dispatcher
from .rules import STATUS_FR, evaluate
from .settings import EdgeSettings
from .reperes import calcul as calcul_reperes
from .timefmt import paris, to_paris
from .ui_rules import effective_settings

log = logging.getLogger("supext.edge")
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
templates.env.filters["paris"] = paris
templates.env.globals["version"] = build_info
FAVICON = (Path(__file__).parent / "templates" / "favicon.svg").read_bytes()
# Fichiers statiques de l'application installable (icônes PNG), chargés une fois.
_STATIC_DIR = Path(__file__).parent / "static"
STATIC = {f.name: (f.read_bytes(), "image/png") for f in _STATIC_DIR.glob("*.png")} if _STATIC_DIR.is_dir() else {}
MANIFEST = {
    "name": "Supext – État du SI", "short_name": "Supext", "lang": "fr", "dir": "ltr",
    "description": "Supervision du système d'information de la ville, accessible hors du SI.",
    "start_url": "/", "scope": "/", "id": "/", "display": "standalone", "orientation": "portrait",
    "background_color": "#0f1115", "theme_color": "#14233a",
    "icons": [
        {"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
        {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
        {"src": "/static/icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        {"src": "/favicon.svg", "sizes": "any", "type": "image/svg+xml"},
    ],
}
# Service worker : toujours le réseau (l'état du SI doit être frais) ; aucune page n'est gardée en cache
# (elle peut contenir le détail expert), seulement les icônes. Sans réseau : une page « injoignable ».
SW_JS = """const CACHE = 'supext-__VERSION__';
const COQUE = ['/static/icon-192.png', '/favicon.svg', '/manifest.webmanifest'];
const HORS_LIGNE = '<!DOCTYPE html><html lang="fr"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
  + '<meta name="color-scheme" content="light dark"><title>Supext</title><body style="font:16px/1.5 system-ui,sans-serif;display:grid;place-items:center;min-height:90vh;text-align:center;padding:24px">'
  + '<div><img src="/favicon.svg" width="56" height="56" alt=""><h1 style="font-size:20px">Supext est injoignable</h1>'
  + '<p>Pas de réseau pour l’instant. La page se recharge dès que la connexion revient.</p></div>'
  + '<script>addEventListener("online", () => location.reload()); setInterval(() => location.reload(), 30000);<\/script></body></html>';
self.addEventListener('install', (e) => { e.waitUntil(caches.open(CACHE).then((c) => c.addAll(COQUE)).then(() => self.skipWaiting())); });
self.addEventListener('activate', (e) => { e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== CACHE).map((k) => caches.delete(k)))).then(() => self.clients.claim())); });
self.addEventListener('fetch', (e) => {
  const r = e.request, u = new URL(r.url);
  if (r.method !== 'GET' || u.origin !== location.origin) return;
  if (r.mode === 'navigate') {
    e.respondWith(fetch(r).catch(() => new Response(HORS_LIGNE, { headers: { 'Content-Type': 'text/html; charset=utf-8' } })));
    return;
  }
  if (COQUE.includes(u.pathname) || u.pathname.startsWith('/static/')) e.respondWith(caches.match(r).then((m) => m || fetch(r)));
});
"""
# Feux renvoyés par le backend santé -> classes d'état du tableau de bord.
templates.env.globals["FEU_STATUS"] = {"vert": "ok", "orange": "warning", "jaune": "warning",
                                       "rouge": "critical", "gris": "unknown"}
templates.env.globals["FEU_ORDRE"] = {"rouge": 0, "orange": 1, "jaune": 1, "gris": 2, "vert": 3}
templates.env.globals["ETATS"] = {
    "up": "en ligne", "en_ligne": "en ligne", "ok": "OK", "joignable": "joignable", "down": "hors ligne",
    "hors_ligne": "hors ligne", "derriere_sso": "derrière SSO", "sans_remontee": "sans remontée",
    "en_maintenance": "en maintenance", "injoignable": "injoignable", "erreur_serveur": "erreur serveur",
    "cle_refusee": "clé refusée", "reponse_inattendue": "réponse inattendue", "degrade": "dégradé",
}
# Libellés lisibles des champs de détail (les autres s'affichent tels quels, « _ » remplacés).
templates.env.globals["LABELS"] = {
    "derniers_tickets": "10 derniers tickets",
    "feu": "Feu", "outil": "Outil", "source": "Source", "nom": "Nom", "alias": "Alias", "etat": "État",
    "site_nom": "Site", "site_code": "Code site", "derniere_remontee": "Dernière remontée",
    "derniere_mesure": "Dernière mesure", "temps_ms": "Temps (ms)", "groupe": "Groupe",
    "switchs": "Switchs", "sites": "Sites", "applications": "Applications", "apis": "API",
    "en_panne": "En panne", "degradees": "Dégradées", "seuils": "Seuils", "depuis": "Depuis",
    "switchs_total": "Switchs", "switchs_en_ligne": "En ligne", "switchs_hors_ligne": "Hors ligne",
    "switchs_sans_remontee": "Sans remontée", "switchs_en_maintenance": "En maintenance",
    "pct_hors_ligne": "% hors ligne", "sites_total": "Sites", "sites_touches": "Sites touchés",
    "sites_coupes": "Sites coupés", "sondes_total": "Sondes", "sondes_en_panne": "En panne",
    "sondes_degradees": "Dégradées", "sondes_sans_mesure": "Sans mesure", "applications_total": "Applications",
    "en_ligne": "En ligne", "derriere_sso": "Derrière SSO", "hors_ligne": "Hors ligne", "inconnues": "Inconnues",
    "apis_total": "API", "disponibles": "Disponibles", "en_anomalie": "En anomalie", "indisponibles": "Indisponibles",
    "statut_studio_irs": "Statut Studio IRS", "rouge_pct_hors_ligne": "Rouge au-delà de (% hors ligne)",
    "rouge_si_site_coupe": "Rouge si un site est coupé", "remontee_max_minutes": "Remontée max. (min)",
    # Vue globale du SI (Studio IRS)
    "total": "Total", "pct_en_ligne": "% en ligne", "windows": "Windows", "linux": "Linux",
    "serveurs_hors_ligne": "Serveurs hors ligne", "os": "Système", "derniere_vue": "Dernière vue",
    "windows_11": "Windows 11", "windows_10": "Windows 10 (fin de support)", "parcs": "Parcs", "parc": "Parc",
    "reussies_24h": "Réussies (24 h)", "echecs_24h": "En échec (24 h)", "pct_reussite_24h": "% de réussite (24 h)",
    "veeam_jobs_ok": "Jobs Veeam OK", "veeam_jobs_echec": "Jobs Veeam en échec",
    "vm_total": "VM", "vm_allumees": "VM allumées", "vm_eteintes": "VM éteintes",
    "conteneurs_total": "Conteneurs", "conteneurs_actifs": "Conteneurs actifs", "conteneurs_arretes": "Conteneurs arrêtés",
    "conteneurs_en_mauvaise_sante": "Conteneurs en mauvaise santé", "joignables": "Joignables", "injoignables": "Injoignables",
    "desactivees": "Désactivées dans Studio IRS (non surveillées)", "bases_injoignables": "Bases injoignables",
    "nas_total": "NAS", "nas_ok": "Sans anomalie", "nas_a_surveiller": "À surveiller", "nas_en_defaut": "En défaut",
    "nas": "NAS", "modele": "Modèle", "remplissage_pct": "Remplissage (%)", "disques": "Disques",
    "erreurs_lecture": "Erreurs de lecture (cumul)",
    "noeuds_total": "Nœuds", "noeuds_operationnels": "Nœuds opérationnels", "clusters_total": "Clusters",
    "cpu_cluster_pct": "CPU du cluster (%)", "ram_cluster_pct": "RAM du cluster (%)",
    "marge_perte_noeud_go": "Marge RAM si un nœud tombe (Go)", "vsan_pct": "Remplissage vSAN (%)",
    "vm_avec_snapshot": "VM avec snapshot", "noeuds": "Nœuds", "clusters": "Clusters", "datastores": "Datastores",
    "cpu_pct": "CPU (%)", "ram_pct": "RAM (%)", "ram_go": "RAM (Go)", "ha": "HA", "drs": "DRS",
    "capacite_to": "Capacité (To)", "cluster": "Cluster", "certificats_sites": "Certificats de site lus", "sites_expires_ou_7j": "Expirés ou expirant sous 7 j",
    "sites_moins_30j": "À surveiller (< 30 j)", "sites_injoignables": "Sites injoignables",
    "certificats_agents_a_renouveler": "Certificats d'agent à renouveler", "certificats_sites_liste": "Certificats de site",
    "certificats_agents_liste": "Certificats d'agent", "expire_le": "Expire le", "jours_restants": "Jours restants",
    "emetteur": "Émetteur", "site": "Site", "sources_total": "Sources", "sources_a_jour": "Sources à jour",
    "sources_en_retard": "Sources en retard ou en erreur", "sources": "Sources", "derniere_mise_a_jour": "Dernière mise à jour",
    "age": "Âge", "heures_ouvrees": "Heures ouvrées", "postes_allumes": "Postes allumés", "ville": "Ville", "ecoles": "Écoles",
    "sans_usager": "Sans usager GLPI", "source_attribution": "Source de l'attribution", "postes_allumes_liste": "Postes allumés",
    "usager": "Usager", "email": "Adresse mail", "dernier_utilisateur": "Dernier utilisateur connecté (Studio IRS)", "collecte_le": "Collecte Studio IRS du", "groupe": "Parc", "lieu": "Lieu", "parc": "Parc", "comptes_total": "Comptes", "comptes_actifs": "Comptes actifs",
    "comptes_desactives": "Comptes désactivés", "verrouilles_24h": "Verrouillés en 24 h", "comptes_privilegies": "Comptes à privilèges",
    "privilegies_inactifs": "À privilèges inutilisés (90 j)", "privilegies_mdp_sans_expiration": "À privilèges, mot de passe sans expiration",
    "inactifs_90j": "Inactifs depuis 90 j", "parc_total": "Postes du parc", "pct_parc": "Part du parc allumée (%)", "seuils_pct": "Seuils (%)", "privilegies_inactifs_liste": "Comptes à privilèges inutilisés", "derniere_connexion": "Dernière connexion", "service": "Service", "detail": "Détail", "hote": "Hôte", "cpu_coeurs": "Cœurs", "cpu_ghz": "Puissance CPU (GHz)", "ram_utilisee_go": "RAM utilisée (Go)", "vm": "VM",
    "ville_en_ligne": "Postes de la ville allumés", "ville_total": "Postes de la ville",
    "ecoles_en_ligne": "Postes des écoles allumés", "ecoles_total": "Postes des écoles",
    "veeam_jobs_total": "Jobs Veeam", "vm_protegees": "VM protégées", "vm_a_jour": "VM sauvegardées dans leur délai",
    "vm_en_retard": "VM sans sauvegarde récente", "vm_sans_sauvegarde_recente": "VM sans sauvegarde récente",
    "job": "Job", "derniere_sauvegarde": "Dernière sauvegarde", "critique": "Job critique",
    "alarmes_veeam": "Alarmes Veeam en erreur (7 jours)", "objet": "Objet", "levee_le": "Levée le",
    "jobs_en_echec": "Jobs en échec", "dernier_passage": "Dernier passage",
    "irs_reussies_24h": "Studio IRS : réussies (24 h, information)", "irs_echecs_24h": "Studio IRS : en échec (24 h, information)",
    "alertes_actives": "Alertes actives", "alertes_critiques": "Alertes critiques", "alertes_avertissement": "Avertissements",
    "incidents_ouverts": "Incidents ouverts", "incidents_critiques": "Incidents de sécurité critiques",
    "incidents_critiques_studio_irs": "Incidents critiques selon Studio IRS (tout compris)",
    "alertes_techniques_ecartees": "Alertes techniques écartées (RAM, swap, réseau…)", "faux_positifs_ecartes": "Faux positifs connus écartés",
    "incidents_soc_ouverts": "Incidents SOC ouverts", "vulnerabilites_critiques": "Vulnérabilités critiques",
    "vulnerabilites_elevees": "Vulnérabilités élevées", "hotes_a_mettre_a_jour": "Hôtes à mettre à jour",
    "correctifs_en_attente": "Correctifs en attente", "score_conformite": "Score de conformité (%)",
    "hotes_evalues": "Hôtes évalués", "anomalies_comportement_24h": "Anomalies de comportement (24 h)",
    "anomalies_critiques": "Anomalies critiques", "evenements_siem_critiques": "Événements SIEM critiques",
    "sla_total": "SLA suivis", "sla_en_depassement": "SLA dépassés",
    "incidents_critiques_liste": "Incidents critiques", "ouvert_le": "Ouvert le",
    "vulnerabilites_critiques_top": "Vulnérabilités critiques les plus répandues", "logiciel": "Logiciel",
    "cvss": "CVSS", "exploitee": "Exploitée (KEV)", "nombre_hotes": "Hôtes touchés",
    "majeurs": "Tickets majeurs", "backlog": "Backlog", "backlog_incidents": "Incidents en backlog",
    "backlog_demandes": "Demandes en backlog", "backlog_plus_30_jours": "En backlog depuis plus de 30 jours",
    "crees_24h": "Créés en 24 h", "plus_ancien_jours": "Plus ancien ouvert (jours)",
}


class AckRequest(BaseModel):
    source: str
    key: str
    comment: str | None = None


# ---------------------------------------------------------------------------
# Cycle d'évaluation (surveillance du Core + règles + envoi)
# ---------------------------------------------------------------------------

def _evaluate_sync(app: FastAPI, now: datetime):  # type: ignore[no-untyped-def]
    settings: EdgeSettings = app.state.settings
    with app.state.sessions() as session, session.begin():
        check_heartbeats(session, settings.heartbeat_timeout, now)
        purge_stale(session, settings.purge_after_days, now)
        return evaluate(session, effective_settings(session, settings), now)


async def run_cycle(app: FastAPI, now: datetime | None = None) -> None:
    now = now or naive_utc()
    notifications = await asyncio.to_thread(_evaluate_sync, app, now)
    dispatcher: Dispatcher = app.state.dispatcher
    for n in notifications:
        deliveries = await dispatcher.send(n)
        with app.state.sessions() as session, session.begin():
            for d in deliveries:
                session.add(NotificationLog(alert_id=n.alert_id, at=naive_utc(), channel=d.channel,
                                            target=d.target, subject=n.subject, ok=d.ok, error=d.error))
        log.info("%s %s -> %d destinataire(s)", n.channel, n.subject, len(deliveries))


async def _evaluation_loop(app: FastAPI) -> None:
    while True:
        try:
            await run_cycle(app)
        except Exception:  # noqa: BLE001
            log.exception("Erreur dans le cycle d'évaluation")
        await asyncio.sleep(app.state.settings.evaluate_interval)


# ---------------------------------------------------------------------------
# Application
# ---------------------------------------------------------------------------

def create_app(settings: EdgeSettings, dispatcher: Any = None, run_loop: bool = True) -> FastAPI:
    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):  # type: ignore[no-untyped-def]
        task = asyncio.create_task(_evaluation_loop(app)) if run_loop else None
        yield
        if task:
            task.cancel()

    app = FastAPI(title="Supext Edge", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.sessions = make_sessionmaker(make_engine(settings.database))
    app.state.dispatcher = dispatcher or Dispatcher(settings.notifiers)
    app.state.kpi = KpiHistory(_history_path(settings))

    from .admin import is_admin, router as admin_router
    app.include_router(admin_router)
    from .journal import router as journal_router
    app.include_router(journal_router)

    def db() -> Session:  # type: ignore[misc]
        with app.state.sessions() as session:
            yield session

    # -- Ingestion (Core -> Edge) ------------------------------------------

    @app.post("/api/v1/ingest")
    def ingest(payload: IngestPayload, request: Request, session: Session = Depends(db)) -> dict:
        core_id = core_for_token(settings.ingest_tokens, request.headers.get("authorization"))
        if core_id != payload.core_id:
            raise HTTPException(403, "Ce jeton n'appartient pas à ce Core")
        with session.begin():
            count = apply_payload(session, payload)
        app.state.kpi.record_many((r.source, r.key, r.status.severity, r.details, r.value) for r in payload.results)
        return {"received": count}

    # -- Lecture -------------------------------------------------------------

    @app.get("/healthz")
    def healthz() -> dict:
        return {"status": "ok", "version": build_info()}

    # Icône (feux de supervision et tracé de pouls), publique comme /healthz : servie aussi
    # sous /favicon.ico, que les navigateurs demandent d'office.
    @app.get("/favicon.svg", include_in_schema=False)
    @app.get("/favicon.ico", include_in_schema=False)
    def favicon() -> Response:
        return Response(FAVICON, media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=86400"})

    # Application installable (PWA) : manifeste, service worker et icônes, publics comme l'icône.
    @app.get("/manifest.webmanifest", include_in_schema=False)
    def manifest() -> Response:
        return Response(json.dumps(MANIFEST, ensure_ascii=False), media_type="application/manifest+json",
                        headers={"Cache-Control": "public, max-age=3600"})

    @app.get("/sw.js", include_in_schema=False)
    def service_worker() -> Response:
        # Le nom de cache suit la version : une mise à jour remplace l'ancien cache.
        js = SW_JS.replace("__VERSION__", __version__)
        return Response(js, media_type="text/javascript", headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})

    @app.get("/static/{nom}", include_in_schema=False)
    def statique(nom: str) -> Response:
        f = STATIC.get(nom)
        if f is None:
            raise HTTPException(404)
        return Response(f[0], media_type=f[1], headers={"Cache-Control": "public, max-age=604800"})

    @app.get("/api/v1/summary")
    def summary(session: Session = Depends(db), user: str = Depends(current_user)) -> dict:
        return _summary(session, naive_utc())

    @app.get("/api/v1/checks")
    def checks(request: Request, category: str | None = None, min_status: Status | None = None,
               session: Session = Depends(db), user: str = Depends(current_user)) -> list[dict]:
        q = select(CheckState).order_by(CheckState.category, CheckState.name)
        if category:
            q = q.where(CheckState.category == category)
        rows = session.scalars(q)
        if min_status:
            rows = (r for r in rows if Status(r.status).severity >= min_status.severity)
        expert = is_admin(request)
        return [_public(_state_dict(r), expert) for r in rows]

    @app.get("/api/v1/history")
    def history(source: str, key: str, limit: int = 100,
                session: Session = Depends(db), user: str = Depends(current_user)) -> list[dict]:
        q = (select(CheckHistory).where(CheckHistory.source == source, CheckHistory.key == key)
             .order_by(CheckHistory.at.desc()).limit(min(limit, 1000)))
        return [{"status": h.status, "message": h.message, "at": h.at.isoformat() + "Z"} for h in session.scalars(q)]

    @app.get("/api/v1/kpi/metrics")
    def kpi_metrics(source: str, key: str, user: str = Depends(current_user)) -> list[dict]:
        """Courbes disponibles pour un KPI : son état/compteur, puis chaque chiffre de son détail."""
        found = app.state.kpi.metrics(source, key)
        return [{"metric": m, "label": "État du KPI" if m == "" else (templates.env.globals["LABELS"].get(m) or m.replace("_", " ").capitalize())}
                for m in sorted(found, key=lambda m: (m != "", m))]

    @app.get("/api/v1/kpi/history")
    def kpi_history(source: str, key: str, metric: str = "", range: str = "24h",
                    user: str = Depends(current_user)) -> dict:
        if range not in RANGES:
            raise HTTPException(400, f"Période inconnue (choix : {', '.join(RANGES)})")
        return {"source": source, "key": key, "metric": metric, "range": range,
                "points": app.state.kpi.history(source, key, metric, range)}

    @app.get("/api/v1/alerts")
    def alerts(open_only: bool = True, session: Session = Depends(db), user: str = Depends(current_user)) -> list[dict]:
        q = select(Alert).order_by(Alert.opened_at.desc()).limit(500)
        if open_only:
            q = q.where(Alert.closed_at.is_(None))
        return [{"id": a.id, "rule": a.rule, "source": a.source, "key": a.key, "status": a.status,
                 "opened_at": a.opened_at.isoformat() + "Z", "steps_sent": a.next_step,
                 "closed_at": a.closed_at.isoformat() + "Z" if a.closed_at else None}
                for a in session.scalars(q)]

    @app.get("/api/v1/notifications")
    def notifications(limit: int = 100, session: Session = Depends(db), user: str = Depends(current_user)) -> list[dict]:
        q = select(NotificationLog).order_by(NotificationLog.at.desc()).limit(min(limit, 1000))
        return [{"at": n.at.isoformat() + "Z", "channel": n.channel, "target": n.target,
                 "subject": n.subject, "ok": n.ok, "error": n.error} for n in session.scalars(q)]

    # -- Acquittement ------------------------------------------------------

    @app.post("/api/v1/ack")
    def ack(body: AckRequest, session: Session = Depends(db), user: str = Depends(current_user)) -> dict:
        return {"acknowledged": _ack(session, body.source, body.key, user, body.comment)}

    # -- Interface web ------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    def dashboard(request: Request, session: Session = Depends(db), user: str = Depends(current_user)):  # type: ignore[no-untyped-def]
        now = naive_utc()
        data = _summary(session, now)
        states = list(session.scalars(select(CheckState).order_by(CheckState.category, CheckState.name)))
        by_cat: dict[str, list[dict]] = defaultdict(list)
        for s in states:
            by_cat[s.category].append(_state_dict(s, now))
        # Seul un rouge (critique) est un incident ; un orange ou un gris est un point d'attention.
        incidents = [d for items in by_cat.values() for d in items if d["status"] == Status.CRITICAL.value]
        attention = sorted((d for items in by_cat.values() for d in items if d["status"] in (Status.WARNING.value, Status.UNKNOWN.value)),
                           key=lambda d: -Status(d["status"]).severity)
        # Rappel des faux positifs déclarés à la main ; « perdu » si l'élément n'est plus remonté depuis 1 h.
        noms = {(s.source, s.key): s.name for s in states}
        surcharges = [{"id": x.id, "indicateur": noms.get((x.source, x.key), x.key), "nom": x.nom, "motif": x.motif,
                       "auteur": x.auteur, "cree_le": x.cree_le, "depuis": _age(now, x.cree_le),
                       "perdu": x.vu_le is None or (now - x.vu_le).total_seconds() > 3600, "vu_le": x.vu_le}
                      for x in session.scalars(select(Surcharge).order_by(Surcharge.cree_le))]
        return templates.TemplateResponse(request, "dashboard.html", {
            "surcharges": surcharges,
            "summary": data, "by_cat": dict(sorted(by_cat.items())), "problems": incidents, "attention": attention,
            "status_fr": STATUS_FR, "user": user, "now": now,
            "heartbeat_timeout": settings.heartbeat_timeout,
            # Le détail (mode expert) n'est servi qu'avec le mot de passe des Paramètres.
            "expert": is_admin(request),
            "reperes": calcul_reperes(settings.reperes, states),
        })

    @app.get("/export/liste.csv")
    def export_liste(request: Request, source: str, key: str, liste: str,
                     session: Session = Depends(db), user: str = Depends(current_user)) -> Response:
        """Export CSV (Excel) d'une liste d'un indicateur — mode expert seulement (listes nominatives)."""
        import csv
        import io
        from .admin import is_admin
        if not is_admin(request):
            raise HTTPException(403, "Mode expert requis")
        if liste not in LISTES_EXPORT:
            raise HTTPException(404, "Liste non exportable")
        st = session.get(CheckState, (source, key))
        items = [it for it in ((st.details or {}).get(liste) or []) if isinstance(it, dict)] if st else []
        cols: list[str] = []
        for it in items:
            cols += [c for c in it if c not in ROW_SKIP_EXPORT and c not in cols]
        buf = io.StringIO()
        w = csv.writer(buf, delimiter=";")
        w.writerow([str(templates.env.globals["LABELS"].get(c, c)) for c in cols])
        for it in items:
            w.writerow(["" if it.get(c) is None else it.get(c) for c in cols])
        nom = f"{LISTES_EXPORT[liste]}_{to_paris(naive_utc()).strftime('%Y%m%d-%H%M')}.csv"
        return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{nom}"', "Cache-Control": "no-store"})

    @app.post("/ui/faux-positif")
    def ui_faux_positif(request: Request, source: str = Form(...), key: str = Form(...), liste: str = Form(...),
                        ref: str = Form(...), nom: str = Form(...), motif: str = Form(...),
                        session: Session = Depends(db), user: str = Depends(current_user)) -> RedirectResponse:
        """Déclare à la main un élément comme faux positif ; la source (Studio IRS…) n'est pas modifiée."""
        from .admin import is_admin
        if not is_admin(request):
            return RedirectResponse("/parametres?next=%2F%3Fmode%3Dexpert", status_code=303)
        motif = motif.strip()[:1000]
        now = naive_utc()
        with session.begin():
            state = session.get(CheckState, (source, key))
            if state is None or liste not in listes_surchargeables(state.details) or not motif:
                return RedirectResponse("/?mode=expert", status_code=303)
            deja = session.scalars(select(Surcharge).where(Surcharge.source == source, Surcharge.key == key,
                                                           Surcharge.liste == liste, Surcharge.ref == ref)).first()
            if deja is None:
                session.add(Surcharge(source=source, key=key, liste=liste, ref=ref[:500], nom=nom[:500], motif=motif,
                                      auteur=user, cree_le=now, vu_le=now))
                session.flush()
                reappliquer(session, source, key, now)
        log.info("Faux positif déclaré par %s sur %s/%s : %s", user, source, key, nom)
        return RedirectResponse("/?mode=expert#surcharges", status_code=303)

    @app.post("/ui/faux-positif/{sid}/retirer")
    def ui_faux_positif_retirer(request: Request, sid: int, session: Session = Depends(db),
                                user: str = Depends(current_user)) -> RedirectResponse:
        from .admin import is_admin
        if not is_admin(request):
            return RedirectResponse("/parametres?next=%2F%3Fmode%3Dexpert", status_code=303)
        with session.begin():
            s = session.get(Surcharge, sid)
            if s is not None:
                source, key = s.source, s.key
                session.delete(s)
                session.flush()
                reappliquer(session, source, key, naive_utc())
                log.info("Faux positif retiré par %s sur %s/%s : %s", user, source, key, s.nom)
        return RedirectResponse("/?mode=expert#surcharges", status_code=303)

    @app.post("/ui/ack")
    def ui_ack(source: str = Form(...), key: str = Form(...), comment: str = Form(""),
               session: Session = Depends(db), user: str = Depends(current_user)) -> RedirectResponse:
        _ack(session, source, key, user, comment or None)
        return RedirectResponse("/", status_code=303)

    return app


def _ack(session: Session, source: str, key: str, user: str, comment: str | None) -> bool:
    with session.begin():
        state = session.get(CheckState, (source, key))
        if state is None or state.status == Status.OK:
            return False
        state.ack_by, state.ack_at, state.ack_comment = user, naive_utc(), comment
    return True


def _age(now: datetime, dt: datetime) -> str:
    s = int((now - dt).total_seconds())
    if s < 120:
        return f"{s} s"
    if s < 7200:
        return f"{s // 60} min"
    if s < 172800:
        return f"{s // 3600} h"
    return f"{s // 86400} j"


def _history_path(settings: EdgeSettings) -> str:
    """Fichier de l'historique des KPI : à côté de la base principale sauf indication contraire."""
    if settings.history_database:
        return settings.history_database
    url = settings.database
    if url.startswith("sqlite:///") and ":memory:" not in url:
        return str(Path(url.removeprefix("sqlite:///")).with_name("kpi_history.db"))
    return ":memory:" if ":memory:" in url else "data/kpi_history.db"


def _state_dict(s: CheckState, now: datetime | None = None) -> dict:
    now = now or naive_utc()
    return {
        "source": s.source, "key": s.key, "name": s.name, "category": s.category,
        "status": s.status, "message": s.message, "value": s.value, "details": s.details,
        "measured_at": s.measured_at.isoformat() + "Z", "received_at": s.received_at.isoformat() + "Z",
        "status_since": s.status_since.isoformat() + "Z",
        "age": _age(now, s.received_at), "since": _age(now, s.status_since),
        "measured_dt": s.measured_at, "since_dt": s.status_since, "received_dt": s.received_at,
        "ack_by": s.ack_by, "ack_comment": s.ack_comment,
        "surcharge": est_surcharge(s.details),
    }


def _depuis(dt: datetime, now: datetime) -> str:
    """« depuis 14:32 » le jour même, sinon « depuis 05/12 14:32 » (heure de Paris)."""
    loc = to_paris(dt)
    fmt = "%H:%M" if loc.date() == to_paris(now).date() else "%d/%m %H:%M"
    return "depuis " + loc.strftime(fmt)


# Listes exportables en CSV depuis le mode expert (nom de fichier sans extension).
LISTES_EXPORT = {"postes_allumes_liste": "postes_allumes_hors_horaires"}
ROW_SKIP_EXPORT = {"feu", "ref", "faux_positif"}
templates.env.globals["LISTES_EXPORT"] = LISTES_EXPORT

# Listes nominatives (personnes, comptes) réservées au mode expert : retirées de l'API sans session expert.
EXPERT_SEULEMENT = {"privilegies_inactifs_liste", "postes_allumes_liste", "derniers_tickets"}


def _public(d: dict, expert: bool = False) -> dict:
    out = {k: v for k, v in d.items() if not k.endswith("_dt")}
    if not expert and isinstance(out.get("details"), dict):
        out["details"] = {k: v for k, v in out["details"].items() if k not in EXPERT_SEULEMENT}
    return out


def _summary(session: Session, now: datetime) -> dict:
    cats: dict[str, dict[str, Any]] = {}
    for s in session.scalars(select(CheckState)):
        c = cats.setdefault(s.category, {"category": s.category, "total": 0, "compteurs": {},
                                         "counts": {st.value: 0 for st in Status}, "status": Status.OK})
        c["total"] += 1
        cpt = (s.details or {}).get("_compteur")
        if isinstance(cpt, dict) and "total" in cpt:
            agg = c["compteurs"].setdefault(cpt.get("unite", "éléments"), {"ok": 0, "total": 0, "info": False})
            # info : simple information (ex. postes allumés), l'écart n'est pas un défaut.
            agg["info"] = agg["info"] or bool(cpt.get("info"))
            agg["ok"] += int(cpt.get("ok", 0))
            agg["total"] += int(cpt["total"])
        c["counts"][s.status] += 1
        c["surcharge"] = c.get("surcharge", False) or est_surcharge(s.details)
        c["status"] = Status.worst([c["status"], Status(s.status)])
        c.setdefault("_etats", []).append((s.status, s.status_since))
    for c in cats.values():
        # Depuis quand le domaine est dans son état : le plus ancien contrôle à ce niveau.
        dates = [d for st, d in c.pop("_etats", []) if st == c["status"].value and d]
        c["depuis"] = _depuis(min(dates), now) if dates and c["status"] != Status.OK else ""
    cores = [{"core_id": hb.core_id, "last_seen": hb.last_seen.isoformat() + "Z", "age": _age(now, hb.last_seen),
              "age_s": (now - hb.last_seen).total_seconds()}
             for hb in session.scalars(select(CoreHeartbeat))]
    categories = sorted(cats.values(), key=lambda c: c["category"])
    return {
        "status": Status.worst([c["status"] for c in categories]).value,
        "categories": [{**c, "status": c["status"].value, "severity": c["status"].severity} for c in categories],
        "cores": cores,
        "generated_at": now.isoformat() + "Z",
    }
