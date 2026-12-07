#!/bin/sh
# Première installation de Supext sur un hôte Docker (VM ou LXC Debian/Ubuntu).
#   git clone https://github.com/Crapoto94/Supext.git && cd Supext && sh deploy/install.sh
set -e
cd "$(dirname "$0")/.."

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker absent : installation..."
  curl -fsSL https://get.docker.com | sh
fi

rand_hex() { head -c 32 /dev/urandom | od -An -tx1 | tr -dc '0-9a-f'; }

# Secrets : un .env avec des jetons générés, à compléter (clé API, Frizbi).
if [ ! -f .env ]; then
  cp deploy/env.example .env
  echo ">> .env créé : renseignez SUPEXT_API_KEY, FRIZBI_LOGIN et FRIZBI_PASSWORD."
fi
# Jetons internes générés s'ils sont vides (un jeton vide laisserait l'ingestion ouverte).
sed -i "s/^SUPEXT_INGEST_TOKEN=$/SUPEXT_INGEST_TOKEN=$(rand_hex)/" .env
sed -i "s/^SUPEXT_SECRET_KEY=$/SUPEXT_SECRET_KEY=$(rand_hex)/" .env
chmod 600 .env

# Configuration : copiée des exemples si absente (fichiers non versionnés, conservés par git pull).
[ -f config/core.yaml ] || { cp config/core.example.yaml config/core.yaml; echo ">> config/core.yaml créé"; }
[ -f config/edge.yaml ] || { cp config/edge.example.yaml config/edge.yaml; echo ">> config/edge.yaml créé : contacts, règles, admin_password_hash"; }

# Le conteneur tourne avec l'utilisateur 1000 : il doit pouvoir écrire la base.
mkdir -p data
chown -R 1000:1000 data

docker compose up -d --build
docker compose ps
echo
echo "Supext : http://$(hostname -I | awk '{print $1}'):${SUPEXT_PORT:-8090}"
echo "Mot de passe Paramètres : docker compose run --rm edge python -m supext.edge hash-password"
