"""Settings and secrets.

Everything that describes *your* infrastructure (paths, hosts, Cloudflare IDs, e-mail
sender, Telegram chat) comes from environment variables — see `.env.example` in the
repository root. Defaults are chosen so the app starts locally without Cloudflare,
Telegram or e-mail configured; the corresponding features simply report "not configured".

Secrets are never read from the environment. They are files:
  * under systemd — `LoadCredential=` puts them into $CREDENTIALS_DIRECTORY (0400);
  * under Docker  — compose `secrets:` mounts them into /run/secrets;
  * otherwise     — the directory from $SECRETS_DIR (default: <repo>/secrets).
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _path(name: str, default: Path | str) -> Path:
    return Path(_env(name, str(default))).expanduser()


def _int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


def _list(name: str, default: str = "") -> tuple[str, ...]:
    return tuple(x.strip() for x in _env(name, default).split(",") if x.strip())


# --------------------------------------------------------------------- paths
ORCHESTRATOR_ROOT = _path("ORCHESTRATOR_ROOT", _REPO)
DATA_DIR = _path("DATA_DIR", ORCHESTRATOR_ROOT / "data")
CALENDAR_DIR = _path("CALENDAR_DIR", DATA_DIR / "calendar")   # YAML data of the plan
PROMPTS_DIR = _path("PROMPTS_DIR", ORCHESTRATOR_ROOT / "prompts")
CAL_BIN = _env("CAL_BIN", str(ORCHESTRATOR_ROOT / "calendar" / "cal.py"))
CLAUDE_BIN = _env("CLAUDE_BIN", "claude")          # Claude Code CLI; optional
WEB_DIR = _path("WEB_DIR", ORCHESTRATOR_ROOT / "app" / "web")

# Library: files live on disk, the database only keeps a card and a path.
LIBRARY_DIR = _path("LIBRARY_DIR", DATA_DIR / "library")
LIBRARY_MAX_BYTES = 200 * 1024 * 1024

# Canon — a read-only git clone of your "workspace" repo (agent roster, project cards).
# Optional: without it the app shows an honest empty state.
CANON_DIR = _path("CANON_DIR", DATA_DIR / "workspace")
CANON_PULL_TIMEOUT_S = 60

# Agents: where their hand-ins (outbox) and working folders live on the host.
AGENTS_DIR = _path("AGENTS_DIR", DATA_DIR / "agents")
OUTBOX_DIR = _path("OUTBOX_DIR", AGENTS_DIR / "shared" / "outbox")
FILES_TRASH_DIR = _path("FILES_TRASH_DIR", AGENTS_DIR / "shared" / ".trash")
FILES_TRASH_DAYS = 30
FILES_MAX_BYTES = 200 * 1024 * 1024
FILES_TEXT_MAX_BYTES = 2 * 1024 * 1024
# Optional link to a browser IDE (e.g. code-server) for the "Server" button. Empty = no button.
CODE_SERVER_URL = _env("CODE_SERVER_URL")
# Optional links on the "Services" screen: name=url,name=url. Empty = no links.
SERVICE_LINKS = dict(
    item.split("=", 1) for item in _list("SERVICE_LINKS") if "=" in item
)

# Working directory for headless chat sessions. Intentionally empty and outside the repo.
CHAT_CWD = Path(os.environ.get("STATE_DIRECTORY", str(DATA_DIR / "chat")).split(":")[0])

LISTEN_HOST = _env("LISTEN_HOST", "127.0.0.1")
LISTEN_PORT = _int("LISTEN_PORT", 8090)

LITELLM_URL = _env("LITELLM_URL", "http://127.0.0.1:4000")
REDIS_HOST = _env("REDIS_HOST", "127.0.0.1")
PG_HOST = _env("PG_HOST", "127.0.0.1")
REDIS_URL_TEMPLATE = f"redis://:{{password}}@{REDIS_HOST}:6379/1"
PG_DSN_TEMPLATE = f"postgresql://platform:{{password}}@{PG_HOST}:5432/platform"

TIMEZONE = _env("TZ", "UTC")
OWNER_NAME = _env("OWNER_NAME", "Owner")       # how the human owner is called in the UI

# --------------------------------------------------------- Cloudflare Access
# Second lock behind Cloudflare Access on the tunnel route. Both values come from the
# Zero Trust application card: team domain (<team>.cloudflareaccess.com) and the
# Application Audience (AUD) tag. While empty, the app reports "not configured" in
# /health — run it on 127.0.0.1 only in that case.
ACCESS_TEAM_DOMAIN = _env("ACCESS_TEAM_DOMAIN")
ACCESS_AUD = _env("ACCESS_AUD")
ACCESS_ALLOWED_EMAILS = _list("ACCESS_ALLOWED_EMAILS")
ACCESS_HEADER = "Cf-Access-Jwt-Assertion"
# Paths exempt from the Access check: health probes and agent endpoints that are
# protected by `notify_token` instead (agents cannot present an Access JWT).
ACCESS_EXEMPT_PREFIXES = ("/health", "/notify", "/agent/", "/inbox")

# ------------------------------------------------------------ outgoing mail
# Cloudflare Email Sending (REST). The account ID is an identifier, not a credential;
# access is granted by the `cloudflare_email_token` secret. Empty = mail disabled.
CF_ACCOUNT_ID = _env("CF_ACCOUNT_ID")
CF_EMAIL_SEND_URL = (f"https://api.cloudflare.com/client/v4/accounts/"
                     f"{CF_ACCOUNT_ID}/email/sending/send")

MAIL_FROM_ADDRESS = _env("MAIL_FROM_ADDRESS")
MAIL_FROM_NAME = _env("MAIL_FROM_NAME", OWNER_NAME)
MAIL_REPLY_TO = _env("MAIL_REPLY_TO", MAIL_FROM_ADDRESS)
MAIL_SITE_URL = _env("MAIL_SITE_URL")
MAIL_SIGNATURE_NAME = _env("MAIL_SIGNATURE_NAME", OWNER_NAME)
MAIL_TEMPLATES_DIR = _path("MAIL_TEMPLATES_DIR", ORCHESTRATOR_ROOT / "templates" / "mail")
# Safety valve: a bug or a looping agent must not burn the domain's reputation.
MAIL_DAILY_LIMIT = _int("MAIL_DAILY_LIMIT", 20)
MAIL_MAX_MESSAGE_BYTES = 5 * 1024 * 1024
MAIL_SEND_TIMEOUT_S = 30

# ------------------------------------------------------------------ Telegram
TELEGRAM_API = "https://api.telegram.org"
TELEGRAM_OWNER_CHAT_ID = _env("TELEGRAM_OWNER_CHAT_ID")   # empty = notifications only in the app
TELEGRAM_MAX_ATTEMPTS = 5

# ------------------------------------------------------- Google Analytics 4
# property_id=label pairs; empty = the GA4 block is hidden.
GA4_PROPERTIES = dict(
    item.split("=", 1) for item in _list("GA4_PROPERTIES") if "=" in item
)

# --------------------------------------------------------------------- bridge
BRIDGE_MAX_PARALLEL = _int("BRIDGE_MAX_PARALLEL", 2)   # concurrent `claude -p` processes
BRIDGE_TIMEOUT_S = _int("BRIDGE_TIMEOUT_S", 180)
CHAT_RATE_PER_MINUTE = _int("CHAT_RATE_PER_MINUTE", 12)
# LiteLLM alias used when the Claude Code subscription is exhausted or the CLI is absent.
FALLBACK_MODEL = _env("FALLBACK_MODEL", "brain-deepseek")
# Models understood by `claude --model` for the "Primary" position.
ARCHIE_CLAUDE_MODELS = (("fable", "Fable"), ("opus", "Opus"), ("sonnet", "Sonnet"))

_FALLBACK_SECRETS_DIR = _path("SECRETS_DIR", ORCHESTRATOR_ROOT / "secrets")


class SecretMissing(RuntimeError):
    pass


@lru_cache(maxsize=None)
def secret(name: str) -> str:
    """Secret value by file name. Never log or print it."""
    candidates = []
    for env in ("CREDENTIALS_DIRECTORY",):
        if os.environ.get(env):
            candidates.append(Path(os.environ[env]) / name)
    candidates.append(Path("/run/secrets") / name)
    candidates.append(_FALLBACK_SECRETS_DIR / name)
    for path in candidates:
        try:
            value = path.read_text(encoding="utf-8").strip()
        except (FileNotFoundError, PermissionError, NotADirectoryError):
            continue
        if value:
            return value
    raise SecretMissing(f"secret {name} is not available")


def has_secret(name: str) -> bool:
    try:
        secret(name)
        return True
    except SecretMissing:
        return False
