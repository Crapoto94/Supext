# Supext – supervision externe de la ville

Supext a trois rôles :

1. **Afficher l'état de santé du SI** en agrégeant les API des outils (sauvegardes, sites web, etc.).
2. **Alerter** les bonnes personnes par mail, SMS ou Teams, selon des règles, avec escalade.
3. **Garder le dernier état connu** consultable même quand le SI ou les outils sont indisponibles.

## Architecture

```
  SI interne                                │  Extérieur (serveur web dédié)
                                            │
 Outils (Veeam, sites, ...)                 │
        │ API                               │
        ▼                                   │
 ┌──────────────────┐  HTTPS sortant (push) │ ┌───────────────────────────────┐
 │ supext.core      │ ──────────────────────▶ │ supext.edge                   │
 │ connecteurs      │  aucun flux entrant   │ │ API + tableau de bord         │
 │ modèle commun    │                       │ │ base SQLite (dernier état)    │
 └──────────────────┘                       │ │ règles, escalade, envoi       │
                                            │ │ alerte si le Core se tait     │
                                            │ └──────────────┬────────────────┘
                                            │        mail / SMS / Teams
```

- **Core** (`src/supext/core`) : chaque connecteur renvoie des `CheckResult` normalisés. Toutes les
  `push_interval` secondes, le Core envoie un **instantané complet** à l'Edge. Un envoi perdu ne pose
  pas de problème, et chaque envoi sert aussi de signal de vie.
- **Edge** (`src/supext/edge`) : il stocke le dernier état connu et l'historique des changements d'état.
  Il évalue aussi les règles d'alerte. Comme il est **hors SI**, il peut encore alerter et afficher
  quand l'interne est tombé. S'il n'a plus de nouvelles du Core, il crée lui-même un contrôle critique.

## Démarrage rapide (dev)

```powershell
python -m venv .venv
.venv\Scripts\pip install -e ".[dev]"
copy config\edge.example.yaml config\edge.yaml
copy config\core.example.yaml config\core.yaml
$env:SUPEXT_INGEST_TOKEN = "dev-token"
```

Dans un premier terminal :

```powershell
.venv\Scripts\python -m supext.edge --config config\edge.yaml
```

Dans un second terminal :

```powershell
$env:SUPEXT_INGEST_TOKEN = "dev-token"; .venv\Scripts\python -m supext.core --config config\core.yaml
```

Le tableau de bord est sur http://127.0.0.1:8000. L'API est documentée sur http://127.0.0.1:8000/docs.

Tests : `.venv\Scripts\python -m pytest`

## Connecteurs disponibles

| type    | rôle                                                              |
|---------|-------------------------------------------------------------------|
| `demo`  | données fictives, pour tester la chaîne                           |
| `http`  | disponibilité et temps de réponse d'URL                           |
| `veeam` | état des jobs Veeam B&R (API REST v12+), alerte si sauvegarde trop ancienne |

Pour ajouter un outil :

1. Créer `src/supext/core/connectors/<outil>.py` avec une classe `Connector` qui implémente `collect()`.
2. L'ajouter à `REGISTRY` dans `connectors/__init__.py`.

## Règles d'alerte

Elles se configurent dans `config/edge.yaml`. Chaque règle a :

- un **filtre** (`source`, `category`, `key`, `name`, avec jokers) et un **seuil** `min_status` ;
- un élément d'une liste (incident, VM, NAS…) peut être **déclaré faux positif à la main** dans la vue expert (mot de passe des Paramètres, motif obligatoire) : Supext l'écarte du feu sans rien modifier dans la source ; la section « Faux positifs déclarés à la main », en bas de page, rappelle toutes ces surcharges (auteur, date, motif) et permet de les retirer ;
- seul un état **critique (rouge)** est un incident et déclenche une alerte : un orange (avertissement) ou un gris (inconnu) est un point d'attention, affiché à part sur le tableau de bord, quel que soit `min_status` ;
- un délai `for_minutes` contre les faux positifs ;
- des **étapes** d'escalade (`after_minutes`, `groups`, `channels`).

Fonctionnement :

- Un acquittement (« Je m'en occupe ») arrête l'escalade jusqu'au prochain changement d'état.
- Un retour à la normale prévient tous ceux qui avaient été alertés.
- Les règles sont indépendantes : un contrôle qui correspond à deux règles déclenche les deux.

## API de l'Edge

| Méthode | Chemin                  | Usage                                       |
|---------|-------------------------|---------------------------------------------|
| POST    | `/api/v1/ingest`        | réception des instantanés du Core (jeton)   |
| GET     | `/api/v1/summary`       | état global et par domaine                  |
| GET     | `/api/v1/checks`        | liste des contrôles (`category`, `min_status`) |
| GET     | `/api/v1/history`       | historique d'un contrôle                    |
| GET     | `/api/v1/alerts`        | alertes ouvertes ou closes                  |
| GET     | `/api/v1/notifications` | journal des envois                          |
| POST    | `/api/v1/ack`           | acquittement                                |
| GET     | `/healthz`              | sonde de vie                                |

## Déploiement dans un LXC Proxmox (sans Docker, recommandé)

Docker dans un LXC non privilégié échoue avec les versions récentes de runc
(`open sysctl net.ipv4.ip_unprivileged_port_start ... permission denied`). Dans un LXC,
Supext tourne donc directement avec Python et deux services systemd.

```sh
apt-get update && apt-get install -y git
git clone https://github.com/Crapoto94/Supext.git /opt/supext
cd /opt/supext
sh deploy/install-native.sh
```

- Le tableau de bord écoute sur le port **8090**.
- Suivre les journaux : `journalctl -u supext-core -f` (collecte) et `journalctl -u supext-edge -f`
  (tableau de bord et alertes).
- Mise à jour : `sh deploy/update.sh`, qui fait `git pull` puis redémarre les services.
- Mise à jour sans console (depuis un téléphone) : bouton **Mettre à jour** dans Paramètres. Le bouton
  dépose `data/maj/demande` ; l'unité systemd `supext-update.path` lance alors `deploy/run-update.sh`
  en root. L'application ne choisit jamais la commande lancée. Installation des unités, une seule fois, depuis la console :
  `sh deploy/install-update-unit.sh` (déjà fait par `install-native.sh` et, s'il manque, par `update.sh`).

## Déploiement sur serveur (Docker)

Même principe qu'APM. Le code vient de GitHub, et `git pull` suivi d'une reconstruction met à
jour l'application. Il faut un hôte Docker : le serveur Docker existant, ou un LXC/VM Debian
(le script installe Docker s'il manque).

```sh
cd /opt/docker/marc
git clone https://github.com/Crapoto94/Supext.git
cd Supext
sh deploy/install.sh
```

Au premier lancement, le script :

- crée `.env` (jetons générés) ainsi que `config/core.yaml` et `config/edge.yaml` à partir des
  exemples ;
- crée `data/` ;
- lance deux conteneurs : `supext-edge` (tableau de bord, port **8090** par défaut) et
  `supext-core` (collecte).

À compléter ensuite :

1. Dans `.env`, renseigner `SUPEXT_API_KEY`, `FRIZBI_LOGIN` et `FRIZBI_PASSWORD`.
2. Générer le mot de passe du menu Paramètres avec
   `docker compose run --rm edge python -m supext.edge hash-password`.
   Coller le résultat dans `admin_password_hash` de `config/edge.yaml`.
3. Dans `config/edge.yaml`, renseigner les vrais mobiles et adresses mail (`contacts`).
4. Appliquer avec `docker compose up -d`.

**Mise à jour :**

```sh
sh deploy/update.sh
```

Le script fait `git pull`, puis `docker compose up -d --build`. `.env`, `config/*.yaml` et `data/`
ne sont pas versionnés : ils ne sont jamais écrasés.

**Commandes utiles :**

- `docker compose logs -f core` : suivre les collectes ;
- `docker compose logs -f edge` : suivre les alertes ;
- `docker compose ps` : état des conteneurs.

## À faire avant la production

- Placer l'Edge derrière un reverse proxy HTTPS (Caddy, nginx). Ajouter une authentification forte
  (SSO Entra ID ou MFA) : le HTTP Basic intégré (`ui_users`) est un minimum.
- Utiliser des canaux qui ne dépendent pas du SI : SMTP externe, compte SMS (OVH ou autre), webhook
  Teams *Workflows*.
- Valider les connecteurs `veeam` (version d'API) et SMS `ovh` sur les vrais comptes.
- Faire tourner le Core comme service Windows (NSSM ou tâche planifiée) et l'Edge comme service
  systemd.
- Surveiller l'Edge lui-même depuis un service tiers (simple ping de `/healthz`).
