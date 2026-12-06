# Docker setup: ports, networking and troubleshooting

How the compose stack is wired and how to reach its services. The first-time walkthrough is in
[DOCKER_COMPOSE.md](DOCKER_COMPOSE.md); this page covers addresses and problems.

## Start and stop

```bash
cp .env.example .env     # then set POSTGRES_PASSWORD, OPENAI_API_KEY, SECRET_KEY, ENCRYPTION_KEY (scripts/generate_secrets.py)

docker compose up -d                         # database, mail relay and API
docker compose --profile frontend up -d      # also the nginx frontend
docker compose logs -f
docker compose ps

docker compose down                          # stop; keeps the volumes
docker compose down -v                       # stop and delete the volumes (deletes all data)
docker compose up -d --build api             # rebuild one service after a code change
```

## Where each service listens

| Port | Service | From the host | From another container on the network |
|------|---------|---------------|----------------------------------------|
| 5432 | PostgreSQL | `localhost:5432` (`POSTGRES_PORT`) | `db:5432` |
| 8000 | API | `http://localhost:8000` (`API_PORT`) | `http://api:8000` |
| 3000 | Frontend (profile `frontend`) | `http://localhost:3000` (`FRONTEND_PORT`) | `http://frontend` |

Useful URLs: API docs `http://localhost:8000/docs`, health check `http://localhost:8000/health`.

```bash
psql -h localhost -p 5432 -U vtt_user -d vtt_transcribe
curl -s http://localhost:8000/health
```

PostgreSQL is published on the host so you can inspect it. Set `POSTGRES_PORT` to move it, or remove the `ports:` entry
for `db` in `docker-compose.yml` if nothing outside the compose network should reach it.

## Networking

All services join the bridge network `vtt-network` (Compose names it `<project>_vtt-network`, for example
`vtt-transcribe_vtt-network`) and reach each other by service name through Docker's DNS: `DATABASE_URL` uses the host `db`.
The frontend has the fixed address `172.30.0.10`, which is the only address the API trusts for `X-Forwarded-For`
(`FORWARDED_ALLOW_IPS`).

```bash
docker network inspect vtt-transcribe_vtt-network --format '{{range .Containers}}{{.Name}} {{end}}'
```

To run another container (for example a development container) beside the stack, attach it to that network and use the
service names above instead of `localhost`.

## Troubleshooting

### A service is not reachable

- `docker compose ps` shows whether it is up and healthy.
- `docker ps --format "table {{.Names}}\t{{.Ports}}"` shows the published ports.
- `grep PORT .env` shows the ports you configured.
- On Windows, allow Docker Desktop and WSL2 through the firewall.
- From inside the network use the service name (`api`, `db`), never `localhost`.

### Database connection refused

```bash
docker compose ps db            # wait for "healthy"
docker compose logs db
grep POSTGRES_PASSWORD .env     # the password must match in every service
```

### Port already in use

```bash
sudo lsof -i :8000              # Linux and macOS; on Windows: netstat -ano | findstr :8000
```

Stop that process, or set `API_PORT=8001` (or `POSTGRES_PORT`, `FRONTEND_PORT`) in `.env`.

## Rebuilding

```bash
docker compose build api
docker compose up -d --build api
docker compose build --no-cache && docker compose up -d     # everything, from scratch
```
