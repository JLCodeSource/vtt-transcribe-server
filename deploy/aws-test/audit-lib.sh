#!/bin/sh
# Parsing logic for the AWS box exposure audit (audit.sh). Pure functions: each reads a probe's raw output on stdin and
# prints one "PASS|FAIL <id> <detail>" line; the exit status is 0 for a pass, 1 for a fail.

# What docs/AWS_EDGE.md documents as open, and the one third-party image allowed. Both runners read these.
: "${AUDIT_ALLOWED_PORTS:=22 80 443}" # edge (8000) is reachable only through Caddy: a listener or open port there fails
: "${AUDIT_PINNED_IMAGES:=axllent/mailpit:v1.21 caddy:2.8.4-alpine postgres:16.9-alpine}" # keep in step with compose.yml (tests check)
: "${AUDIT_UFW_PORTS:=22 80 443}" # the same list; kept apart so a ufw rule for any other port still fails on its own
: "${AUDIT_IMDS_ALLOWED:=172.31.41.20 172.31.42.20}" # production's server addresses: as ALLOWED in imds-guard.sh

# verdict <id> <problems> <fail text> <pass text>: print FAIL (and return 1) when <problems> is not empty, else PASS.
verdict() {
  if [ -n "$2" ]; then
    echo "FAIL $1: $3$2"
    return 1
  fi
  echo "PASS $1: $4"
}

# upcase "<text>": the text in upper case (for env var names built from a provider or site name).
upcase() { printf '%s' "$1" | tr 'a-z' 'A-Z'; }

# in_list "<space separated list>" "<item>": succeeds when the item is in the list.
in_list() { case " $1 " in *" $2 "*) return 0 ;; *) return 1 ;; esac; }

# has_line "<text>" <grep options and pattern>: succeeds when the pattern matches a line of the text (quiet grep).
has_line() {
  text=$1
  shift
  printf '%s\n' "$text" | grep "$@" >/dev/null
}

# not_allowed "<allowed ports>" "<ports, one per line or space separated>": print the ports that are not allowed, each
# with a leading space (ready to append to a message).
not_allowed() {
  for port in $2; do
    in_list "$1" "$port" || printf ' %s' "$port"
  done
}

# check_open_ports "<allowed ports, space separated>": stdin is the open ports found by the scan, one per line.
check_open_ports() {
  verdict ports "$(not_allowed "$1" "$(cat)")" "open but not documented:" "only documented ports are open (allowed: $1)"
}

# check_banner: stdin is the edge page's HTML, fetched through Caddy. It must say it is test data (a banner in the UI).
check_banner() {
  page=$(cat)
  passed="the edge page says it is test data"
  problem=""
  if printf '%s' "$page" | grep -q 'data-vtt-maintenance'; then
    passed="edge is in maintenance (Caddy's page); the app's banner is checked once it is back"
  elif ! printf '%s' "$page" | grep -qi 'test data'; then
    problem=" no 'test data only' (or no answer)"
  fi
  verdict banner "$problem" "the edge page does not say it is test data:" "$passed"
}

# check_http_redirect [host]: stdin is the response headers of a plain-http request to the host (edge, apex or www).
# Caddy must answer 301/308 with a Location on https, never serve content over http.
check_http_redirect() {
  host=${1:+ for $1}
  headers=$(cat)
  code=$(printf '%s\n' "$headers" | awk 'NR == 1 { print $2 }')
  redirects=no
  { [ "$code" = 301 ] || [ "$code" = 308 ]; } && printf '%s\n' "$headers" | grep -qi '^location: https://' && redirects=yes
  verdict http-redirect "$([ "$redirects" = yes ] || echo " status ${code:-none}, not a redirect to https")" \
    "plain http is not redirected to https$host:" "plain http$host only redirects to https"
}

# check_sshd: stdin is `sshd -T` (effective settings, lower-case "key value" lines).
check_sshd() {
  settings=$(cat)
  bad=""
  for want in "passwordauthentication no" "kbdinteractiveauthentication no" "permitrootlogin no" \
      "pubkeyauthentication yes" "permitemptypasswords no"; do
    has_line "$settings" -x "$want" || bad="$bad ${want% *} (want ${want#* })"
  done
  verdict ssh "$bad" "not key-only / root login possible:" "key-only, no password, no root login"
}

# check_listeners "<allowed ports>" ["<required ports>"]: stdin is `ss -ltnH` on the box. Loopback listeners (mailpit's UI
# on 127.0.0.1:8025, the resolver) are fine; any other listener must be on an allowed port, and every required port
# (Caddy's 80 and 443) must have one.
check_listeners() {
  exposed=$(awk '{ n = split($4, p, ":"); a = substr($4, 1, length($4) - length(p[n]) - 1)
                   if (a !~ /^127\./ && a !~ /^\[::1\]/) print p[n] }' | sort -un)
  # shellcheck disable=SC2086
  missing=$(not_allowed "$(echo $exposed)" "${2:-}") # the required ports nothing listens on
  problems="$(not_allowed "$1" "$exposed")"
  [ -n "$problems" ] && problems="listening beyond loopback but not documented:$problems"
  [ -n "$missing" ] && problems="$problems${problems:+; }not listening:$missing"
  verdict listeners "$problems" "" "only documented ports listen beyond loopback (mailpit is loopback only)"
}

# check_containers: stdin has one line per running container, from
#   docker inspect --format '{{.Name}} priv={{.HostConfig.Privileged}} net={{.HostConfig.NetworkMode}}
#     pid={{.HostConfig.PidMode}} capadd={{.HostConfig.CapAdd}} mounts={{range .Mounts}}{{.Source}}->{{.Destination}} {{end}}'
check_containers() {
  bad=$(awk '{ for (i = 2; i <= NF; i++) {
                 if ($i == "priv=true") printf " %s privileged;", $1
                 else if ($i == "net=host" || $i == "pid=host") printf " %s %s;", $1, $i
                 else if ($i ~ /^capadd=\[[^]]/) printf " %s %s;", $1, $i
                 else if ($i ~ /docker\.sock/) printf " %s mounts docker.sock;", $1 } }')
  verdict containers "$bad" "unsafe settings:" "none privileged, host-networked or with the Docker socket or extra capabilities"
}

# check_images "<pinned third-party images, space separated>": stdin is the images the stack would run
# (`docker compose config --images`, plus any SERVER_IMAGE override in .env), one per line. Ours must come from
# ghcr.io/jlcodesource/; anything else must be one of the explicitly pinned images.
check_images() {
  bad=""
  while read -r image; do
    [ -n "$image" ] || continue
    case "$image" in
      ghcr.io/jlcodesource/*) ;;
      *) in_list "$1" "$image" || bad="$bad $image" ;;
    esac
  done
  verdict images "$bad" "not ours and not pinned:" "only ghcr.io/jlcodesource/* images plus the pinned: $1"
}

# check_modes: stdin is `stat -c '%a %n'` for the files that matter on the box. Secrets and keys must be private
# (.env, authorized_keys and Caddy's certificate .key files 600, .ssh 700); everything else must not be world-writable.
# Only a file named exactly .env holds secrets: prod-release.env and .release.env hold nothing but a public release tag.
check_modes() {
  bad=$(awk '{ want = ""
               if ($2 ~ /(^|\/)\.env$/ || $2 ~ /authorized_keys$/ || $2 ~ /\.key$/) want = "600"
               else if ($2 ~ /\.ssh$/) want = "700"
               if (want != "") { if ($1 != want) printf " %s is %s (want %s);", $2, $1, want }
               else if ($1 ~ /[2367]$/) printf " %s is world-writable (%s);", $2, $1 }')
  verdict modes "$bad" "too open:" "secrets and keys are private, nothing is world-writable"
}

# check_swap [min bytes]: stdin is `swapon --show --noheadings --bytes` (NAME TYPE SIZE USED PRIO). The box has 2 GB of
# RAM, so model loading needs swap to survive: at least ~2 GB (default) of active swap in total.
check_swap() {
  total=$(awk '{ sum += $3 } END { print sum + 0 }')
  min="${1:-2000000000}"
  verdict swap "$([ "$total" -ge "$min" ] || echo "$((total / 1048576)) MiB active, want at least $((min / 1048576)) MiB")" \
    "not enough swap:" "swap active ($((total / 1048576)) MiB)"
}

# check_docker_logs: stdin is /etc/docker/daemon.json. Container logs grow without limit by default and would fill the
# 30 GB disk: the json-file driver must be set with max-size and max-file.
check_docker_logs() {
  config=$(cat)
  bad=""
  for want in json-file max-size max-file; do
    has_line "$config" "\"$want\"" || bad="$bad $want"
  done
  verdict docker-logs "$bad" "Docker daemon log rotation is missing:" "json-file logs rotate (max-size and max-file set)"
}

# check_unattended_upgrades: stdin is `apt-config dump APT::Periodic` followed by two probe lines the box prints:
#   apt-daily-upgrade.timer <systemctl is-active>
#   unattended-upgrades <dpkg status: "installed" when the package is there>
# Security updates must be on (daily list refresh + upgrade), the package present, and its systemd timer running.
check_unattended_upgrades() {
  facts=$(cat)
  bad=""
  for key in Update-Package-Lists Unattended-Upgrade; do
    has_line "$facts" -E "^APT::Periodic::$key \"[1-9][0-9]*\";" || bad="$bad APT::Periodic::$key is not on;"
  done
  has_line "$facts" -x 'apt-daily-upgrade.timer active' || bad="$bad apt-daily-upgrade.timer is not active;"
  has_line "$facts" -x 'unattended-upgrades installed' || bad="$bad unattended-upgrades package is not installed;"
  verdict updates "$bad" "automatic security updates are not on:" "unattended-upgrades installed, enabled daily, timer active"
}

# check_fail2ban: stdin is `fail2ban-client status`; the sshd jail must be listed. A stopped daemon prints nothing.
check_fail2ban() {
  jails=$(sed -n 's/.*Jail list:[[:space:]]*//p')
  verdict fail2ban "$(in_list "$(printf '%s' "$jails" | tr -d ',')" sshd || echo " sshd jail not running (jails: ${jails:-none})")" \
    "brute-force protection is off:" "fail2ban is running the sshd jail"
}

# check_ufw "<documented ports>": stdin is `ufw status verbose`. The host firewall must be active and deny incoming by
# default, rate-limit SSH (22 LIMIT, from anywhere: the AWS security group is the only IP allow-list) and have rules for
# no other ports than the documented ones. Docker publishes ports around ufw, so ufw never sees the published ones:
# the security group gates those, and check_listeners covers what is actually exposed.
check_ufw() {
  rules=$(cat)
  bad=""
  has_line "$rules" -x 'Status: active' || bad="$bad ufw is inactive;"
  has_line "$rules" -E '^Default: deny \(incoming\)' || bad="$bad default for incoming is not deny;"
  # one "<port> <ALLOW|LIMIT>" per rule ("<port>/tcp [(v6)] ALLOW IN <source>")
  actions=$(printf '%s\n' "$rules" | awk '/ (ALLOW|LIMIT) / { sub(/\/.*/, "", $1); for (i = 2; i <= NF; i++) if ($i == "ALLOW" || $i == "LIMIT") print $1, $i }')
  for port in $(not_allowed "$1" "$(printf '%s\n' "$actions" | awk '{ print $1 }' | sort -un)"); do
    bad="$bad port $port is open but not documented;"
  done
  printf '%s\n' "$actions" | grep -qx '22 LIMIT' || bad="$bad port 22 is not rate limited (want ufw limit 22/tcp);"
  verdict ufw "$bad" "host firewall problems:" "ufw active, deny by default, SSH rate limited, only documented ports"
}

# check_prod_images "<pinned third-party images>": stdin is the images production would run (`docker compose -f
# compose.prod.yml ... config --images`), one per line. Production must never follow a moving tag: ours must be a release
# of the local variant (<version>-local) or a digest; anything else must be one of the pinned images.
check_prod_images() {
  bad=""
  while read -r image; do
    [ -n "$image" ] || continue
    case "$image" in
      ghcr.io/jlcodesource/vtt-transcribe-server@sha256:*) ;;
      ghcr.io/jlcodesource/vtt-transcribe-server:*)
        printf '%s\n' "${image#*:}" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+-local$' || bad="$bad $image"
        ;;
      *) in_list "$1" "$image" || bad="$bad $image" ;;
    esac
  done
  verdict prod-images "$bad" "not a pinned release or pinned image:" "production runs a pinned release (<version>-local) and the pinned: $1"
}

# check_prod_smtp: stdin is the value of PROD_SMTP_HOST in the box's .env (empty or absent when unset). Production sends
# real mail: unset, or pointing at a local sink (Mailpit, MailHog, loopback), fails.
check_prod_smtp() {
  host=$(tail -n 1 | tr 'A-Z' 'a-z') # the last value wins, as in docker compose (make-env.sh leaves an empty placeholder first)
  case "$host" in
    "") problem=" PROD_SMTP_HOST is not set (production does not start without it)" ;;
    mailpit* | mailhog* | localhost* | 127.* | ::1 | "[::1]") problem=" PROD_SMTP_HOST is a local sink ($host)" ;;
    *) problem="" ;;
  esac
  verdict prod-smtp "$problem" "production would not send real mail:" "production uses a real SMTP server, not a local sink"
}

# check_prod_oauth: stdin has one line per provider, "<provider> <id: set|unset> <secret: set|unset>" (the box passes only whether
# each value is set, never the value). Sign-in is optional, so no provider at all passes; a provider with an ID but no secret
# fails, because the server then leaves it off silently and the sign-in page just never offers it.
check_prod_oauth() {
  problems=""
  summary=""
  while read -r name id_state secret_state; do
    if [ "$id_state" = set ] && [ "$secret_state" != set ]; then
      problems="$problems $name has a client ID but no client secret (PROD_$(upcase "$name")_CLIENT_SECRET);"
    fi
    if [ "$id_state" = set ] && [ "$secret_state" = set ]; then state=on; else state=off; fi
    summary="$summary $name $state,"
  done
  summary="${summary%,})"
  verdict prod-oauth "$problems" "sign-in is half configured:" "every provider with a client ID has its secret (${summary# }"
}

# check_maintenance <prod|edge> "<VTT_MAINTENANCE_<SITE> in .env>" "<VTT_MAINTENANCE in .env>": stdin is that site's switch
# inside the running Caddy. The site's own key wins; unset, it falls back to the older single VTT_MAINTENANCE, and unset
# again is off, as in compose.yml. Informational when .env and Caddy agree (either state passes); fails when .env was
# changed but Caddy not yet recreated, or the value is not on/off.
check_maintenance() {
  site=$1
  key="VTT_MAINTENANCE_$(upcase "$site")"
  wanted=${2:-${3:-off}}
  running=$(tail -n 1)
  running=${running:-off}
  case "$wanted" in
    on) meaning="$site answers 503 everywhere but /health" ;;
    off) meaning="$site served normally" ;;
    *) meaning="" ;;
  esac
  if [ -z "$meaning" ]; then
    problem=" $key=$wanted in .env is neither on nor off (Caddy treats it as off)"
  elif [ "$running" != "$wanted" ]; then
    problem=" .env says $wanted but Caddy runs with $running: run ./update.sh to recreate it"
  else
    problem=""
  fi
  verdict "maintenance-$site" "$problem" "switch not applied:" "$wanted ($meaning)"
}

# check_user_data_off_root: stdin is "<key> <value>" lines from the box (audit-box.sh). No user data on the OS drive:
# PostgreSQL's folder on the mounted data volume and bound into the database container, uploads in S3, the old Docker
# volumes deleted (migrate-prod-storage.sh --cleanup) and nothing older than a day in the processing cache.
check_user_data_off_root() {
  mount=missing source="" store="" old="" stale=0
  while read -r key value; do
    case "$key" in
      pgdata-mount) mount=${value:-missing} ;;
      db-source) source=$value ;;
      media-store) store=$value ;;
      old-volumes) old=$value ;;
      stale-cache) stale=${value:-0} ;;
    esac
  done
  problems=""
  case "$mount" in
    /srv/vtt-pgdata) ;;
    missing) problems="$problems the data volume is not mounted at /srv/vtt-pgdata;" ;;
    /) problems="$problems /srv/vtt-pgdata/pgdata is on the root disk;" ;;
    *) problems="$problems /srv/vtt-pgdata/pgdata is on $mount, not the data volume;" ;;
  esac
  [ "$source" = bind:/srv/vtt-pgdata/pgdata ] ||
    problems="$problems the database's data is ${source:-unknown}, not the data volume (a Docker volume is on the root disk);"
  [ "$store" = s3 ] || problems="$problems production's media store is ${store:-unknown}, not s3;"
  [ -z "$old" ] || problems="$problems old volumes still hold data: $old (run migrate-prod-storage.sh --cleanup);"
  [ "$stale" -eq 0 ] || problems="$problems $stale cached file(s) older than a day in vtt-prod_jobs;"
  verdict user-data-off-root "$problems" "user data on the root disk:" \
    "PostgreSQL on its own volume, media in S3, no old volumes, no stale cache"
}

# check_imds_guard ["<allowed addresses>", default AUDIT_IMDS_ALLOWED]: stdin is `iptables -S DOCKER-USER` and `iptables -S VTT-IMDS` (imds-guard.sh).
# DOCKER-USER must send metadata traffic to VTT-IMDS, which returns for production's server only and drops the rest.
check_imds_guard() {
  allowed=${1:-$AUDIT_IMDS_ALLOWED}
  rules=$(cat)
  problems=""
  has_line "$rules" -qxF -- "-A DOCKER-USER -d 169.254.169.254/32 -j VTT-IMDS" ||
    problems="$problems DOCKER-USER does not send metadata traffic to VTT-IMDS;"
  [ "$(printf '%s\n' "$rules" | grep -- '^-A VTT-IMDS ' | tail -n 1)" = "-A VTT-IMDS -j DROP" ] ||
    problems="$problems VTT-IMDS does not end by dropping;"
  # every source the chain lets through, a single address shown bare (a wider range keeps its /length and fails)
  for source in $(printf '%s\n' "$rules" | sed -n 's|^-A VTT-IMDS -s \([^ ]*\) -j RETURN$|\1|p' | sed 's|/32$||'); do
    in_list "$allowed" "$source" || problems="$problems $source may reach the role;"
  done
  verdict imds-guard "$problems" "containers other than production's server can reach the instance role:" \
    "only production's server ($allowed) can reach the instance role"
}

# check_prod_admin: stdin is `manage list` from production's server (rows "<id> TAB <email> TAB <flags>", flags being
# admin, inactive, pending). Sign-ups wait as pending until an administrator approves them, and the request-received
# email goes to the administrators: with none, nobody hears about a request. Passes with one or more active (admin and
# not inactive) administrators and prints only the count, never an address. Nothing readable (production down) fails too.
check_prod_admin() {
  admins=$(awk -F'\t' '$1 ~ /^[0-9]+$/ && NF >= 3 { flags = " " $3 " "; if (flags ~ / admin / && flags !~ / inactive /) count++ } END { print count + 0 }')
  problem=""
  [ "$admins" -gt 0 ] || problem=" production has no active administrator, or its accounts could not be read: sign-ups wait unseen (on the box: docker compose -p vtt-prod exec -T server python -m vtt_server.manage promote EMAIL)"
  verdict prod-admin "$problem" "nobody can approve sign-ups:" "$admins active administrator(s)"
}
