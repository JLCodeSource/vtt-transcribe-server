#!/bin/sh
# Restore a production backup into a SCRATCH stack and check it. Never touches production: it runs its own compose project
# (vtt-restore, compose.restore.yml) and only ever reads from S3. Run on the box (it needs the instance role), from the
# stack directory:
#   ./restore-prod-backup.sh [latest | <backup id, e.g. 20261202T030000Z>]      KEEP=1 keeps the scratch stack and files
# Steps: pick the backup (the latest COMPLETE one: it has SHA256SUMS) -> download -> verify checksums -> start a scratch
# PostgreSQL -> pg_restore -> compare every table's row count with the backup's tables.txt (the core tables must exist)
# -> unpack the files archive -> tear the scratch stack down. Prints "RESTORE OK <backup>" and exits 0, or says
# "RESTORE FAILED" on stderr and exits 1. The scratch database needs about 100 MB of RAM (capped at 192m).
set -eu
cd "$(dirname "$0")"
umask 077

AWSCLI_IMAGE=amazon/aws-cli:2.22.35
REGION="${AWS_DEFAULT_REGION:-eu-west-2}"
WORK=restore-work
UID_GID="$(id -u):$(id -g)"
CORE_TABLES="users transcription_jobs api_keys" # what a real production backup must hold (vtt_server/models.py)
WANT="${1:-latest}"

sc() { docker compose -p vtt-restore -f compose.restore.yml "$@"; }
aws() { # the AWS CLI with the instance role; the work directory is /s inside
  docker run --rm --user "$UID_GID" --network host -e HOME=/tmp -e AWS_DEFAULT_REGION="$REGION" \
    -v "$PWD/$WORK":/s "$AWSCLI_IMAGE" "$@"
}

case "$WANT" in
  latest) ;;
  *) printf '%s\n' "$WANT" | grep -Eq '^[0-9]{8}T[0-9]{6}Z$' || { echo "ERROR: backup id must look like 20261202T030000Z (or: latest)" >&2; exit 1; } ;;
esac

mkdir -p "$WORK"
step="starting"
finish() {
  rc=$?
  if [ -z "${KEEP:-}" ]; then
    sc down -v --remove-orphans >/dev/null 2>&1 || true
    rm -rf "$WORK"
  else
    echo "KEEP set: scratch stack left up (docker compose -p vtt-restore -f compose.restore.yml exec db psql -U vtt vtt); files in $WORK/"
  fi
  [ "$rc" -eq 0 ] || echo "RESTORE FAILED while $step" >&2
  exit "$rc"
}
trap finish EXIT

step="finding the bucket"
bucket="vtt-backups-$(aws sts get-caller-identity --query Account --output text)"

step="listing backups"
complete=$(aws s3 ls "s3://$bucket/prod/" --recursive | sed -n 's|.* prod/\([0-9T]*Z\)/SHA256SUMS$|\1|p' | sort)
if [ "$WANT" = latest ]; then
  id=$(printf '%s\n' "$complete" | tail -1)
else
  printf '%s\n' "$complete" | grep -qx "$WANT" || { echo "ERROR: no complete backup $WANT in the bucket" >&2; exit 1; }
  id=$WANT
fi
[ -n "$id" ] || { echo "ERROR: no complete backup in the bucket" >&2; exit 1; }
echo "restoring prod/$id"

step="downloading prod/$id"
for f in db.dump files.tar.gz tables.txt SHA256SUMS; do
  aws s3 cp --only-show-errors "s3://$bucket/prod/$id/$f" "/s/$f"
done

step="verifying checksums"
(cd "$WORK" && sha256sum -c SHA256SUMS)

step="starting the scratch database"
RESTORE_POSTGRES_PASSWORD=$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')
export RESTORE_POSTGRES_PASSWORD
sc down -v --remove-orphans >/dev/null 2>&1 || true # a leftover scratch stack from an earlier drill
sc up -d --wait --wait-timeout 120 db

step="restoring the dump (pg_restore)"
sc exec -T db pg_restore -U vtt -d vtt --no-owner --exit-on-error < "$WORK/db.dump"

step="comparing row counts"
sc exec -T db psql -U vtt -d vtt -At -F'|' -c "
  SELECT table_name,
         (xpath('/row/c/text()', query_to_xml(format('SELECT count(*) AS c FROM %I.%I', table_schema, table_name), false, true, '')))[1]::text
  FROM information_schema.tables
  WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
  ORDER BY table_name" > "$WORK/restored-tables.txt"
for t in $CORE_TABLES; do
  grep -q "^$t|" "$WORK/tables.txt" || { echo "ERROR: the backup has no table $t" >&2; exit 1; }
  grep -q "^$t|" "$WORK/restored-tables.txt" || { echo "ERROR: the restored database has no table $t" >&2; exit 1; }
done
diff "$WORK/tables.txt" "$WORK/restored-tables.txt" >&2 || { echo "ERROR: restored tables or row counts differ from the backup (above: backup <, restored >)" >&2; exit 1; }

step="unpacking the files archive"
mkdir "$WORK/files"
tar -xzf "$WORK/files.tar.gz" -C "$WORK/files"
for d in data jobs uploads; do
  [ -d "$WORK/files/$d" ] || { echo "ERROR: the archive has no $d directory" >&2; exit 1; }
done
echo "tables: $(wc -l < "$WORK/tables.txt"), rows: $(awk -F'|' '{ n += $2 } END { print n + 0 }' "$WORK/tables.txt"), files: $(find "$WORK/files" -type f | wc -l)"

echo "RESTORE OK prod/$id"
