#!/bin/sh
# The box half of the exposure audit. Not run directly: audit.sh pipes audit-lib.sh and this file into `sh -s` over ssh.
# Prints one "PASS|FAIL <id>: <detail>" line per check, then "END box". Secret values are read but never printed.
DIR="${AUDIT_DIR:-$HOME/vtt-edge}"
cd "$DIR" || { echo "FAIL box: $DIR not found"; exit 1; }

# Production's containers (compose project vtt-prod), named once for every probe below.
PROD_SERVER=vtt-prod-server-1
PROD_DB=vtt-prod-db-1

# env_value <KEY>: the value docker compose uses for KEY in .env, i.e. the last one (empty if absent).
env_value() { sed -n "s/^$1=//p" .env | tail -n 1; }

sudo sshd -T | check_sshd
ss -ltnH | check_listeners "$AUDIT_ALLOWED_PORTS" "80 443" # Caddy must be up

# Containers: every running one on the host, edge or production.
# shellcheck disable=SC2046
docker inspect $(docker ps -q) --format '{{.Name}} priv={{.HostConfig.Privileged}} net={{.HostConfig.NetworkMode}} pid={{.HostConfig.PidMode}} capadd={{.HostConfig.CapAdd}} mounts={{range .Mounts}}{{.Source}}->{{.Destination}} {{end}}' | check_containers

# Images the update timer could pull: what compose runs, plus a SERVER_IMAGE override in .env (the rollback pin).
{ docker compose -f compose.yml config --images; env_value SERVER_IMAGE; } | check_images "$AUDIT_PINNED_IMAGES"

# Production: pinned release and database images, and real SMTP (never the Mailpit sink edge uses).
# The applied tag (.release.env) exists only after production's first run: until then, audit the shipped one.
RELEASE_ENV=.release.env
[ -f "$RELEASE_ENV" ] || RELEASE_ENV=prod-release.env
docker compose -f compose.prod.yml --env-file .env --env-file "$RELEASE_ENV" config --images | check_prod_images "$AUDIT_PINNED_IMAGES"
env_value PROD_SMTP_HOST | check_prod_smtp

# Optional sign-in: when a provider's client ID is set its secret must be too. Only "set" or "unset" is passed on, never a value.
for name in google github; do
  upper=$(upcase "$name")
  [ -n "$(env_value "PROD_${upper}_CLIENT_ID")" ] && id_state=set || id_state=unset
  [ -n "$(env_value "PROD_${upper}_CLIENT_SECRET")" ] && secret_state=set || secret_state=unset
  printf '%s %s %s\n' "$name" "$id_state" "$secret_state"
done | check_prod_oauth

# Maintenance switches (Caddyfile), one per site: what .env asks for (the site's key, else the older VTT_MAINTENANCE)
# against what the running Caddy was created with.
docker compose -f compose.yml exec -T caddy printenv VTT_MAINTENANCE_PROD </dev/null 2>/dev/null | check_maintenance prod "$(env_value VTT_MAINTENANCE_PROD)" "$(env_value VTT_MAINTENANCE)"
docker compose -f compose.yml exec -T caddy printenv VTT_MAINTENANCE_EDGE </dev/null 2>/dev/null | check_maintenance edge "$(env_value VTT_MAINTENANCE_EDGE)" "$(env_value VTT_MAINTENANCE)"

# Caddy's data volume holds the certificates' private keys: only root reads it, so it needs sudo.
caddy_data=$(docker volume inspect --format '{{.Mountpoint}}' vtt-edge_caddy_data)
{
  stat -c '%a %n' .env "$RELEASE_ENV" compose.yml compose.prod.yml prod-release.env Caddyfile update.sh update-prod.sh make-env.sh "$HOME/.ssh" "$HOME/.ssh/authorized_keys"
  sudo stat -c '%a %n' "$caddy_data"
  sudo find "$caddy_data" -name '*.key' -exec stat -c '%a %n' {} +
} | check_modes

# Secrets live only on the host: none of the .env secret values may be baked into an image or its history.
secret_keys="
  SECRET_KEY
  SESSION_SECRET
  ENCRYPTION_KEY
  PROD_SECRET_KEY
  PROD_SESSION_SECRET
  PROD_ENCRYPTION_KEY
  PROD_POSTGRES_PASSWORD
  PROD_SMTP_PASSWORD
  PROD_GOOGLE_CLIENT_SECRET
  PROD_GITHUB_CLIENT_SECRET
  PROD_MEDIA_AWS_SECRET_ACCESS_KEY
  OPS_AWS_SECRET_ACCESS_KEY
"
leaked=""
for image in $(docker ps --format '{{.Image}}'); do
  dump=$(docker image inspect "$image"; docker history --no-trunc "$image")
  for key in $secret_keys; do
    value=$(env_value "$key")
    [ -n "$value" ] && printf '%s' "$dump" | grep -qF -- "$value" && leaked="$leaked $key-in-$image"
  done
done
verdict secrets "$leaked" "secret value found in an image:" "no .env secret appears in a running image or its history"

# The timer is what keeps edge current: it must be on.
state=$(systemctl is-active vtt-edge-update.timer)
verdict timer "$([ "$state" = active ] || echo "vtt-edge-update.timer is $state")" "update timer not active: " "update timer active"

# The nightly production backup runs from its own timer: it must be on.
state=$(systemctl is-active vtt-edge-backup.timer)
verdict backup-timer "$([ "$state" = active ] || echo "vtt-edge-backup.timer is $state")" "backup timer not active: " "backup timer active"

# IMDSv2 only: a plain (token-less) metadata request must be refused.
code=$(curl -s -o /dev/null -m5 -w '%{http_code}' http://169.254.169.254/latest/meta-data/)
verdict imds "$([ "$code" = 401 ] || echo "HTTP $code without a token")" "metadata service answers without a token: " "metadata service needs a token (IMDSv2)"

# No user data on the OS drive: PostgreSQL on its volume, media in S3, the old volumes gone, and
# nothing older than a day in the processing cache. Each probe prints one "<key> <value>" line.
jobs_volume=$(docker volume inspect --format '{{.Mountpoint}}' vtt-prod_jobs 2>/dev/null)
{
  echo "pgdata-mount $(findmnt -n -o TARGET --target /srv/vtt-pgdata/pgdata 2>/dev/null || echo missing)"
  echo "db-source $(docker inspect "$PROD_DB" --format '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}{{.Type}}:{{.Source}}{{end}}{{end}}' 2>/dev/null)"
  echo "media-store $(docker inspect "$PROD_SERVER" --format '{{range .Config.Env}}{{println .}}{{end}}' 2>/dev/null | sed -n 's/^VTT_MEDIA_STORE=//p')"
  echo "old-volumes $(docker volume ls -q | grep -xE 'vtt-prod_(pgdata|data|uploads)' | tr '\n' ' ')"
  echo "stale-cache $([ -n "$jobs_volume" ] && sudo find "$jobs_volume" -type f -mmin +1440 | wc -l)"
} | check_user_data_off_root

# Production needs an active administrator, or sign-ups wait with nobody told. `manage list` prints id, email and flags;
# the check keeps only the count. A stopped production prints nothing, which fails.
docker exec "$PROD_SERVER" python -m vtt_server.manage list </dev/null 2>/dev/null | check_prod_admin

# Only production's server container may reach the instance role (imds-guard.sh); iptables needs root.
{ sudo iptables -S DOCKER-USER; sudo iptables -S VTT-IMDS; } 2>/dev/null | check_imds_guard

# Host hardening (harden-host.sh): firewall, automatic security updates, brute-force protection, swap, log rotation.
sudo ufw status verbose | check_ufw "$AUDIT_UFW_PORTS"
{
  apt-config dump APT::Periodic
  echo "apt-daily-upgrade.timer $(systemctl is-active apt-daily-upgrade.timer)"
  echo "unattended-upgrades $(dpkg-query -W -f='${db:Status-Status}' unattended-upgrades 2>&1)"
} | check_unattended_upgrades
sudo fail2ban-client status | check_fail2ban
swapon --show --noheadings --bytes | check_swap
sudo cat /etc/docker/daemon.json | check_docker_logs

# audit.sh treats a run without this line as a failure: it proves the script was read and run to the end.
echo "END box"
