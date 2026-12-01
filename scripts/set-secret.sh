#!/bin/bash
# Write one secret into ./secrets without echoing it to the screen.
# Usage: scripts/set-secret.sh deepseek_api_key        (interactive, hidden input)
#        printf '%s' "$VALUE" | scripts/set-secret.sh name   (from a pipe)
# Only the length is printed — never the value or its beginning.
set -euo pipefail
cd "$(dirname "$0")/.."
[ $# -eq 1 ] || { echo "usage: $0 <secret_name>"; exit 1; }
case "$1" in */*|.*) echo "bad name: $1"; exit 1;; esac
F="secrets/$1"
mkdir -p secrets && chmod 700 secrets
if [ -t 0 ]; then
  printf "Paste the value for %s and press Enter (input hidden): " "$1"
  IFS= read -rs V; echo
else
  IFS= read -r V || [ -n "${V:-}" ]
fi
[ -n "${V:-}" ] || { echo "empty — nothing written"; exit 1; }
( umask 022; printf '%s' "$V" > "$F" )
LEN=$(printf '%s' "$V" | wc -c); GOT=$(wc -c < "$F")
[ "$GOT" -eq "$LEN" ] || { echo "ERROR: wrote $GOT bytes instead of $LEN"; exit 1; }
unset V
echo "written: $F ($GOT chars). Restart the service that uses it, e.g. docker compose up -d litellm"
