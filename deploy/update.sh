#!/bin/sh
# Mise à jour : récupère le code de GitHub et reconstruit les conteneurs.
# La configuration (config/*.yaml), les secrets (.env) et la base (data/) ne sont pas touchés.
set -e
cd "$(dirname "$0")/.."
git pull --ff-only
docker compose up -d --build
docker image prune -f >/dev/null
docker compose ps
