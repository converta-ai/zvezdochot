#!/bin/sh
# Reads secrets from /run/secrets and starts LiteLLM. Provider keys exist as env vars
# only inside this container — nothing else in the stack ever sees them.
set -e
r() { [ -f "/run/secrets/$1" ] && tr -d '\r\n' < "/run/secrets/$1" || echo ""; }
export LITELLM_MASTER_KEY="$(r litellm_master_key)"
export LITELLM_SALT_KEY="$(r litellm_salt_key)"
export DATABASE_URL="postgresql://litellm:$(r pg_litellm_password)@postgres:5432/litellm"
export ANTHROPIC_API_KEY="$(r anthropic_api_key)"
export DEEPSEEK_API_KEY="$(r deepseek_api_key)"
export OPENROUTER_API_KEY="$(r openrouter_api_key)"
export GEMINI_API_KEY="$(r gemini_api_key)"
export VOYAGE_API_KEY="$(r voyage_api_key)"
exec litellm --config /app/config.yaml --host 0.0.0.0 --port 4000
