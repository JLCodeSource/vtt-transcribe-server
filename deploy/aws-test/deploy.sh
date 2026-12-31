#!/bin/sh
# Install or refresh the edge stack on the AWS box. Idempotent: safe to run again at any time. Run from your machine:
#   [PUBLIC_HOST=edge.vtt-transcribe.co.uk] deploy/aws-test/deploy.sh <box-ip-or-host> [ssh-key]
# Copies this folder's config, has the HOST generate its secrets (they never leave it), starts the stack, hardens the
# host (harden-host.sh: ufw, fail2ban, swap, unattended-upgrades, Docker log rotation) and enables the 5-minute update
# timer, then runs audit.sh against the box and fails if any check does
# (DEPLOY_SKIP_AUDIT=1 passes the audit over for one run, with a warning: for a box not fully configured yet).
# Needs Docker + docker compose + python3 on the box (the OpenTofu user_data installs them).
set -eu
HOST="${1:?usage: deploy.sh <ip-or-host> [ssh-key]}" # where to ssh: an address is fine
# The name the links in emails use (HTTPS through Caddy); never the ssh target, so no address lands in the box's links.
PUBLIC_HOST="${PUBLIC_HOST:-edge.vtt-transcribe.co.uk}"
KEY="${2:-$HOME/.ssh/id_ed25519_jlcodesource}"
# VTT_AWS_AUTH=keys on the first deploy to a server with no EC2 instance role (make-env.sh keeps it from then on).
BOX_SETTINGS=""
case "${VTT_AWS_AUTH:-}" in
  "") ;;
  role | keys) BOX_SETTINGS="export VTT_AWS_AUTH='$VTT_AWS_AUTH'" ;;
  *) echo "deploy.sh: VTT_AWS_AUTH must be role or keys" >&2; exit 2 ;;
esac
HERE="$(cd "$(dirname "$0")" && pwd)"
SSH="ssh -i $KEY -o StrictHostKeyChecking=accept-new ubuntu@$HOST"

$SSH 'mkdir -p ~/vtt-edge'
# The stack, then everything harden-host.sh installs.
STACK_FILES="compose.yml Caddyfile make-env.sh update.sh compose.prod.yml update-prod.sh prod-release.env vtt-edge-update.service vtt-edge-update.timer backup-prod.sh restore-prod-backup.sh recover-prod.sh backup-lib.sh aws-auth.sh compose.restore.yml table-counts.sql vtt-edge-backup.service vtt-edge-backup.timer monitor.sh vtt-monitor.service vtt-monitor.timer prune-images.sh migrate-prod-storage.sh"
HARDENING_FILES="sshd-hardening.conf harden-host.sh docker-daemon.json 20auto-upgrades fail2ban-sshd.local mount-data-volume.sh imds-guard.sh vtt-imds-guard.service"
set -- # HOST and KEY are already read: reuse the argument list for the files to copy
for f in $STACK_FILES $HARDENING_FILES; do set -- "$@" "$HERE/$f"; done
scp -q -i "$KEY" "$@" "ubuntu@$HOST:vtt-edge/"
$SSH "set -e
cd ~/vtt-edge
chmod +x make-env.sh update.sh update-prod.sh prune-images.sh backup-prod.sh restore-prod-backup.sh recover-prod.sh backup-lib.sh harden-host.sh monitor.sh mount-data-volume.sh imds-guard.sh migrate-prod-storage.sh
$BOX_SETTINGS
./make-env.sh $PUBLIC_HOST .
docker compose -f compose.yml create --quiet-pull >/dev/null
# the server runs as uid 1000: let it write the fresh volumes
docker run --rm -v vtt-edge_data:/data -v vtt-edge_models:/m -v vtt-edge_jobs:/j -v vtt-edge_uploads:/u alpine:3.20.3 \
  chown -R 1000:1000 /data /m /j /u
sudo cp vtt-edge-update.service vtt-edge-update.timer vtt-edge-backup.service vtt-edge-backup.timer /etc/systemd/system/
sudo cp vtt-monitor.service vtt-monitor.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now vtt-edge-update.timer
sudo systemctl enable --now vtt-edge-backup.timer # nightly production backup (backup-prod.sh)
sudo systemctl enable --now vtt-monitor.timer
# all on-box hardening (sshd drop-in, ufw, fail2ban, swap, updates, Docker logs, the IMDS guard, the data volume):
# the same script OpenTofu's user_data runs
sudo ./harden-host.sh
./update.sh
"
echo "edge is up: https://$PUBLIC_HOST once DNS and certificates are in"
echo "debug over ssh tunnels: ssh -L 8000:127.0.0.1:8000 ubuntu@$HOST (server), ssh -L 8025:127.0.0.1:8025 ubuntu@$HOST (mailpit)"

# The audit is part of the deploy: a box that fails it is not done. Read-only; see docs/AWS_EDGE.md ("Security audit").
# A fresh box fails some checks until production is configured (prod-smtp, prod-admin, user-data-off-root) and DNS is in (banner,
# http-redirect): DEPLOY_SKIP_AUDIT=1 passes the audit over for that run, and says so loudly. Anything but 1 does not.
if [ "${DEPLOY_SKIP_AUDIT:-}" = 1 ]; then
  echo "WARNING: DEPLOY_SKIP_AUDIT=1: the exposure audit was NOT run, so this box is unchecked." >&2
  echo "WARNING: run it by hand once configured: $HERE/audit.sh $HOST" >&2
  exit 0
fi
# Its output is kept so that the last thing printed names the failed checks (the scan prints dozens of lines).
audit_out=$(mktemp)
trap 'rm -f "$audit_out"' EXIT
audit_status=0
"$HERE/audit.sh" "$HOST" "$KEY" >"$audit_out" 2>&1 || audit_status=$?
cat "$audit_out"
if [ "$audit_status" -ne 0 ]; then
  {
    echo "deploy FAILED: the audit found problems:"
    grep '^FAIL' "$audit_out" || echo "(audit.sh exited $audit_status without a FAIL line: see its output above)"
    echo "The stack is deployed. Fix the cause and re-run deploy.sh (or audit.sh)."
    echo "A check that fails only because something is not configured yet (production's SMTP, DNS) can be passed over"
    echo "for one run with DEPLOY_SKIP_AUDIT=1: see docs/AWS_EDGE.md."
  } >&2
  exit 1
fi
