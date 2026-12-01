#!/bin/bash
# Per-agent LiteLLM virtual keys. Idempotent:
#   * no key file  → creates the key (budget, rpm, allowed aliases) and writes secrets/vkey_<name>;
#   * file exists  → brings its model list and rpm in line with the table below.
# Every agent gets its own key, so spend is attributable and one looping agent
# cannot burn another agent's budget. Edit the table, re-run, commit.
#
# Usage: platform/litellm/keys.sh            # all keys
#        ONLY=agent-hermes platform/litellm/keys.sh
set -euo pipefail
cd "$(dirname "$0")/../.."
S=secrets
# ports from .env (defaults match compose.yml)
envval() { grep -E "^$1=" .env 2>/dev/null | tail -1 | cut -d= -f2-; }
LPORT=$(envval LITELLM_PORT); URL=${LITELLM_URL:-http://127.0.0.1:${LPORT:-4000}}
MK=$(cat "$S/litellm_master_key")
# master key goes to curl via stdin config (-K -), never via argv: argv is visible in `ps`
auth() { printf 'header = "Authorization: Bearer %s"\n' "$MK"; }

mk() { # name  models(json)  budget$  rpm
  local name=$1 models=$2 budget=$3 rpm=$4 resp key
  local out="$S/vkey_$name"
  [ -n "${ONLY:-}" ] && [ "$name" != "$ONLY" ] && return 0
  if [ -s "$out" ]; then
    key=$(cat "$out")
    resp=$(auth | curl -sS -K - -X POST "$URL/key/update" -H "Content-Type: application/json" \
      --data-binary @<(printf '%s' "{\"key\":\"$key\",\"models\":$models,\"rpm_limit\":$rpm,\"metadata\":{\"owner\":\"$name\"}}"))
    printf '%s' "$resp" | grep -q '"error"' && { echo "  $name: update ERROR: ${resp:0:200}"; return 1; }
    echo "  $name: exists, models/rpm synced"; return
  fi
  resp=$(auth | curl -sS -K - -X POST "$URL/key/generate" -H "Content-Type: application/json" \
    --data-binary @<(printf '%s' "{\"key_alias\":\"$name\",\"models\":$models,\"max_budget\":$budget,\"budget_duration\":\"30d\",\"rpm_limit\":$rpm,\"metadata\":{\"owner\":\"$name\"}}"))
  key=$(printf '%s' "$resp" | python3 -c 'import sys,json;print(json.load(sys.stdin)["key"])' 2>/dev/null) \
    || { echo "  $name: ERROR: ${resp:0:200}"; return 1; }
  ( umask 022; printf '%s' "$key" > "$out" )
  echo "  $name: created → $out (\$$budget / 30 days, $rpm rpm)"
}

echo "virtual keys:"
#  name           allowed aliases                                                       $/30d  rpm
mk orchestrator  '["all-proxy-models"]'                                                   20   120
mk agent-hermes  '["brain-gpt","brain-deepseek","bulk","bulk-lite","bulk-free","embed"]'  10    60
mk agent-dsh     '["brain-deepseek","brain-deepseek-reasoner","code-fallback","bulk-free"]' 10  60
echo "done. Restart the app to pick up vkey_orchestrator: docker compose up -d app"
