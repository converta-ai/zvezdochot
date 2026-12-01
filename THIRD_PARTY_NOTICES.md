# Third-party notices

Bundled so the PWA works offline:

| Path | Component | License |
|---|---|---|
| `app/web/fonts/*.woff2` | [Inter](https://github.com/rsms/inter) (latin + cyrillic subsets) | SIL OFL 1.1 — `app/web/fonts/OFL.txt` |
| `app/web/vendor/fullcalendar/` | [FullCalendar](https://fullcalendar.io) | MIT — `app/web/vendor/fullcalendar/LICENSE.md` |

The office artwork in `app/web/office/` (sprites, background) was created for this project
and is covered by the repository license.

Runtime services pulled as Docker images (Postgres/pgvector, Redis, LiteLLM, Dozzle,
docker-socket-proxy) and Python packages from `app/requirements.txt` keep their own licenses.
