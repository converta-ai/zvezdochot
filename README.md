# Zvezdochot

**A self-hosted control room for a small squad of AI agents.**
One LLM gateway with a budget per agent, a human approval queue, a shared calendar
the agents work from, a file library, and a web app — *Max Squad* — where you talk to
the orchestrator and watch the squad work. Built to run on a single 4-core ARM VM.

[English](#what-it-is) · [Русский](#русский) · [Українська](#українська)

---

## What it is

Most "agent platforms" give agents more autonomy. Zvezdochot is about the opposite
problem: **keeping a handful of agents useful, cheap and accountable** when you are the
only human in the loop.

- **One gateway, one bill.** Every model call — from agents, scripts and the app — goes
  through [LiteLLM](https://github.com/BerriAI/litellm). Agents call *aliases*
  (`brain-claude`, `bulk`, `embed`…), never provider model IDs, and each agent has its own
  virtual key with a monthly budget and an allow-list of aliases. Provider keys exist only
  inside the gateway container.
- **Plan / Act per thread.** In *Plan* an agent may only think and ask; in *Act* it works to
  the result. Anything irreversible — sending, publishing, deleting, spending — lands in the
  approval queue instead of happening.
- **The calendar is the source of priorities.** A plain-YAML plan (`calendar/`) with a CLI
  that validates invariants (an agent's task must name who accepts it, no work on days off,
  hours per day are capped). Agents read "today" before they start and report into it.
- **Approvals, outbox, library.** Agents hand in files; the app turns them into library cards
  and approval items. Outgoing e-mail is a draft until you approve it, with a daily cap.
- **An office you can watch.** An illustrated office where each agent sits at its desk and walks
  over when it gets a task. Purely a view of real state — no fake activity.
- **Security by default.** Everything binds to `127.0.0.1`; publish it through a tunnel with an
  identity proxy. The app verifies the Cloudflare Access JWT itself as a second lock. Secrets
  are files (systemd `LoadCredential` / compose secrets), never environment variables. An
  nftables template keeps host-network agents away from loopback and private networks.

## Screenshots

All data below is the synthetic demo from `calendar/demo_seed.py` and `examples/workspace`.

![The office: agents at their desks, the star board fed by real task ratings](docs/screenshots/office.gif)

| | |
|---|---|
| ![Calendar, day view](docs/screenshots/calendar-day.png) | ![My agents](docs/screenshots/agents.png) |
| **Calendar** — the plan the agents read before they start | **My agents** — roster from the workspace repo |
| ![Outbox draft waiting for approval](docs/screenshots/mail.png) | ![Goals map](docs/screenshots/goals-map.png) |
| **Mail** — an agent's draft; only the owner can send | **Goals map** — goals → layers → nodes |
| ![Projects](docs/screenshots/projects.png) | ![Spend analytics](docs/screenshots/analytics.png) |
| **Projects** — cards from `BRIEF.md` files | **Analytics** — model spend from LiteLLM |

## Architecture

```mermaid
flowchart LR
  you([You<br/>browser / phone PWA]) -->|tunnel + identity proxy| app

  subgraph host[Single VM]
    app[Max Squad app<br/>FastAPI + vanilla JS]
    cal[(calendar/<br/>YAML + cal CLI)]
    pg[(Postgres + pgvector)]
    redis[(Redis)]
    gw[LiteLLM gateway<br/>aliases · budgets · spend]
    subgraph agents[agents network · internal]
      a1[Agent A]
      a2[Agent B]
    end
    claude[Claude Code CLI<br/>optional]
  end

  app --> pg
  app --> redis
  app --> cal
  app -->|chat bridge| claude
  app -->|fallback / tools| gw
  a1 --> gw
  a2 --> gw
  a1 -. hand-ins .-> app
  gw --> providers[(Anthropic · DeepSeek ·<br/>OpenRouter · Gemini · Voyage)]
  app -. optional .-> tg[Telegram] & mail[Cloudflare Email]
```

More detail: [docs/architecture.md](docs/architecture.md).

## Quick start

Requirements: Docker with Compose v2, `openssl`, `curl`, `python3`. 4 GB RAM is enough
for the core stack.

```bash
git clone https://github.com/<you>/zvezdochot.git && cd zvezdochot
cp .env.example .env            # edit OWNER_NAME, TZ and APP_UID/APP_GID (= `id -u` / `id -g`)
scripts/init-secrets.sh         # random internal passwords + empty provider-key files
scripts/set-secret.sh deepseek_api_key      # at least one provider; input is hidden
docker compose up -d --wait postgres redis litellm     # LiteLLM needs ~1–2 min on first start
app/migrate.sh                  # app schema
platform/litellm/keys.sh        # per-agent virtual keys incl. vkey_orchestrator
docker compose build app
docker compose run --rm app python3 /srv/zvezdochot/calendar/demo_seed.py   # demo week, agents, projects
docker compose up -d app
scripts/check.sh                # free, read-only health check
```

Ports and memory limits come from `.env` (`*_PORT`, `*_MEM_LIMIT`). If Postgres, Redis or
LiteLLM already listen on the default ports on this host — or you run a second instance —
change the ports before `docker compose up`; the scripts read them from `.env` too.

To use the real thing instead of the demo, edit the YAML in `data/app/calendar/`
(see [calendar/README.md](calendar/README.md)) — or put it under git there, and every
`cal` write becomes a commit.

Open <http://127.0.0.1:8090>. On a remote server, use an SSH tunnel
(`ssh -L 8090:127.0.0.1:8090 server`) or publish it behind an identity-aware proxy and set
`ACCESS_*` in `.env`.

Optional pieces, each switched on by filling a value in `.env` or a file in `secrets/`:
Telegram notifications, outgoing mail via Cloudflare Email Sending, GA4 analytics, links to
your agents' own panels, live logs (`docker compose --profile logs up -d`).

### Chat bridge: Claude Code or LiteLLM

If the [Claude Code](https://docs.claude.com/en/docs/claude-code) CLI is installed for the
user running the app (host install, see `deploy/systemd/`), the orchestrator chat uses it with
tools disabled. Without the CLI — e.g. in the Docker image — the chat goes straight to the
LiteLLM alias in `FALLBACK_MODEL`, and every answer is labelled with the route it took.

### Agents

The app integrates with agents you run yourself: each one gets a LiteLLM key from
`platform/litellm/keys.sh`, joins the `agents` Docker network (internal, gateway only) and hands
in files through an outbox folder. If an agent has to live in the host network, install the
egress guard from [deploy/firewall/](deploy/firewall/).

## Repository layout

| Path | What |
|---|---|
| `app/` | Max Squad: FastAPI backend (`orchestrator/`), static UI (`web/`), SQL migrations |
| `calendar/` | `cal.py` (plan CLI with validation), `demo_seed.py`, templates |
| `platform/` | LiteLLM config and key scripts, Postgres init |
| `prompts/` | prompt texts the app injects (Plan / Act modes) |
| `scripts/` | secrets bootstrap, hidden secret input, health check |
| `deploy/` | systemd unit for a host install, nftables egress guard |

## Status

This is a working system extracted from a real single-owner deployment, not a framework.
The UI is in Russian; English UI strings are welcome as a contribution. Expect to read code.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Security issues: [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE).

---

## Русский

**Zvezdochot** — пульт для небольшой команды ИИ-агентов на одном сервере. Все вызовы моделей
идут через LiteLLM: у каждого агента свой ключ, бюджет и список разрешённых алиасов. Агенты
работают по календарю в YAML, сдают файлы в библиотеку, а всё необратимое (отправка, публикация,
удаление, траты) уходит в очередь утверждений человеку. Приложение *Max Squad* — чат с
оркестратором (режимы «План» и «Действие»), календарь, карта целей, библиотека, почта,
аналитика расходов и «офис», где видно, кто из агентов чем занят.

Быстрый старт — раздел [Quick start](#quick-start) выше: `.env.example` → `.env`,
`scripts/init-secrets.sh`, ключ провайдера через `scripts/set-secret.sh`, затем
`docker compose up -d`. Интерфейс приложения на русском.

## Українська

**Zvezdochot** — пульт для невеликої команди ШІ-агентів на одному сервері. Усі виклики моделей
проходять через LiteLLM: кожен агент має власний ключ, бюджет і перелік дозволених аліасів.
Агенти працюють за календарем у YAML, здають файли до бібліотеки, а все незворотне (надсилання,
публікація, видалення, витрати) потрапляє до черги затверджень людині. Застосунок *Max Squad* —
чат з оркестратором (режими «План» і «Дія»), календар, мапа цілей, бібліотека, пошта,
аналітика витрат і «офіс», де видно, хто з агентів чим зайнятий.

Швидкий старт — розділ [Quick start](#quick-start) вище: `.env.example` → `.env`,
`scripts/init-secrets.sh`, ключ провайдера через `scripts/set-secret.sh`, потім
`docker compose up -d`. Інтерфейс застосунку — російською.
