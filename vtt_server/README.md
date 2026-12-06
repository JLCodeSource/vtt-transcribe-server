# vtt_server

The FastAPI application of vtt-transcribe-server: accounts, a one-at-a-time job queue, retention, email and the versions
of every output (original, translations, speaker identifications). The project README, in the repository root, covers
installing, running and configuring it; this page is a map of the package.

## Run it

```bash
uv sync                  # from the repository root
uv run vtt-server init   # writes ./.env with generated SECRET_KEY, ENCRYPTION_KEY and SESSION_SECRET
uv run vtt-server        # http://127.0.0.1:8000
```

- **Interactive API reference:** `http://localhost:8000/docs` (Swagger UI), `/redoc` and `/openapi.json`. They list every
  route with its request and response shapes, so this page does not repeat them.
- **Health:** `GET /health` reports `status`, the server `version`, the core's `core_version` and the build commits.
- **Web app:** served at `/` when it has been built (`sh scripts/build_ui.sh` from the repository root); without it the
  server is API only.

## Layout

| Path | What it holds |
|---|---|
| `app.py` | The application: middleware (sessions, CORS, body-size limit), routers, start-up and the retention sweep |
| `routes/` | HTTP routes: `auth`, `oauth`, `transcription` (`/api/...`), `speakers`, `profile`, `admin`, `admin_tiers`, `tokens`, `api_keys`, `jobs` (history), `tickets`, `websockets`, `health` |
| `jobqueue.py`, `jobstore.py` | The queue (one worker, strictly in order) and the database rows behind it, reloaded at start-up |
| `engines.py` | The `openai` and `local` engines; `local` needs the `local` extra |
| `retention.py`, `usage.py` | Retention policies and what a user has stored |
| `media.py` | Where uploaded audio lives: `VTT_DATA_DIR`, or an S3 bucket with `VTT_MEDIA_STORE=s3` |
| `mailer.py`, `email_verification.py` | Outgoing email and the sign-up confirmation link |
| `manage.py` | Operator commands: `python -m vtt_server.manage list`, `approve EMAIL`, `promote EMAIL` |
| `mcp_server.py` | `vtt-mcp`, the MCP client bridge (see [docs/MCP.md](../docs/MCP.md)) |

## Configuration

Settings come from the environment and `./.env`; the table in the repository README lists them all with their defaults.
Cross-origin browser access is off unless `CORS_ORIGINS` lists origins (never `*`). Run **one** server process: the queue,
tickets and rate limits live inside it. For production, put it behind an HTTPS reverse proxy such as Caddy.

## Tests

```bash
uv run pytest tests/test_api/ -v     # API tests
scripts/check.sh                     # every check, in containers
```

## License

BSD-3-Clause
