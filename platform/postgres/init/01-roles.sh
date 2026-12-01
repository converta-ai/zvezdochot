#!/bin/bash
set -euo pipefail
P_PLATFORM=$(cat /run/secrets/pg_platform_password)
P_LITELLM=$(cat /run/secrets/pg_litellm_password)

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres <<EOSQL
  CREATE ROLE platform LOGIN PASSWORD '$P_PLATFORM';
  CREATE ROLE litellm  LOGIN PASSWORD '$P_LITELLM';

  CREATE DATABASE platform OWNER platform;
  CREATE DATABASE litellm  OWNER litellm;

  REVOKE CONNECT ON DATABASE postgres, platform, litellm FROM PUBLIC;
  GRANT  CONNECT ON DATABASE platform TO platform;
  GRANT  CONNECT ON DATABASE litellm  TO litellm;
EOSQL

for db in platform; do
  psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$db" <<EOSQL
    CREATE EXTENSION IF NOT EXISTS vector;
    CREATE EXTENSION IF NOT EXISTS pg_trgm;
EOSQL
done
echo ">>> roles, databases and extensions created"

# statement_timeout: только прикладной роли platform.
# Роль litellm намеренно без лимита — она гоняет миграции Prisma, которые 5 секунд
# убьют, и выглядеть это будет как «контейнер не стартует». Отклонение — в decision-log.
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres <<EOSQL
  ALTER ROLE platform SET statement_timeout = '5s';
EOSQL
echo ">>> statement_timeout=5s set for role platform"
