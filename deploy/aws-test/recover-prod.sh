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

echo "ERROR: recovery steps are not implemented yet" >&2
exit 1
