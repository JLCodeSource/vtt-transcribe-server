#!/bin/sh
# Nightly backup of PRODUCTION to S3, run on the box by vtt-edge-backup.timer (docs/AWS_EDGE.md, "Backups and restore").
# Edge is test data and is not backed up.
#
# One backup is one S3 prefix, prod/<UTC timestamp>/, holding
#   db.dump        pg_dump -Fc of the vtt database (restore with pg_restore): accounts, jobs, every transcript version
#   tables.txt     "<table>|<row count>" for every table, taken from the live database: what a restore must find
#   SHA256SUMS     checksums of the two files above, uploaded LAST: a prefix without it is an unfinished backup
# No files: production keeps no user files on the box. Job audio is in the versioned media bucket
# and is deleted with its job; copying it here would keep a deleted user's audio for the backups' 30 days. Backups taken
# on the older layout also hold files.tar.gz (the old volumes); restore-prod-backup.sh fetches whatever SHA256SUMS lists.
# The box writes with its instance role, or the ops keys (box-lib.sh): put/list/get, no delete. The AWS CLI is a pinned image run on
# the host network: the host's own traffic to the metadata service, never subject to imds-guard.sh's container rules.
#
# `backup-prod.sh --final` is the last backup of a box that is being replaced (docs/AWS_EDGE.md, "Moving to Lightsail"): it runs
# on standby too, and a database that is not running is then a failure, not a skip.
#
# Outcomes:
#   on standby, or production not running (or never applied): "SKIP", exit 0, nothing written;
#   success: backup-state/last-success holds "<UTC time> <prefix>" and backup-state/last-failure is removed;
#   any failure: message on stderr, backup-state/last-failure holds "<UTC time> <reason>", exit 1, last-success is kept.
# The monitoring check is: last-success is older than ~26 hours, or last-failure exists.
set -eu
cd "$(dirname "$0")"
umask 077

STATE=backup-state
STAGE="$STATE/staging.$$"
. ./box-lib.sh
now() { date -u +%Y-%m-%dT%H:%M:%SZ; }

pc() { docker compose -f compose.prod.yml --env-file .env --env-file .release.env "$@"; }
aws() { aws_cli "$PWD/$STAGE:/s:ro" "$@"; } # the staging directory is /s inside

FINAL=""
case "${1:-}" in
  "") ;;
  --final) FINAL=1 ;;
  *) echo "usage: backup-prod.sh [--final]" >&2; exit 2 ;;
esac

echo "== $(now) production backup"

if [ -z "$FINAL" ] && on_standby .env; then # its stale copy would become the newest backup in the bucket
  echo "SKIP backup: this box is on standby (VTT_STANDBY=on)"
  exit 0
fi

# Nothing to back up before the first production run (no applied release) or while its database is down.
if [ ! -f .release.env ] || [ -z "$(pc ps -q db 2>/dev/null)" ]; then
  if [ -n "$FINAL" ]; then
    echo "ERROR: no final backup taken: production's database is not running" >&2
    exit 1
  fi
  echo "SKIP backup: production is not running"
  exit 0
fi

step="starting"
finish() {
  rc=$?
  rm -rf "$STAGE"
  if [ "$rc" -ne 0 ]; then
    mkdir -p "$STATE"
    echo "ERROR: backup failed while $step" >&2
    echo "$(now) $step" > "$STATE/last-failure"
  fi
  exit "$rc"
}
trap finish EXIT

step="signing in to AWS"
aws_auth .env

mkdir -p "$STAGE"
stamp=$(date -u +%Y%m%dT%H%M%SZ)

step="dumping the database"
pc exec -T db pg_dump -U vtt -Fc vtt > "$STAGE/db.dump"
[ -s "$STAGE/db.dump" ] || { echo "empty dump" >&2; exit 1; }

step="counting rows"
pc exec -T db psql -U vtt -d vtt -At -F'|' < table-counts.sql > "$STAGE/tables.txt"

step="checksumming"
(cd "$STAGE" && sha256sum db.dump tables.txt > SHA256SUMS)

step="finding the bucket"
account=$(aws sts get-caller-identity --query Account --output text)
bucket="vtt-backups-$account"
dest="s3://$bucket/prod/$stamp"

step="uploading to $dest"
for f in db.dump tables.txt SHA256SUMS; do # SHA256SUMS last: it marks the backup complete
  aws s3 cp --only-show-errors "/s/$f" "$dest/$f"
done

mkdir -p "$STATE"
echo "$(now) prod/$stamp" > "$STATE/last-success.next"
mv "$STATE/last-success.next" "$STATE/last-success"
rm -f "$STATE/last-failure"
echo "backed up to $dest"
