#!/bin/sh
# Create or top up the edge stack's .env ON THE HOST. Secrets are generated here and never leave the box.
# Idempotent: existing values (the secrets above all) are kept; only missing keys are added, and the
# host-derived URLs follow the host you pass.
#   usage: make-env.sh <public-hostname-or-ip> [directory containing .env, default .]
set -eu
HOST="${1:?usage: make-env.sh <public-host-or-ip> [dir]}"
DIR="${2:-.}"
ENV_FILE="$DIR/.env"

umask 077
touch "$ENV_FILE"
chmod 600 "$ENV_FILE"

has() { grep -q "^$1=" "$ENV_FILE"; }
fernet_key() { python3 -c 'import base64,os;print(base64.urlsafe_b64encode(os.urandom(32)).decode())'; }
value_of() { sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1; } # the last one wins, as in docker compose
add() { has "$1" || printf '%s=%s\n' "$1" "$2" >> "$ENV_FILE"; }
set_value() { # always follows the host
  grep -v "^$1=" "$ENV_FILE" > "$ENV_FILE.tmp" || true
  printf '%s=%s\n' "$1" "$2" >> "$ENV_FILE.tmp"
  mv "$ENV_FILE.tmp" "$ENV_FILE"
}

add ENVIRONMENT staging
add SECRET_KEY "$(openssl rand -hex 32)"
add SESSION_SECRET "$(openssl rand -hex 32)"
add ENCRYPTION_KEY "$(fernet_key)"
# Mail goes to the Mailpit sink in this stack; nothing is ever delivered anywhere.
add SMTP_HOST mailpit
add SMTP_PORT 1025
add SMTP_STARTTLS false
add SMTP_FROM noreply@vtt.test
# Contact address for Let's Encrypt expiry notices (Caddyfile). A role address on the domain, so no personal address is
# in the repo; pass ACME_EMAIL=... when the file is first created, or edit .env, to use another.
add ACME_EMAIL "${ACME_EMAIL:-admin@vtt-transcribe.co.uk}"
# Maintenance switches (Caddyfile), one per site: "on" makes that site answer 503 except /health. The operator sets them
# (docs/AWS_EDGE.md, "Maintenance mode"); each is added only when missing and never rewritten, so a deploy keeps whatever
# was chosen. A box that still has the older single VTT_MAINTENANCE gets its value copied into both, so adding the keys
# never opens a site; a new box starts off.
legacy_maintenance=$(value_of VTT_MAINTENANCE)
add VTT_MAINTENANCE_PROD "${legacy_maintenance:-off}"
add VTT_MAINTENANCE_EDGE "${legacy_maintenance:-off}"
# Links the server emails and builds. A hostname is served by Caddy over HTTPS (443, no port); a bare IPv4 address has
# no certificate and port 8000 is closed to the world, so that URL only works through an ssh tunnel to the loopback
# port: deploy.sh always passes the hostname, so this branch is for hand-run use.
case "$HOST" in
  *[!0-9.]*) PUBLIC_URL="https://$HOST" ;;
  *) PUBLIC_URL="http://$HOST:8000" ;;
esac
set_value FRONTEND_URL "$PUBLIC_URL"
set_value VTT_PUBLIC_URL "$PUBLIC_URL"

# Production (compose.prod.yml) has its own secrets, never edge's, generated here like the rest.
add PROD_SECRET_KEY "$(openssl rand -hex 32)"
add PROD_SESSION_SECRET "$(openssl rand -hex 32)"
add PROD_ENCRYPTION_KEY "$(fernet_key)"
add PROD_POSTGRES_PASSWORD "$(openssl rand -hex 32)" # hex: safe inside the database URL
# Real outgoing mail for production: the OPERATOR fills these in on the box (never in the repo). Production does not
# start until PROD_SMTP_HOST and PROD_SMTP_FROM are set; it never uses the Mailpit sink.
add PROD_SMTP_HOST ""
add PROD_SMTP_PORT 587
add PROD_SMTP_USER ""
add PROD_SMTP_PASSWORD ""
add PROD_SMTP_STARTTLS true
add PROD_SMTP_FROM ""
# Optional sign-in with Google and GitHub for production: the OPERATOR fills these in on the box after registering the OAuth
# apps (docs/AWS_EDGE.md, "Sign-in with Google and GitHub"). Empty leaves a provider off and never stops production starting;
# `add` never overwrites a value that is already there.
add PROD_GOOGLE_CLIENT_ID ""
add PROD_GOOGLE_CLIENT_SECRET ""
add PROD_GITHUB_CLIENT_ID ""
add PROD_GITHUB_CLIENT_SECRET ""

# How this box signs in to AWS (box-lib.sh): "role" is the EC2 instance role; "keys" is for a server that cannot have one
# (Lightsail). Said once, with VTT_AWS_AUTH=keys on the first deploy, and kept. The OPERATOR fills in the two access keys.
add VTT_AWS_AUTH "${VTT_AWS_AUTH:-role}"
if [ "$(value_of VTT_AWS_AUTH)" = keys ]; then
  add PROD_MEDIA_AWS_ACCESS_KEY_ID "" # the app's: media only
  add PROD_MEDIA_AWS_SECRET_ACCESS_KEY ""
  add OPS_AWS_ACCESS_KEY_ID "" # the host's: backups and metrics only
  add OPS_AWS_SECRET_ACCESS_KEY ""
  add VTT_STANDBY on # a new server beside the live one: the operator sets it to off at the cutover, never a deploy
fi
add VTT_STANDBY off
