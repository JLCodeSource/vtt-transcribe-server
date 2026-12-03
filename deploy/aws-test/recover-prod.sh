#!/bin/sh
# Recover PRODUCTION from a named backup, in place. Run on the box, from the stack directory:
#   ./recover-prod.sh <backup id, e.g. 20261202T030000Z> [--yes]
# This overwrites the live database, so it refuses to start anything until you confirm: type the production domain at the
# prompt, or pass --yes (the backup id is always required: "latest" is not accepted, so a recovery is always a choice).
set -eu
cd "$(dirname "$0")"
umask 077

PROD_DOMAIN=vtt-transcribe.co.uk
ID=""
YES=""
for a in "$@"; do
  case "$a" in
    --yes) YES=1 ;;
    *) ID=$a ;;
  esac
done

printf '%s\n' "$ID" | grep -Eq '^[0-9]{8}T[0-9]{6}Z$' || { echo "ERROR: usage: recover-prod.sh <backup id like 20261202T030000Z> [--yes]" >&2; exit 1; }

if [ -z "$YES" ]; then
  echo "This replaces the LIVE production database ($PROD_DOMAIN) with backup prod/$ID."
  printf 'Type the production domain to go ahead: '
  read -r answer || answer=""
  [ "$answer" = "$PROD_DOMAIN" ] || { echo "ERROR: refusing: that is not $PROD_DOMAIN; nothing was changed" >&2; exit 1; }
fi

AWSCLI_IMAGE=amazon/aws-cli:2.22.35
REGION="${AWS_DEFAULT_REGION:-eu-west-2}"
WORK=recovery-work
UID_GID="$(id -u):$(id -g)"
HEALTH_WAIT="${HEALTH_WAIT:-5}" # seconds between the final health checks (tests set 0)

pc() { docker compose -f compose.prod.yml --env-file .env --env-file .release.env "$@"; }
aws() { # the AWS CLI with the instance role; the work directory is /s inside
  docker run --rm --user "$UID_GID" --network host -e HOME=/tmp -e AWS_DEFAULT_REGION="$REGION" \
    -v "$PWD/$WORK":/s "$AWSCLI_IMAGE" "$@"
}

[ -f .release.env ] || { echo "ERROR: production has never been deployed here (no .release.env): nothing to recover into" >&2; exit 1; }

mkdir -p "$WORK"
step="starting"
finish() {
  rc=$?
  rm -rf "$WORK"
  [ "$rc" -eq 0 ] || echo "RECOVERY FAILED while $step" >&2
  exit "$rc"
}
trap finish EXIT

step="finding the bucket"
bucket="vtt-backups-$(aws sts get-caller-identity --query Account --output text)"

step="listing backups"
aws s3 ls "s3://$bucket/prod/" --recursive | sed -n 's|.* prod/\([0-9T]*Z\)/SHA256SUMS$|\1|p' | grep -qx "$ID" \
  || { echo "ERROR: no complete backup $ID in the bucket" >&2; exit 1; }

step="downloading prod/$ID"
aws s3 cp --only-show-errors "s3://$bucket/prod/$ID/SHA256SUMS" /s/SHA256SUMS
awk '{ print $2 }' "$WORK/SHA256SUMS" | while read -r f; do
  case "$f" in db.dump | tables.txt | files.tar.gz) ;; *) echo "ERROR: unexpected file in SHA256SUMS: $f" >&2; exit 1 ;; esac
  aws s3 cp --only-show-errors "s3://$bucket/prod/$ID/$f" "/s/$f" </dev/null
done
for f in db.dump tables.txt; do
  [ -f "$WORK/$f" ] || { echo "ERROR: the backup has no $f" >&2; exit 1; }
done

step="verifying checksums"
(cd "$WORK" && sha256sum -c SHA256SUMS)

step="starting the database"
pc up -d --wait --wait-timeout 120 db

step="stopping the production server"
pc stop server

step="restoring the dump (pg_restore --clean)"
pc exec -T db pg_restore --clean --if-exists --no-owner --single-transaction -U vtt -d vtt < "$WORK/db.dump"

step="starting production"
pc up -d --remove-orphans --wait --wait-timeout 300 db server

step="health-checking the server"
n=0
until pc exec -T server python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/health', timeout=4)"; do
  n=$((n + 1))
  [ "$n" -lt 6 ] || { echo "ERROR: the server is not healthy after the restore" >&2; exit 1; }
  sleep "$HEALTH_WAIT"
done

echo "RECOVERY OK prod/$ID"
