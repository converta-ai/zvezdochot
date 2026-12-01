# Contributing

Thanks for looking! Zvezdochot is small and opinionated; the fastest way to a merged PR:

1. **Open an issue first** for anything bigger than a typo, so we agree on the approach.
2. **Keep the house rules:**
   - every model call goes through a LiteLLM *alias*, never a provider model ID in code;
   - no secrets in env vars, argv, logs or the repo — files only (see `scripts/set-secret.sh`);
   - **no dead UI:** every button, link or clickable element must do something real. If a
     feature is not configured, hide the control and show an honest empty state;
   - configuration that describes *your* infrastructure goes to `.env.example`, not code.
3. **Check before you push:**
   ```bash
   python3 -m compileall -q app/orchestrator calendar
   docker compose config --quiet
   scripts/check.sh            # on a running stack
   ```
4. **Migrations** are append-only: add `app/migrations/NNN_name.sql` (and `down/NNN_name.sql`
   if it can be reverted); never edit an applied one.
5. Commit messages: imperative mood, one topic per commit.

The UI is in Russian today. English (and Ukrainian) UI strings are a very welcome
contribution — please keep both languages in one place rather than scattering ifs.

By contributing you agree that your contribution is licensed under the MIT License.
