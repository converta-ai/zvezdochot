# Max Squad app (FastAPI). Build from the repository root: docker compose build app
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    ORCHESTRATOR_ROOT=/srv/zvezdochot \
    STATE_DIRECTORY=/data/chat \
    HOME=/tmp

RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /srv/zvezdochot
COPY app/requirements.txt app/requirements.txt
RUN pip install --no-cache-dir -r app/requirements.txt

COPY app/orchestrator app/orchestrator
COPY app/web app/web
COPY calendar calendar
COPY prompts prompts
COPY templates templates
COPY examples examples

WORKDIR /srv/zvezdochot/app
EXPOSE 8090
CMD ["uvicorn", "orchestrator.main:app", "--host", "0.0.0.0", "--port", "8090", \
     "--no-server-header", "--proxy-headers"]
