#!/bin/bash
# Apply app schema migrations to the `platform` database.
# Runs as the postgres superuser inside the compose service: the `platform` role has
# statement_timeout=5s, and index builds would be cut off under it.
# Idempotent: applies only what is missing from schema_migrations.
# Usage:  app/migrate.sh [--dry-run]
#         app/migrate.sh --down <version>   # roll back the last applied version
# Rollback scripts live in migrations/down/<version>.sql; rollback and unmarking run
# in one transaction.
set -euo pipefail
cd "$(dirname "$0")/.."
DIR=app/migrations
DB=platform
DRY=${1:-}
PSQL=(docker compose exec -T postgres psql -U postgres -d "$DB" -v ON_ERROR_STOP=1)

psql_q() { "${PSQL[@]}" -tAc "$1"; }

psql_q "create table if not exists schema_migrations (
          version text primary key,
          applied_at timestamptz not null default now())" >/dev/null

if [ "$DRY" = "--down" ]; then
  v=${2:-}
  [ -n "$v" ] || { echo "нужна версия: $0 --down <версия>"; exit 1; }
  [ -s "$DIR/down/$v.sql" ] || { echo "нет скрипта отката $DIR/down/$v.sql"; exit 1; }
  last=$(psql_q "select version from schema_migrations order by version desc limit 1")
  [ "$last" = "$v" ] || { echo "откатывать можно только последнюю применённую: $last"; exit 1; }
  {
    echo "begin;"
    cat "$DIR/down/$v.sql"
    echo "delete from schema_migrations where version='$v';"
    echo "commit;"
  } | "${PSQL[@]}" -q
  echo "  откачена: $v"
  exit 0
fi

applied=0 skipped=0
for f in "$DIR"/*.sql; do
  v=$(basename "$f" .sql)
  if [ "$(psql_q "select count(*) from schema_migrations where version='$v'")" != "0" ]; then
    echo "  уже применена: $v"; skipped=$((skipped+1)); continue
  fi
  if [ "$DRY" = "--dry-run" ]; then
    echo "  будет применена: $v"; continue
  fi
  # Миграция и отметка о ней — одной транзакцией: частично применённой не останется.
  {
    echo "begin;"
    cat "$f"
    echo "insert into schema_migrations (version) values ('$v');"
    echo "commit;"
  } | "${PSQL[@]}" -q
  echo "  применена: $v"; applied=$((applied+1))
done

echo "итог: применено $applied, пропущено $skipped"
