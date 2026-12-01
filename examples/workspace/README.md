# Example workspace ("canon")

A sample of the git repository the app reads agents and projects from (`CANON_DIR`).
`calendar/demo_seed.py` copies it into `data/app/workspace` and makes it a git repo.
For your own team keep this repository separately and clone it read-only into `CANON_DIR`.

- `Agents/ROSTER.md` — table "Сейчас": one row per agent (wrapper: Claude Code / Hermes / Harness).
- `Agents/CHARACTERS.md` — names, nicknames and one-line legends by role.
- `Projects/<name>/BRIEF.md` — YAML header (`project:` is required) and section `## 1. Зачем проект`.
