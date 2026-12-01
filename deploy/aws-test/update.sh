#!/bin/sh
# Poller: pull the edge images and recreate a container only if its image changed. Run on the host every 5 minutes
# by vtt-edge-update.timer. Touches only this compose project's server and web (our own ghcr.io/jlcodesource images);
# mailpit is pinned and never pulled here.
set -eu
cd "$(dirname "$0")"
C="docker compose -f compose.yml"
echo "== $(date -u +%FT%TZ) pulling"
$C pull --quiet server web
$C up -d --remove-orphans server web
docker image prune -f >/dev/null
# What is running now (digests are what to pin for a rollback).
for s in server web; do
  img=$($C ps -q "$s" | xargs docker inspect --format '{{.Config.Image}} {{.Image}}')
  echo "running $s: $img"
done
