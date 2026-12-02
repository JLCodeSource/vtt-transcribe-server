#!/bin/sh
# Poller: pull the edge images and recreate a container only if its image changed. Run on the host every 5 minutes
# by vtt-edge-update.timer. Pulls only this compose project's server (our own ghcr.io/jlcodesource image);
# mailpit and caddy are pinned and never pulled here.
set -eu
cd "$(dirname "$0")"
# One run at a time: the timer, deploy.sh and a hand-run update would otherwise recreate the same containers together
# (seen live: a container-name conflict that left a change unapplied). A second run waits up to 10 minutes, then fails.
exec 9>.update.lock
flock -w 600 9 || { echo "update.sh: another update has held the lock for 10 minutes; not running" >&2; exit 1; }
C="docker compose -f compose.yml"
echo "== $(date -u +%FT%TZ) pulling"
$C pull --quiet server
# caddy is pinned (never pulled here) but must be running: it is the only thing listening on 80/443.
$C up -d --remove-orphans server caddy
docker image prune -f >/dev/null
# What is running now (digests are what to pin for a rollback).
for s in server; do
  img=$($C ps -q "$s" | xargs docker inspect --format '{{.Config.Image}} {{.Image}}')
  echo "running $s: $img"
done
# Production: the release pinned in the repo (prod-release.env), applied by its own script so edge and production
# fail separately. Its exit status is this poller's, so a failed production update shows in the unit's status.
./update-prod.sh
