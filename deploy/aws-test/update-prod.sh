#!/bin/sh
# Bring production to the release tag pinned in the repo. Run on the host by update.sh (the 5-minute timer), after edge.
#
# The ONLY thing read from the repo at run time is one line, VTT_SERVER_TAG in prod-release.env on main. It must match
# <version>-local exactly, so a bad or hostile file can name nothing but a release of OUR image (the repository part of
# the image is fixed in compose.prod.yml). Everything else (compose file, scripts) comes from deploy.sh.
#   - repo unreachable: the last applied tag (or, on a first run, the one deploy.sh shipped) keeps running;
#   - not a release tag: refused, nothing changes, exit 1;
#   - pull fails: the applied tag and the running containers stay as they are, exit 1;
#   - the operator has not filled in .env yet: production is skipped (exit 0, says what is missing).
#   - this box is on standby (VTT_STANDBY=on, another box is live): skipped, whatever the rest says.
# `update-prod.sh --prepare` pulls the release, records it and makes the volumes, but starts nothing: it readies a standby box
# for recover-prod.sh (docs/AWS_EDGE.md, "Moving to Lightsail"), which starts production only once its database is restored.
# Applied state is .release.env (not in git): compose reads it with .env (--env-file twice).
set -eu
cd "$(dirname "$0")"
umask 077
. ./box-lib.sh
RELEASE_URL="${VTT_RELEASE_URL:-https://raw.githubusercontent.com/JLCodeSource/vtt-transcribe-server/main/deploy/aws-test/prod-release.env}"
IMAGE=ghcr.io/jlcodesource/vtt-transcribe-server

pc() { # pc <env file with the tag> <compose args...>
  tagfile=$1
  shift
  docker compose -f compose.prod.yml --env-file .env --env-file "$tagfile" "$@"
}
tag_in() { sed -n 's/^VTT_SERVER_TAG=//p' | tail -1; }
is_release_tag() { printf '%s\n' "$1" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+-local$'; }

PREPARE=""
case "${1:-}" in
  "") ;;
  --prepare) PREPARE=1 ;;
  *) echo "usage: update-prod.sh [--prepare]" >&2; exit 2 ;;
esac
skip() { # production is not ready to run: fine for the timer, a failure when the operator asked to prepare it
  echo "SKIP production: $1"
  [ -z "$PREPARE" ] || exit 1
  exit 0
}

echo "== $(date -u +%FT%TZ) production"

if [ -z "$PREPARE" ] && on_standby .env; then
  skip "this box is on standby (VTT_STANDBY=on)"
fi

# Needs the operator's real mail settings and the generated secrets (make-env.sh); never starts on empty ones. The
# optional PROD_GOOGLE_* / PROD_GITHUB_* sign-in settings are deliberately not here: empty leaves that provider off.
required="PROD_SMTP_HOST PROD_SMTP_FROM PROD_SECRET_KEY PROD_SESSION_SECRET PROD_ENCRYPTION_KEY PROD_POSTGRES_PASSWORD"
# A box with no instance role needs the app's own S3 key: without it every upload would be accepted and then fail to store.
[ "$(env_value .env VTT_AWS_AUTH)" != keys ] || required="$required PROD_MEDIA_AWS_ACCESS_KEY_ID PROD_MEDIA_AWS_SECRET_ACCESS_KEY"
missing=""
for key in $required; do
  [ -n "$(env_value .env "$key")" ] || missing="$missing $key"
done
if [ -n "$missing" ]; then
  skip "set in .env:$missing"
fi
# The compose file stores media in S3 and binds PostgreSQL to the data volume: until migrate-prod-storage.sh has moved the
# data there (it writes PROD_MEDIA_BUCKET last), applying it would start production empty. The running stack is left alone.
if [ -z "$(env_value .env PROD_MEDIA_BUCKET)" ]; then
  skip "storage not migrated yet (run ./migrate-prod-storage.sh, docs/AWS_EDGE.md)"
fi

current=""
[ -f .release.env ] && current=$(tag_in < .release.env)
if remote=$(curl -fsS --max-time 20 "$RELEASE_URL" 2>/dev/null); then
  want=$(printf '%s\n' "$remote" | tag_in)
  if ! is_release_tag "$want"; then
    echo "ERROR: $RELEASE_URL does not name a release tag (<version>-local); keeping ${current:-nothing}" >&2
    exit 1
  fi
else
  echo "WARN: could not fetch $RELEASE_URL; keeping the applied tag"
  want=${current:-$(tag_in < prod-release.env)}
  is_release_tag "$want" || { echo "ERROR: no valid release tag to run" >&2; exit 1; }
fi

docker network inspect vtt-edge_prod >/dev/null 2>&1 || {
  echo "ERROR: network vtt-edge_prod is missing: the edge stack (update.sh) creates it, run that first" >&2
  exit 1
}

# Pull before anything is replaced: a missing or broken tag leaves the running production untouched.
printf 'VTT_SERVER_TAG=%s\n' "$want" > .release.env.next
if ! pc .release.env.next pull --quiet server; then
  rm -f .release.env.next
  echo "ERROR: could not pull $IMAGE:$want; production keeps running ${current:-nothing}" >&2
  exit 1
fi
mv .release.env.next .release.env

# The server runs as uid 1000: let it write fresh volumes. Uses the pinned image itself (as root, once), no third image.
fresh=""
for v in models jobs; do
  docker volume inspect "vtt-prod_$v" >/dev/null 2>&1 || fresh=1
done
if [ -n "$fresh" ]; then
  pc .release.env create >/dev/null
  docker run --rm --user 0 --entrypoint chown -v vtt-prod_models:/m -v vtt-prod_jobs:/j \
    "$IMAGE:$want" -R 1000:1000 /m /j
fi

if [ -n "$PREPARE" ]; then
  echo "prepared: $want (nothing started)"
  exit 0
fi

pc .release.env up -d --remove-orphans --wait --wait-timeout 300 db server
echo "applied: $current -> $want"
id=$(pc .release.env ps -q server)
[ -z "$id" ] || echo "running server: $(docker inspect --format '{{.Config.Image}} {{.Image}}' "$id")"
