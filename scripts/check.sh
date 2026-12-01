#!/bin/bash
# Free, read-only health check of the stack. No model calls, no secrets printed.
set -uo pipefail
cd "$(dirname "$0")/.."
fail=0
ok()   { printf '  OK    %s\n' "$1"; }
bad()  { printf '  FAIL  %s\n' "$1"; fail=1; }

echo "--- containers ---"
docker compose ps --format 'table {{.Service}}\t{{.Status}}'
for s in postgres redis litellm app; do
  st=$(docker compose ps --format '{{.Health}}' "$s" 2>/dev/null)
  [ "$st" = "healthy" ] && ok "$s healthy" || bad "$s: ${st:-not running}"
done

echo "--- postgres ---"
if docker compose exec -T postgres psql -U postgres -d platform -tAc \
     "select extname from pg_extension where extname='vector'" 2>/dev/null | grep -q vector; then
  ok "database platform with pgvector"
else bad "pgvector missing in database platform"; fi
n=$(docker compose exec -T postgres psql -U postgres -d platform -tAc \
     "select count(*) from schema_migrations" 2>/dev/null | tr -d ' ')
[ -n "$n" ] && [ "$n" -gt 0 ] && ok "app migrations applied: $n" || bad "no migrations — run app/migrate.sh"

echo "--- litellm ---"
lport=$(grep -E '^LITELLM_PORT=' .env 2>/dev/null | cut -d= -f2); lport=${lport:-4000}
curl -fsS -m 5 "http://127.0.0.1:$lport/health/liveliness" >/dev/null && ok "gateway alive" || bad "gateway not answering"

echo "--- app ---"
port=$(grep -E '^APP_PORT=' .env 2>/dev/null | cut -d= -f2); port=${port:-8090}
if body=$(curl -fsS -m 5 "http://127.0.0.1:$port/health"); then
  ok "app /health"
  printf '%s' "$body" | python3 -c 'import sys,json
d=json.load(sys.stdin)
for k,v in d.items():
    if isinstance(v,dict) and "ok" in v: print("        %-10s %s" % (k, "ok" if v["ok"] else v.get("detail") or v.get("mode") or "not configured"))' 2>/dev/null
else bad "app not answering on 127.0.0.1:$port"; fi

echo "--- secrets dir ---"
perm=$(stat -c %a secrets 2>/dev/null)
[ "$perm" = "700" ] && ok "secrets/ is 0700" || bad "secrets/ permissions are ${perm:-missing}, expected 700"
git check-ignore -q secrets/x 2>/dev/null && ok "secrets/ ignored by git" || bad "secrets/ is NOT git-ignored"

exit $fail
