#!/bin/sh
# Harden the AWS box. Run as root on the box by deploy.sh (never by hand), from the folder holding the config files:
#   sudo ./harden-host.sh <ssh-cidr>
# Idempotent: safe to run again at any time. <ssh-cidr> (x.x.x.x/NN, never /0) is who may reach SSH and the edge port
# 8000; it is passed in by the operator and is never stored in the repo.
#   - ufw: deny incoming; 22 and 8000 from the CIDR only; 80/443 open for Caddy. Docker publishes ports around ufw, so
#     compose binds only the intended ports beyond loopback (the audit's `listeners` check proves it).
#   - sshd: key-only logins, no root login (sshd-hardening.conf).
#   - unattended-upgrades: daily list refresh + security updates (20auto-upgrades).
#   - fail2ban: sshd jail (fail2ban-sshd.local).
#   - swap: SWAP_SIZE (default 2G) swap file, active now and after reboots.
#   - Docker: json-file log rotation (docker-daemon.json); Docker restarts only when that file changed.
# HARDEN_ETC and HARDEN_SWAPFILE exist so the tests can run this against a temp dir.
set -eu
CIDR="${1:?usage: harden-host.sh <ssh-cidr, e.g. 203.0.113.4/32>}"
HERE="$(cd "$(dirname "$0")" && pwd)"
ETC="${HARDEN_ETC:-/etc}"
SWAPFILE="${HARDEN_SWAPFILE:-/swapfile}"
SWAP_SIZE="${SWAP_SIZE:-2G}"

# A wrong CIDR would lock us out the moment ufw is enabled: refuse anything that is not x.x.x.x/1-32 (and /0 opens SSH
# to the world, which is what this script exists to prevent).
valid_cidr() {
  printf '%s' "$1" | grep -Eq '^([0-9]{1,3}\.){3}[0-9]{1,3}/([1-9]|[12][0-9]|3[0-2])$' || return 1
  for octet in $(printf '%s' "${1%/*}" | tr '.' ' '); do
    [ "$octet" -le 255 ] || return 1
  done
}
valid_cidr "$CIDR" || { echo "harden-host.sh: '$CIDR' is not a CIDR like 203.0.113.4/32 (and /0 is not allowed)" >&2; exit 2; }

# Key-only SSH, no root login. Validated before sshd is reloaded, and removed again if sshd rejects it, so a bad file can
# never survive to lock us out at the next sshd restart or reboot.
install -D -m 644 "$HERE/sshd-hardening.conf" "$ETC/ssh/sshd_config.d/10-vtt-hardening.conf"
sshd -t || {
  rm -f "$ETC/ssh/sshd_config.d/10-vtt-hardening.conf"
  echo "harden-host.sh: sshd -t rejected the drop-in; removed it" >&2
  exit 1
}
systemctl reload ssh

export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q ufw unattended-upgrades fail2ban

# Host firewall. SSH is allowed in BEFORE ufw is enabled, so enabling can never cut this session off.
ufw default deny incoming
ufw default allow outgoing
ufw allow from "$CIDR" to any port 22 proto tcp
ufw allow from "$CIDR" to any port 8000 proto tcp # edge only: removed with the security-group rule (vtt-edge-close-ports)
ufw allow 80/tcp
ufw allow 443/tcp
ufw --force enable

# Automatic security updates.
install -D -m 644 "$HERE/20auto-upgrades" "$ETC/apt/apt.conf.d/20auto-upgrades"
systemctl enable --now apt-daily.timer
systemctl enable --now apt-daily-upgrade.timer

# fail2ban for sshd.
install -D -m 644 "$HERE/fail2ban-sshd.local" "$ETC/fail2ban/jail.d/vtt-sshd.local"
systemctl enable --now fail2ban
systemctl restart fail2ban

# Swap, so loading a model on the 2 GB box is not OOM-killed.
if ! swapon --show=NAME --noheadings | grep -qx "$SWAPFILE"; then
  if [ ! -e "$SWAPFILE" ]; then
    fallocate -l "$SWAP_SIZE" "$SWAPFILE"
    chmod 600 "$SWAPFILE"
    mkswap "$SWAPFILE"
  fi
  swapon "$SWAPFILE"
fi
grep -q "^$SWAPFILE " "$ETC/fstab" 2>/dev/null || echo "$SWAPFILE none swap sw 0 0" >>"$ETC/fstab"

# Docker log rotation (applies to containers created after the restart; the update timer recreates the server).
if ! cmp -s "$HERE/docker-daemon.json" "$ETC/docker/daemon.json"; then
  install -D -m 644 "$HERE/docker-daemon.json" "$ETC/docker/daemon.json"
  systemctl restart docker
fi
