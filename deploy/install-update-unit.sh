#!/bin/sh
# Bouton « Mettre à jour » de Paramètres (installation sans Docker) : à lancer une fois, en root.
#   cd /opt/supext && sh deploy/install-update-unit.sh
#
# Supext tourne sous l'utilisateur supext, sans droit root : le bouton se contente de déposer
# data/maj/demande. systemd (supext-update.path) voit ce fichier et lance supext-update.service,
# en root, qui exécute deploy/run-update.sh (update.sh + journal dans data/maj/).
# Rien d'autre ne peut être lancé par ce biais : la commande est fixée ici, pas par l'application.
set -e
cd "$(dirname "$0")/.."
DIR="$(pwd)"

mkdir -p data/maj
chown supext:supext data/maj
chmod 755 data/maj

cat > /etc/systemd/system/supext-update.service <<EOF
[Unit]
Description=Supext : mise à jour demandée depuis Paramètres

[Service]
Type=oneshot
WorkingDirectory=$DIR
ExecStartPre=/bin/rm -f $DIR/data/maj/demande
ExecStart=/bin/sh $DIR/deploy/run-update.sh
TimeoutStartSec=900
EOF

cat > /etc/systemd/system/supext-update.path <<EOF
[Unit]
Description=Supext : surveille les demandes de mise à jour

[Path]
PathExists=$DIR/data/maj/demande
Unit=supext-update.service

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now supext-update.path
echo ">> Bouton « Mettre à jour » actif (Paramètres > Mise à jour)."
