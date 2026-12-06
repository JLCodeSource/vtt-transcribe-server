#!/bin/sh
# Harden the AWS box. Run as root on the box by OpenTofu's user_data (first boot) and by deploy.sh (existing box), never by
# hand, from the folder holding the config files:
#   sudo ./harden-host.sh
# Idempotent: safe to run again at any time. It takes no address: the AWS security group (OpenTofu `ssh_cidr`) is the
# only IP allow-list, so a changed home IP is fixed with one `tofu apply` and ufw can never lock the operator out.
#   - ufw: deny incoming; SSH rate limited (`ufw limit`, fail2ban behind it); 80/443 open for Caddy. Edge (8000) is reachable only
#     through Caddy and is bound to loopback. Docker publishes ports around ufw, so the security group gates anything
#     published, and compose binds only 80/443 beyond loopback (the audit's `listeners` check proves it).
#   - sshd: key-only logins, no root login (sshd-hardening.conf).
#   - unattended-upgrades: daily list refresh + security updates (20auto-upgrades).
#   - fail2ban: sshd jail (fail2ban-sshd.local).
#   - swap: SWAP_SIZE (default 2G) swap file, active now and after reboots.
#   - Docker: json-file log rotation (docker-daemon.json); Docker restarts only when that file changed.
#   - Instance role: only production's server container may reach the metadata service (imds-guard.sh, at every boot).
#   - PostgreSQL's data volume: formatted once and mounted by label at /srv/vtt-pgdata (mount-data-volume.sh).
# HARDEN_ETC, HARDEN_SWAPFILE and HARDEN_SBIN exist so the tests can run this against a temp dir.
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
ETC="${HARDEN_ETC:-/etc}"
SWAPFILE="${HARDEN_SWAPFILE:-/swapfile}"
SWAP_SIZE="${SWAP_SIZE:-2G}"
SBIN="${HARDEN_SBIN:-/usr/local/sbin}"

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

# Host firewall. SSH is allowed in (rate limited) before ufw is enabled, so enabling can never cut this session off.
ufw default deny incoming
ufw default allow outgoing
ufw limit 22/tcp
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

# The metadata hop limit is 2 so production's bridged server can use the box role; no other container may.
install -D -m 755 "$HERE/imds-guard.sh" "$SBIN/vtt-imds-guard"
install -D -m 644 "$HERE/vtt-imds-guard.service" "$ETC/systemd/system/vtt-imds-guard.service"
systemctl daemon-reload
systemctl enable vtt-imds-guard.service
"$SBIN/vtt-imds-guard"

# PostgreSQL's own volume (no user data on the root disk). Skips while OpenTofu has not attached it yet.
"$HERE/mount-data-volume.sh"
