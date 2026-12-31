#!/bin/sh
# Poller: pull the edge images and recreate a container only if its image changed. Run on the host every 5 minutes
# by vtt-edge-update.timer. Pulls only this compose project's server (our own ghcr.io/jlcodesource image);
# mailpit and caddy are pinned and never pulled here.
set -eu
cd "$(dirname "$0")"
. ./box-lib.sh
# One run at a time: the timer, deploy.sh and a hand-run update would otherwise recreate the same containers together
# (seen live: a container-name conflict that left a change unapplied). A second run waits up to 10 minutes, then fails.
exec 9>.update.lock
flock -w 600 9 || { echo "update.sh: another update has held the lock for 10 minutes; not running" >&2; exit 1; }
C="docker compose -f compose.yml"
echo "== $(date -u +%FT%TZ) pulling"
$C pull --quiet server
if ! on_standby .env; then
  # caddy is pinned (never pulled here) but must be running: it is the only thing listening on 80/443.
  $C up -d --remove-orphans server caddy
else
  # DNS names another box: a Caddy started here could get no certificate and would use up Let's Encrypt's retries. One that
  # is already running (a box being retired) is left alone, so its maintenance page stays up.
  echo "standby (VTT_STANDBY=on): caddy is not started"
  $C up -d --remove-orphans server
fi
# What the server is running now (the digest is what to pin for a rollback).
echo "running server: $($C ps -q server | xargs docker inspect --format '{{.Config.Image}} {{.Image}}')"
# Production: the release pinned in the repo (prod-release.env), applied by its own script so edge and production
# fail separately. Its exit status is this poller's, so a failed production update shows in the unit's status.
prod=0
./update-prod.sh || prod=$?
# Free the disk: remove the images nothing uses (prune-images.sh keeps pins and the previous release). Still inside the
# lock, so no update is half-way through a pull. A failed clean-up is a warning, not a failed update.
./prune-images.sh || echo "WARN: image clean-up failed" >&2
exit "$prod"
