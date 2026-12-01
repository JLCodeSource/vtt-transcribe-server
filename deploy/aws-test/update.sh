#!/bin/sh
# Poller: pull the edge images and recreate a container only if its image changed. Run on the host every 5 minutes
# by vtt-edge-update.timer. Pulls only this compose project's server (our own ghcr.io/jlcodesource image);
# mailpit and caddy are pinned and never pulled here.
set -eu
cd "$(dirname "$0")"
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
