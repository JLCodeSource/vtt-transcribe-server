#!/bin/sh
# Install or refresh the edge stack on the AWS box. Idempotent: safe to run again at any time. Run from your machine:
#   deploy/aws-test/deploy.sh <box-ip-or-host> [ssh-key]
# Copies this folder's config, has the HOST generate its secrets (they never leave it), starts the stack and
# enables the 5-minute update timer. Needs Docker + docker compose + python3 on the box (the OpenTofu user_data installs them).
set -eu
HOST="${1:?usage: deploy.sh <ip-or-host> [ssh-key]}"
KEY="${2:-$HOME/.ssh/id_ed25519_jlcodesource}"
HERE="$(cd "$(dirname "$0")" && pwd)"
SSH="ssh -i $KEY -o StrictHostKeyChecking=accept-new ubuntu@$HOST"

$SSH 'mkdir -p ~/vtt-edge'
scp -q -i "$KEY" "$HERE/compose.yml" "$HERE/make-env.sh" "$HERE/update.sh" \
  "$HERE/vtt-edge-update.service" "$HERE/vtt-edge-update.timer" "$HERE/sshd-hardening.conf" "ubuntu@$HOST:vtt-edge/"
$SSH "set -e
cd ~/vtt-edge
chmod +x make-env.sh update.sh
./make-env.sh $HOST .
docker compose -f compose.yml create --quiet-pull >/dev/null
# the server runs as uid 1000: let it write the fresh volumes
docker run --rm -v vtt-edge_data:/data -v vtt-edge_models:/m -v vtt-edge_jobs:/j -v vtt-edge_uploads:/u alpine \
  chown -R 1000:1000 /data /m /j /u
sudo cp vtt-edge-update.service vtt-edge-update.timer /etc/systemd/system/
# key-only ssh, no root login; validate before reloading so a bad file can never lock us out
sudo install -m 644 sshd-hardening.conf /etc/ssh/sshd_config.d/10-vtt-hardening.conf
sudo sshd -t || { sudo rm -f /etc/ssh/sshd_config.d/10-vtt-hardening.conf; echo 'sshd -t rejected the drop-in; removed it' >&2; exit 1; }
sudo systemctl reload ssh
sudo systemctl daemon-reload
sudo systemctl enable --now vtt-edge-update.timer
./update.sh
"
echo "edge is up: server http://$HOST:8000  (mailpit: ssh -L 8025:127.0.0.1:8025 ubuntu@$HOST)"
