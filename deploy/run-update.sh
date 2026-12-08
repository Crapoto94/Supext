#!/bin/sh
# Lancé par supext-update.service (bouton « Mettre à jour » de Paramètres), en root.
# Exécute deploy/update.sh et laisse dans data/maj/ de quoi afficher le résultat dans Paramètres.
cd "$(dirname "$0")/.."
M=data/maj
mkdir -p "$M"
date -u +%Y-%m-%dT%H:%M:%SZ > "$M/debut"
rm -f "$M/fin" "$M/code"
sh deploy/update.sh > "$M/journal.log" 2>&1
echo $? > "$M/code"
date -u +%Y-%m-%dT%H:%M:%SZ > "$M/fin"
chmod 644 "$M"/*
