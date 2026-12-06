#!/bin/sh
# ONE-OFF: move PRODUCTION onto the storage layout with no user data on the OS drive. It applies only to a box whose
# production stack still keeps its database and uploads in Docker volumes on the OS drive; a box that was set up on the
# current layout never needs it (docs/AWS_EDGE.md, "One-off migrations"; layout: "Storage: no user data on the OS drive").
# Run on the box by the operator, from ~/vtt-edge, after `tofu apply` (media bucket, data volume) and deploy.sh (which
# mounts the volume and ships this script):
#   ./migrate-prod-storage.sh             move the data; safe to re-run, also after a failure at any step
#   ./migrate-prod-storage.sh --cleanup   afterwards, once checked: delete the old pgdata, data and uploads volumes
#
# What it does, in order (the database and the job folders stay where they were until each copy is verified):
#   1. checks the data volume is mounted and the media bucket reachable (the box's role, as the backup uses);
#   2. stops the production server, so nothing changes while the data moves, and records every table's row count;
#   3. uploads every job folder to users/<owner>/jobs/<job>/ (`s3 sync --size-only`: a re-run sends nothing twice);
#      a folder with no job row is an orphan: it is reported and left for the server's own orphan sweep;
#   4. verifies that every file is in the bucket with its size; any gap stops here, with production untouched;
#   5. copies PostgreSQL's data directory onto the volume (staged, then moved into place, then marked
#      .vtt-pgdata-migrated) unless the marker says it is already there; a non-empty target it did not fill is refused;
#   6. writes PROD_MEDIA_BUCKET to .env (update-prod.sh holds production back until it is set), recreates production on
#      the new layout with update-prod.sh, and compares every table's row count with step 2.
# MIGRATE_PGMOUNT exists so the tests can run this against a temp dir.
set -eu
cd "$(dirname "$0")"
umask 077

PGMOUNT="${MIGRATE_PGMOUNT:-/srv/vtt-pgdata}"
MARKER="$PGMOUNT/.vtt-pgdata-migrated"
AWSCLI_IMAGE=amazon/aws-cli:2.22.35 # the image the backup uses
ALPINE_IMAGE=alpine:3.20.3 # the image deploy.sh already uses for volume work (prune-images.sh keeps *_IMAGE pins)
REGION=eu-west-2
DB=vtt-prod-db-1
WORK=migrate-state
UID_GID="$(id -u):$(id -g)"

die() {
  echo "ERROR: $*" >&2
  exit 1
}
env_value() { sed -n "s/^$1=//p" .env | tail -1; }
set_env() { # set_env KEY VALUE: exactly one line for KEY in .env
  grep -v "^$1=" .env >.env.next || true
  printf '%s=%s\n' "$1" "$2" >>.env.next
  mv .env.next .env
}
pc() { PROD_MEDIA_BUCKET="$bucket" docker compose -f compose.prod.yml --env-file .env --env-file .release.env "$@"; }
aws() { # the AWS CLI with the instance role (host network: IMDSv2), the jobs volume read-only at /jobs
  docker run --rm --user "$UID_GID" --network host -e HOME=/tmp -e AWS_DEFAULT_REGION="$REGION" \
    -v vtt-prod_jobs:/jobs:ro "$AWSCLI_IMAGE" "$@"
}
as_root() { docker run --rm -v vtt-prod_jobs:/jobs:ro -v "$PGMOUNT":/mnt "$ALPINE_IMAGE" "$@"; }
owner_of() { awk -v job="$1" '$1 == job { print $2 }' "$WORK/owners"; } # the job's user id, empty for an orphan
counts() { docker exec -i "$DB" psql -U vtt -d vtt -At -F'|' <table-counts.sql; }

# One at a time with update.sh (the 5-minute timer applies production too): wait up to 10 minutes for it, as it waits.
exec 9>.update.lock
flock -w 600 9 || die "an update has held .update.lock for 10 minutes; try again"

mode="${1:-migrate}"
case "$mode" in migrate | --cleanup) ;; *) die "usage: migrate-prod-storage.sh [--cleanup]" ;; esac

mountpoint -q "$PGMOUNT" || die "$PGMOUNT is not mounted: apply OpenTofu (the data volume), then run deploy.sh"
[ -f .release.env ] || die "production has never run here (.release.env is missing): nothing to migrate"
account=$(aws sts get-caller-identity --query Account --output text)
bucket="vtt-media-$account"
aws s3api list-objects-v2 --bucket "$bucket" --prefix users/ --max-keys 1 >/dev/null || die "bucket $bucket is not reachable: apply OpenTofu (tofu/media.tf)"

if [ "$mode" = --cleanup ]; then
  { [ -e "$MARKER" ] && [ "$(env_value PROD_MEDIA_BUCKET)" = "$bucket" ]; } ||
    die "the migration has not finished: run ./migrate-prod-storage.sh first"
  old=""
  for volume in vtt-prod_pgdata vtt-prod_data vtt-prod_uploads; do
    docker volume inspect "$volume" >/dev/null 2>&1 && old="$old $volume"
  done
  # shellcheck disable=SC2086 # one word per volume
  [ -z "$old" ] || docker volume rm $old
  echo "removed:${old:- nothing (already gone)}. Cached audio in vtt-prod_jobs is trimmed by the server's own sweep."
  exit 0
fi

mkdir -p "$WORK"
echo "== stopping the production server: nothing changes while the data moves"
pc stop server
if [ -e "$MARKER" ]; then
  pc up -d --wait db # already on the volume: the new layout's database
else
  docker start "$DB" >/dev/null || die "no production database container ($DB) to migrate from"
fi
tries=0 # up to a minute for the database to accept connections; the next step fails clearly if it never does
until docker exec "$DB" pg_isready -U vtt -d vtt >/dev/null 2>&1 || [ "$tries" -ge 30 ]; do
  tries=$((tries + 1))
  sleep 2
done
counts >"$WORK/counts.before"

echo "== job audio to s3://$bucket/users/<owner>/jobs/<job>/"
docker exec "$DB" psql -U vtt -d vtt -At -F' ' -c "select job_id, user_id from transcription_jobs" >"$WORK/owners"
as_root find /jobs -mindepth 2 -maxdepth 2 -type f -exec stat -c '%n %s' {} + | sed 's|^/jobs/||' >"$WORK/files"
cut -d/ -f1 "$WORK/files" | sort -u | while read -r job; do
  owner=$(owner_of "$job")
  if [ -z "$owner" ]; then
    echo "orphan: $job has no job row; left for the server's orphan sweep"
    continue
  fi
  aws s3 sync --only-show-errors "/jobs/$job/" "s3://$bucket/users/$owner/jobs/$job/" --size-only
done

echo "== verifying every file is in the bucket"
aws s3 ls --recursive "s3://$bucket/users/" | awk '{ print $4 " " $3 }' >"$WORK/bucket"
missing=""
while read -r path size; do
  owner=$(owner_of "${path%%/*}")
  [ -n "$owner" ] || continue # an orphan: not uploaded on purpose
  grep -qxF "users/$owner/jobs/$path $size" "$WORK/bucket" || missing="$missing $path"
done <"$WORK/files"
[ -z "$missing" ] || die "not in the bucket (or a different size):$missing. Nothing else was changed; run again."

if [ -e "$MARKER" ]; then
  echo "== database: already on $PGMOUNT"
else
  echo "== database onto $PGMOUNT"
  [ -z "$(as_root ls -A /mnt/pgdata)" ] ||
    die "$PGMOUNT/pgdata is not empty but this script did not fill it: look at it before going on"
  pc stop db
  # Staged under .copy, moved into place whole, then marked: an interrupted copy leaves pgdata empty and is redone.
  docker run --rm -v vtt-prod_pgdata:/from:ro -v "$PGMOUNT":/mnt "$ALPINE_IMAGE" sh -c \
    'rm -rf /mnt/.copy && cp -a /from /mnt/.copy && rmdir /mnt/pgdata && mv /mnt/.copy /mnt/pgdata && touch /mnt/.vtt-pgdata-migrated'
fi

echo "== production on the new layout"
set_env PROD_MEDIA_BUCKET "$bucket"
pc down # the old containers, and the default network (it now has a fixed subnet)
./update-prod.sh
counts >"$WORK/counts.after"
diff "$WORK/counts.before" "$WORK/counts.after" >&2 || die "row counts differ after the move (above: before <, after >)"
echo "MIGRATED: audio in s3://$bucket, database on $PGMOUNT. Check https://vtt-transcribe.co.uk/health, run audit.sh,"
echo "then delete the old volumes with ./migrate-prod-storage.sh --cleanup"
