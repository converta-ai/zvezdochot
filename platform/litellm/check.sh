#!/bin/bash
# LiteLLM check WITH real model calls (a few tokens per alias — costs a fraction of a cent).
# Use when something is wrong with models; for a free check use scripts/check.sh.
set -uo pipefail
cd "$(dirname "$0")/../.."
# ports from .env (defaults match compose.yml)
envval() { grep -E "^$1=" .env 2>/dev/null | tail -1 | cut -d= -f2-; }
LPORT=$(envval LITELLM_PORT); URL=${LITELLM_URL:-http://127.0.0.1:${LPORT:-4000}}
MK=$(cat secrets/litellm_master_key)
auth() { printf 'header = "Authorization: Bearer %s"\n' "$MK"; }
echo "--- liveliness ---"; curl -s "$URL/health/liveliness"; echo
echo "--- aliases ---"
auth | curl -s -K - "$URL/v1/models" | python3 -c 'import sys,json;print(", ".join(sorted(m["id"] for m in json.load(sys.stdin)["data"])))'
echo "--- provider health (may take ~20 s) ---"
auth | curl -s -K - "$URL/health" | python3 -c '
import sys,json;d=json.load(sys.stdin)
print("healthy:",d.get("healthy_count"),"unhealthy:",d.get("unhealthy_count"))
for m in d.get("unhealthy_endpoints",[]): print("  x",m.get("model"),"->",str(m.get("error",""))[:120])'
if [ -s secrets/vkey_agent-dsh ]; then
  K=$(cat secrets/vkey_agent-dsh)
  kauth() { printf 'header = "Authorization: Bearer %s"\n' "$K"; }
  echo "--- isolation: agent-dsh -> bulk (not in its list, expect a refusal) ---"
  kauth | curl -s -K - "$URL/v1/chat/completions" -H "Content-Type: application/json" \
    -d '{"model":"bulk","messages":[{"role":"user","content":"hi"}],"max_tokens":5}' \
    | python3 -c 'import sys,json;d=json.load(sys.stdin);e=d.get("error");print("OK: refused ->",str(e.get("message",e))[:100]) if e else print("BAD: request went through")'
fi
