#!/bin/sh
# Install or refresh the edge stack on the AWS box. Idempotent: safe to run again at any time. Run from your machine:
#   SSH_CIDR=x.x.x.x/32 deploy/aws-test/deploy.sh <box-ip-or-host> [ssh-key]
# SSH_CIDR is your own address (the same as ssh_cidr in the OpenTofu config): ufw lets SSH and the edge port in from it
# only. It is read from the environment so it is never written into the repo.
# Copies this folder's config, has the HOST generate its secrets (they never leave it), starts the stack, hardens the
# host (harden-host.sh: ufw, fail2ban, swap, unattended-upgrades, Docker log rotation) and enables the 5-minute update
# timer. Needs Docker + docker compose + python3 on the box (the OpenTofu user_data installs them).
set -eu
HOST="${1:?usage: SSH_CIDR=x.x.x.x/32 deploy.sh <ip-or-host> [ssh-key]}"
SSH_CIDR="${SSH_CIDR:?set SSH_CIDR to your own x.x.x.x/32 (the box firewall lets SSH in from it only)}"
KEY="${2:-$HOME/.ssh/id_ed25519_jlcodesource}"
HERE="$(cd "$(dirname "$0")" && pwd)"
SSH="ssh -i $KEY -o StrictHostKeyChecking=accept-new ubuntu@$HOST"

$SSH 'mkdir -p ~/vtt-edge'
scp -q -i "$KEY" "$HERE/compose.yml" "$HERE/make-env.sh" "$HERE/update.sh" \
  "$HERE/vtt-edge-update.service" "$HERE/vtt-edge-update.timer" "$HERE/sshd-hardening.conf" \
  "$HERE/harden-host.sh" "$HERE/docker-daemon.json" "$HERE/20auto-upgrades" "$HERE/fail2ban-sshd.local" "ubuntu@$HOST:vtt-edge/"
$SSH "set -e
cd ~/vtt-edge
chmod +x make-env.sh update.sh harden-host.sh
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
# host hardening last among the host changes: ssh is already key-only, and the rule for this session's CIDR goes in before ufw is enabled
sudo ./harden-host.sh '$SSH_CIDR'
./update.sh
"
echo "edge is up: server http://$HOST:8000  (mailpit: ssh -L 8025:127.0.0.1:8025 ubuntu@$HOST)"
