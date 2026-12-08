#!/bin/sh
# Mise à jour : récupère le code de GitHub puis redémarre Supext.
# La configuration (config/*.yaml), les secrets (.env) et la base (data/) ne sont pas touchés.
set -e
cd "$(dirname "$0")/.."
git pull --ff-only

if [ -f /etc/systemd/system/supext-edge.service ] && [ -d .venv ]; then
  # Installation sans Docker (install-native.sh)
  .venv/bin/pip install -q .
  # Bouton « Mettre à jour » de Paramètres : unités systemd installées une fois.
  [ -f /etc/systemd/system/supext-update.path ] || sh deploy/install-update-unit.sh
  systemctl restart supext-edge supext-core
  systemctl --no-pager --lines=0 status supext-edge supext-core || true
else
  # Installation Docker (install.sh)
  docker compose up -d --build
  docker image prune -f >/dev/null
  docker compose ps
fi
