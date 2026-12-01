#!/bin/bash
# Create ./secrets with random internal passwords and empty placeholders for
# provider keys. Safe to re-run: existing non-empty files are never overwritten.
#
# Layout: the directory is 0700 (only you), files are 0644 so that container users
# (postgres, the app) can read the bind-mounted copy. The directory permission is
# what keeps other host users out.
set -euo pipefail
cd "$(dirname "$0")/.."
D=secrets
mkdir -p "$D" data/app data/postgres
chmod 700 "$D"

gen() {   # name  — random value, only if missing or empty
  local f="$D/$1"
  if [ -s "$f" ]; then echo "  keep     $1"; return; fi
  ( umask 022; openssl rand -base64 33 | tr -d '/+=\n' | head -c 40 > "$f" )
  echo "  created  $1"
}
gen_prefixed() {   # name prefix
  local f="$D/$1"
  if [ -s "$f" ]; then echo "  keep     $1"; return; fi
  ( umask 022; printf '%s%s' "$2" "$(openssl rand -hex 24)" > "$f" )
  echo "  created  $1"
}
placeholder() {   # name — empty file; fill it with scripts/set-secret.sh <name>
  local f="$D/$1"
  if [ -e "$f" ]; then echo "  keep     $1"; return; fi
  ( umask 022; : > "$f" )
  echo "  empty    $1   ← scripts/set-secret.sh $1"
}

echo "internal secrets:"
gen pg_superuser_password
gen pg_platform_password
gen pg_litellm_password
gen redis_password
gen_prefixed litellm_master_key sk-
gen litellm_salt_key
gen notify_token
echo "provider keys (fill only the ones you use):"
for k in anthropic_api_key deepseek_api_key openrouter_api_key gemini_api_key voyage_api_key; do
  placeholder "$k"
done
echo "optional integrations:"
for k in vkey_orchestrator telegram_bot_token cloudflare_email_token ga4_service_account; do
  placeholder "$k"
done
echo "done. Values were not printed. Next: scripts/set-secret.sh <provider>_api_key"
