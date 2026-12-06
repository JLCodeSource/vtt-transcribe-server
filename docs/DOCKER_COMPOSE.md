# Docker Compose Setup Guide

This guide explains how to run vtt-transcribe-server with Docker Compose: the API, PostgreSQL, a local mail relay and an optional frontend.

## Quick Start

1. **Copy environment template:**
   ```bash
   cp .env.example .env
   ```

2. **Generate secure secrets:**
   ```bash
   # Install API extras (includes cryptography package)
   uv sync
   
   # Use the built-in secret generator
   uv run python scripts/generate_secrets.py
   
   # Or if you prefer using venv (ensure cryptography is installed in that env):
   # source .venv/bin/activate
   # python scripts/generate_secrets.py
   ```
   
   This will output:
   ```
   # Generated secrets - Add these to your .env file
   SECRET_KEY=<random-hex-string>
   ENCRYPTION_KEY=<base64-fernet-key>
   SESSION_SECRET=<random-hex-string>
   ```

3. **Edit `.env` and set required variables:**
   ```bash
   # REQUIRED: Get from https://platform.openai.com/api-keys
   OPENAI_API_KEY=sk-your-actual-key-here
   
   # REQUIRED: Paste the SECRET_KEY from generator output
   SECRET_KEY=paste-generated-secret-key-here
   
   # REQUIRED: Paste the ENCRYPTION_KEY from generator output
   ENCRYPTION_KEY=paste-generated-encryption-key-here
   
   # REQUIRED: Paste the SESSION_SECRET (32+ characters; it signs the OAuth sign-in state)
   SESSION_SECRET=paste-generated-session-secret-here

   # REQUIRED: Generate a secure password for the database
   POSTGRES_PASSWORD=choose-a-secure-password
   ```
   
   `OPENAI_API_KEY`, `SECRET_KEY`, `ENCRYPTION_KEY`, `SESSION_SECRET` and `POSTGRES_PASSWORD` are required: Docker Compose refuses to start if any is missing.

4. **Start services:**
   ```bash
   # Start core services (DB, API)
   docker compose up -d
   
   # Or include frontend
   docker compose --profile frontend up -d
   ```

5. **Verify services are running:**
   ```bash
   docker compose ps
   ```

   You should see:
   - `vtt-transcribe-db` (healthy)
   - `vtt-transcribe-mail`
   - `vtt-transcribe-api` (healthy)
   - `vtt-transcribe-frontend` (if using --profile frontend)

6. **Access the services:**
   - Frontend: http://localhost:3000 (if frontend profile enabled)
   - API docs: http://localhost:8000/docs
   - Health check: http://localhost:8000/health

## Architecture

```
┌─────────────┐
│  Frontend   │ (optional, port 3000: nginx serving the built web app
│ nginx+Svelte│  and proxying /api and /ws to the API)
└──────┬──────┘
       │
       ▼
┌─────────────┐      ┌──────────────┐
│  API Server │◄────►│  PostgreSQL  │
│  FastAPI    │      │  Database    │
│  + job queue│      └──────────────┘
└──────┬──────┘
       │
       ▼
┌─────────────┐
│ Mail relay  │ (Postfix, reachable from the other containers only)
└─────────────┘
```

## Services

### Database (PostgreSQL)
- **Port:** 5432
- **Credentials:** See `.env` file
- **Data:** Persisted in `postgres_data` volume
- **Schema:** created and upgraded by the API itself at startup (`vtt_server.database.init_db`: missing tables and columns are added). There is no SQL init script.

### API Server (FastAPI)
- **Port:** 8000
- **Image:** Built from Dockerfile (target: `api`)
- **Health:** http://localhost:8000/health
- **Docs:** http://localhost:8000/docs

### Job queue
There is no separate worker service. The API process runs one job at a time, in order, from a queue stored in the
database; run a single API container.

### Mail relay
- **Service:** `mail` (Postfix). It delivers mail itself, or through `RELAYHOST` if set. Set `SMTP_HOST` to use your own server instead.

### Frontend (Optional)
- **Port:** 3000
- **Enable:** Add `--profile frontend` to docker compose commands
- **What it is:** nginx serving the built web app and proxying `/api` and `/ws` to the API (the API can also serve the UI itself, in the `api-ui` image)

## Common Operations

### View Logs
```bash
# All services
docker compose logs -f

# Specific service
docker compose logs -f api
docker compose logs -f api
```

### Restart Services
```bash
# Restart all
docker compose restart

# Restart specific service
docker compose restart api
```

### Stop Services
```bash
# Stop all (keeps data)
docker compose stop

# Stop and remove containers (keeps volumes)
docker compose down

# Stop and remove everything including data
docker compose down -v
```

### Database Access
```bash
# Connect to PostgreSQL
docker compose exec db psql -U vtt_user -d vtt_transcribe

# Backup database
docker compose exec db pg_dump -U vtt_user vtt_transcribe > backup.sql

# Restore database
docker compose exec -T db psql -U vtt_user vtt_transcribe < backup.sql
```

### Execute Commands in Containers
```bash
# API container shell
docker compose exec api bash

# Run CLI transcription
docker compose exec api python -c "import vtt_transcribe; print(vtt_transcribe.__version__)"
```

## Development Workflow

### Rebuild after a code change
```bash
docker compose up -d --build api
```
For live reload while editing, run the server and the Vite dev server from a checkout instead (see the README, "Develop").

### Running Tests
```bash
# Run tests on host (recommended)
make test

# Or inside container
docker compose exec api pytest
```

### Debugging
```bash
# Check service health
docker compose ps

# View recent logs
docker compose logs --tail=50 api

# Check environment variables
docker compose exec api env | grep -i api
```

## Environment Variables Reference

See `.env.example` for complete list. Key variables:

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `OPENAI_API_KEY` | Yes | - | OpenAI API key for Whisper |
| `SECRET_KEY` | Yes | - | JWT signing key (32+ chars) |
| `SESSION_SECRET` | Yes | - | OAuth state cookie key (32+ chars), shared by all workers |
| `POSTGRES_PASSWORD` | Yes | - | Database password |
| `ENCRYPTION_KEY` | Yes | - | Fernet key protecting stored API keys |
| `LOG_LEVEL` | No | INFO | Logging verbosity |

## Volumes

- **postgres_data:** Database files (persistent)
- **job_data:** Uploaded audio and job files (`VTT_DATA_DIR`), so queued jobs survive a restart
- **upload_data:** Scratch upload directory
- **./logs:** Application logs (bind mount to host)

## Networking

All services communicate via `vtt-network` bridge network. Service names resolve as hostnames:
- `db` → PostgreSQL
- `api` → FastAPI server

## Security Notes

⚠️ **Production Checklist:**

1. **Required environment variables (set in .env):**
   - `OPENAI_API_KEY` - Get from OpenAI platform
   - `SECRET_KEY` - 32 characters or more; generate with `scripts/generate_secrets.py`
   - `ENCRYPTION_KEY` - generate with `scripts/generate_secrets.py`
   - `POSTGRES_PASSWORD` - Use a strong random password

   Docker Compose will fail to start if these are not set.

2. **No default users exist.** Register the first account in the web app (or set `VTT_ALLOW_REGISTRATION=false` afterwards and create users another way).

3. **CORS origins:**
   - Leave `CORS_ORIGINS` empty (the default) when the web UI is served from the API's own origin
   - Otherwise list the exact origins of any separate site that calls the API; `*` is refused at start-up

4. **Enable HTTPS:**
   - Use reverse proxy (nginx, Caddy, Traefik)
   - Don't expose API directly to internet

5. **Back up the database volume** (`postgres_data`) and keep `ENCRYPTION_KEY`: it protects stored API keys.

## Troubleshooting

### Port already in use
```bash
# Find process using port
sudo lsof -i :8000

# Use different port in .env
API_PORT=8001
```

### Database won't start
```bash
# Check logs
docker compose logs db

# Remove volume and recreate
docker compose down -v
docker compose up -d
```

### API health check fails
```bash
# Check API logs
docker compose logs api

# Verify database connection
docker compose exec api env | grep DATABASE_URL
```

### Jobs stay queued
```bash
# Jobs run one at a time; check what the API is doing
docker compose logs --tail=100 api
```

## Related Documentation

- [Docker setup and networking](DOCKER_SETUP.md)
- [Project README](../README.md)
