# Architecture

Zvezdochot is designed for one owner, one VM and a handful of agents. Every decision below
trades generality for something you can reason about at 2 a.m.

## Components

| Component | Role | Listens on |
|---|---|---|
| **Max Squad app** (`app/`) | FastAPI backend + static UI. Chat with the orchestrator and agents, calendar, goals map, library, approvals, outbox/inbox, analytics, office view | `127.0.0.1:8090` |
| **LiteLLM** (`platform/litellm/`) | The only path to model providers. Aliases, per-key budgets and allow-lists, spend log | `127.0.0.1:4000`, `litellm:4000` on the `agents` network |
| **Postgres 16 + pgvector** | App data (`platform` DB), LiteLLM data (`litellm` DB), embeddings for memory | `127.0.0.1:5432` |
| **Redis** | Rate limits, notification queue, short-lived state | `127.0.0.1:6379` |
| **Calendar** (`calendar/`) | The plan as YAML files + `cal` CLI. The app reads it only through `cal` | files |
| **Claude Code CLI** | Optional chat backend for the orchestrator ("Archie"), tools disabled | process |

## Trust boundaries

```mermaid
flowchart TB
  subgraph internet[Internet]
    owner([Owner])
    prov[(Model providers)]
  end
  subgraph edge[Identity proxy + tunnel]
    access[Cloudflare Access or similar]
  end
  subgraph vm[VM — only SSH open]
    app[app]
    gw[LiteLLM]
    db[(Postgres / Redis)]
    subgraph agentnet[agents network — internal]
      ag[agents]
    end
  end
  owner --> access --> app
  app --> db
  app --> gw
  ag --> gw
  gw --> prov
```

1. **Nothing is exposed directly.** All services bind to loopback; the only way in is a tunnel
   with an identity proxy in front. The app re-verifies the proxy's JWT (signature, issuer,
   audience, e-mail allow-list) so a misconfigured route fails closed.
2. **Provider keys live in one container.** `entrypoint.sh` turns `/run/secrets/*` into env vars
   inside LiteLLM only. The app and agents hold *virtual* keys that can be revoked and capped.
3. **Agents reach the gateway and nothing else.** The `agents` network is `internal: true`.
   For host-network agents, `deploy/firewall/agent-egress-guard.nft` rejects loopback and
   private ranges for that uid at the kernel level.
4. **Irreversible actions need a human.** Agents create approval items and outbox drafts; the
   owner approves in the UI. Outgoing mail has a daily ceiling.
5. **Secrets are files.** systemd `LoadCredential` or compose secrets; never env vars of the app,
   never argv (they show in `ps`), never printed — `set-secret.sh` echoes only the length.

## Data flow of a chat message

1. The owner writes in a thread; the app stores it and builds a context block: today's calendar
   (`cal today --json`), the project card, project memory (pgvector recall + rerank).
2. If the thread is in **Plan** mode, the text from `prompts/_shared/modes.md` is prepended and
   tools are off; in **Act** mode the agent works to the result.
3. Route: Claude Code CLI (subscription) → on a limit error, LiteLLM `FALLBACK_MODEL`. Every
   answer records which route and model produced it.
4. Files an agent drops into its outbox become library cards and approval items.

## Why not …

- **Kubernetes / a queue / microservices** — one VM, one owner. Compose and systemd are enough
  and are debuggable with `docker logs`.
- **A database for the plan** — YAML in git gives diffs, blame and conflict-free edits by
  several agents (one file per day).
- **Agents calling providers directly** — no budget, no attribution, keys sprinkled everywhere.
