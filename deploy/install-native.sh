#!/bin/sh
# Installation SANS Docker (recommandée dans un LXC Proxmox) : Python + services systemd.
#   cd /opt/supext && sh deploy/install-native.sh
# Mise à jour ensuite : sh deploy/update.sh
set -e
cd "$(dirname "$0")/.."
DIR="$(pwd)"
PORT="${SUPEXT_PORT:-8090}"

# Si une tentative Docker a eu lieu, on l'arrête pour libérer le port.
if command -v docker >/dev/null 2>&1; then docker compose down >/dev/null 2>&1 || true; fi

export DEBIAN_FRONTEND=noninteractive
dpkg --configure -a </dev/null || true
apt-get update -qq </dev/null
apt-get install -y -qq python3 python3-venv python3-pip git </dev/null >/dev/null

id supext >/dev/null 2>&1 || useradd --system --home-dir "$DIR" --shell /usr/sbin/nologin supext

rand_hex() { head -c 32 /dev/urandom | od -An -tx1 | tr -dc '0-9a-f'; }
[ -f .env ] || { cp deploy/env.example .env; echo ">> .env créé : renseignez SUPEXT_API_KEY, FRIZBI_LOGIN et FRIZBI_PASSWORD."; }
sed -i "s/^SUPEXT_INGEST_TOKEN=$/SUPEXT_INGEST_TOKEN=$(rand_hex)/" .env
sed -i "s/^SUPEXT_SECRET_KEY=$/SUPEXT_SECRET_KEY=$(rand_hex)/" .env
[ -f config/core.yaml ] || cp config/core.example.yaml config/core.yaml
[ -f config/edge.yaml ] || cp config/edge.example.yaml config/edge.yaml
mkdir -p data

python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q .

# Le service lit .env et écrit data/ : ils appartiennent à l'utilisateur supext.
chown -R supext:supext data .env
chmod 600 .env

cat > /etc/systemd/system/supext-edge.service <<EOF
[Unit]
Description=Supext Edge (tableau de bord, API, alertes)
After=network-online.target
Wants=network-online.target

[Service]
User=supext
WorkingDirectory=$DIR
ExecStart=$DIR/.venv/bin/python -m supext.edge --config config/edge.yaml --host 0.0.0.0 --port $PORT
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

cat > /etc/systemd/system/supext-core.service <<EOF
[Unit]
Description=Supext Core (collecte)
After=network-online.target supext-edge.service
Wants=network-online.target

[Service]
User=supext
WorkingDirectory=$DIR
Environment=SUPEXT_EDGE_URL=http://127.0.0.1:$PORT
ExecStart=$DIR/.venv/bin/python -m supext.core --config config/core.yaml
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now supext-edge supext-core
systemctl restart supext-edge supext-core
sh deploy/install-update-unit.sh
sleep 5
systemctl --no-pager --lines=0 status supext-edge supext-core || true
echo
echo "Supext : http://$(hostname -I | awk '{print $1}'):$PORT"
echo "Journaux : journalctl -u supext-core -f   |   journalctl -u supext-edge -f"
