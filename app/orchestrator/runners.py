"""Запуск контейнерных агентов: боты Hermes (по профилям) и dsh.

Один обмен = один процесс `docker exec` в контейнере агента. Приложение работает
от ubuntu (группа docker), поэтому exec доступен без sudo. Промт уходит агенту
через окружение exec-процесса: это текст чата, не секрет; ключи агентов живут
в их собственных конфигах и здесь не появляются.

Hermes (с 07.09.2026): каждый бот — свой профиль `hermes-<роль>` в контейнере
(`hermes -p <id> chat -Q -q …`), не default. Модель задаёт config.yaml профиля
(её ставит Арчи; в приложении не показывается и не меняется — решение 04.09).
Команда идёт от пользователя hermes (uid 10000): `docker exec` входит root,
а профили и их сессии принадлежат hermes. Сессии — `--resume <id>` внутри профиля.

dsh: модель — алиас LiteLLM из настройки обёртки (agents.py), оверлей
/data/overrides/<алиас>.yml; headless-сессий dsh не даёт, историю подкладывает
chat.py блоком. Провайдер оверлеев — `litellm` (llm-pi-ai из settings.yaml оболочки);
переходный `deepseek-official` снят 09.09.2026 вместе с секцией llm-deepseek.

Режим ветки (чат v1.5): в Plan запрет на выполнение обеспечивается не только
текстом промта — у Hermes снимаются все инструменты (`--toolsets none`), у dsh
песочница переводится в read-only (`DSH_PERMISSION_MODE=read-only`).
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from dataclasses import dataclass

from . import agents

log = logging.getLogger("orchestrator.runners")

AGENT_TIMEOUT_S = 420          # потолок на один ответ агента (у них есть инструменты)
_MAX_PARALLEL = 2              # одновременных агентских процессов на весь хост
_slots = asyncio.Semaphore(_MAX_PARALLEL)

_ANSI = re.compile(r"\x1b\[[0-9;]*m")

# Идентификаторы попадают в shell-команду — только безопасный алфавит.
_SESSION_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_PROFILE_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

# Строки служебного шума hermes, которые не являются ответом.
_HERMES_NOISE = re.compile(
    r"^(⚠|WARNING|INFO|DEBUG|ERROR)\b|Deprecated \.env|Move to config\.yaml|"
    r"Then remove the old entries|TERMINAL_CWD=|^Warning: Unknown toolsets"
)


class RunnerError(RuntimeError):
    pass


@dataclass(slots=True)
class RunResult:
    text: str
    session_id: str | None = None


async def _exec(argv: list[str], timeout: int = AGENT_TIMEOUT_S) -> tuple[str, str]:
    async with _slots:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise RunnerError(f"агент не ответил за {timeout} с") from None
    stdout = out.decode("utf-8", "replace")
    stderr = err.decode("utf-8", "replace")
    if proc.returncode != 0:
        detail = (stderr.strip() or stdout.strip())[:400]
        raise RunnerError(f"процесс агента завершился с кодом {proc.returncode}: {detail}")
    return stdout, stderr


async def _run_hermes(agent: dict, prompt: str, session_id: str | None,
                      mode: str | None = None) -> RunResult:
    profile = agent.get("profile") or ""
    if not _PROFILE_ID.match(profile):
        raise RunnerError(f"у бота «{agent.get('title')}» нет профиля Hermes")
    # cd /tmp: hermes пишет служебные файлы в cwd, а корень контейнера от hermes не пишется.
    cmd = f"cd /tmp && exec hermes -p {profile} chat -Q -q \"$HERMES_QUERY\""
    if mode == "plan":
        cmd += " --toolsets none"
    if session_id and _SESSION_ID.match(session_id):
        cmd += f" --resume {session_id}"
    argv = ["docker", "exec", "-u", "hermes", "-e", f"HERMES_QUERY={prompt}",
            "hermes", "sh", "-c", cmd]
    stdout, stderr = await _exec(argv)
    out = _ANSI.sub("", stdout)

    session = None
    lines = []
    # session_id hermes печатает отдельной строкой; ищем и в stdout, и в stderr.
    for line in (out + "\n" + _ANSI.sub("", stderr)).splitlines():
        m = re.match(r"^session_id:\s*(\S+)", line.strip())
        if m:
            session = m.group(1)
    for line in out.splitlines():
        s = line.strip()
        if re.match(r"^session_id:\s*\S+", s) or _HERMES_NOISE.search(s):
            continue
        lines.append(line)
    text = "\n".join(lines).strip()
    if not text:
        raise RunnerError("hermes вернул пустой ответ")
    return RunResult(text, session)


async def _model_of(agent: dict, model: str | None) -> str:
    """Алиас dsh для запуска: выбранный или дефолт обёртки. Только из списка;
    конкретный ID сводится к алиасу живьём через /model/info."""
    allowed = agent.get("models") or []
    picked = model or agent.get("default_model")
    if picked in allowed:
        return picked
    try:
        from . import models as models_mod
        resolves = {m["id"]: m.get("resolves_to") for m in
                    await models_mod.model_info_catalogue()}
    except Exception:
        resolves = {}
    for alias in allowed:
        if resolves.get(alias) == picked:
            return alias
    raise RunnerError(
        f"модель «{picked}» недоступна агенту {agent.get('title')}; "
        f"доступны: {', '.join(allowed)}"
    )


async def _dsh_dynamic_overlay(model: str | None) -> str:
    """Оверлей для модели без алиас-эквивалента — смысл dsh как стенда.
    ID сверяется с живым /model/info; имя файла — хэш, а не сам ID."""
    from . import models as models_mod
    known = {m["id"] for m in await models_mod.model_info_catalogue()}
    if not model or model not in known:
        raise RunnerError(f"модели «{model}» нет в /model/info шлюза")
    name = "gen-" + hashlib.sha1(model.encode()).hexdigest()[:16] + ".yml"
    body = ("- id: agent-default-model\n"
            "  config:\n"
            "    provider: litellm\n"
            f"    model: {model}\n"
            "    reasoningEffort: \"off\"\n")
    argv = ["docker", "exec", "-e", f"DSH_OVERLAY={body}", "dsh", "sh", "-c",
            f"printf '%s' \"$DSH_OVERLAY\" > /data/overrides/{name}"]
    await _exec(argv, timeout=30)
    return f"/data/overrides/{name}"


async def _run_dsh(agent: dict, prompt: str, model: str | None,
                   mode: str | None = None) -> RunResult:
    try:
        picked = await _model_of(agent, model)
        patch = f"/data/overrides/{picked}.yml"
    except RunnerError:
        patch = await _dsh_dynamic_overlay(model)
    cmd = ("cd /data/workspace && exec dsh --profile headless "
           f"--patch {patch} \"$DSH_QUERY\"")
    env = ["-e", f"DSH_QUERY={prompt}"]
    if mode == "plan":
        env += ["-e", "DSH_PERMISSION_MODE=read-only"]
    argv = ["docker", "exec", *env, "dsh", "sh", "-c", cmd]
    stdout, _ = await _exec(argv)
    text = _ANSI.sub("", stdout).strip()
    if not text:
        raise RunnerError("dsh вернул пустой ответ")
    return RunResult(text, None)


_WRAPPERS = ("hermes", "dsh")


def has_runner(agent_id: str) -> bool:
    a = agents.get(agent_id) or {}
    return a.get("wrapper") in _WRAPPERS


async def run(agent_id: str, prompt: str, model: str | None,
              session_id: str | None, mode: str | None = None) -> RunResult:
    a = agents.get(agent_id)
    if a is None or a.get("wrapper") not in _WRAPPERS:
        raise RunnerError(f"для агента «{agent_id}» нет исполнителя")
    if a["wrapper"] == "hermes":
        return await _run_hermes(a, prompt, session_id, mode)
    return await _run_dsh(a, prompt, model, mode)
