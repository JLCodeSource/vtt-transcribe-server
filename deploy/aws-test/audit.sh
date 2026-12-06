#!/bin/sh
# Exposure audit for the AWS box. Run from an address the security group allows to ssh; safe to re-run (read-only: it changes nothing).
#   deploy/aws-test/audit.sh <box-ip-or-host> [ssh-key]
# Prints PASS/FAIL per check and exits 1 if any failed, or if the box checks could not run to the end (ssh failed, no "END box"). deploy.sh runs it at its end and fails the deploy on a FAIL. See docs/AWS_EDGE.md ("Security audit") for the check list.
# Run it from an allow-listed address: the port scan then sees 22 as well as 80/443. From elsewhere only 80/443 should
# answer. Edge is reachable only through Caddy: 8000 (and 8080) must be closed.
# Overrides (environment variables):
#   AUDIT_ALLOWED_PORTS  ports allowed to be open / listening beyond loopback (default "22 80 443")
#   AUDIT_UFW_PORTS      ports ufw may have rules for (default "22 80 443")
#   AUDIT_EDGE_URL       the page the banner check reads (default https://edge.vtt-transcribe.co.uk/)
#   AUDIT_REDIRECT_HOSTS hosts whose plain http must redirect to https (default: the edge host, the apex and www)
#   AUDIT_PINNED_IMAGES  third-party images allowed to run; AUDIT_SCAN_PORTS  extra ports to probe
set -u
HOST="${1:?usage: audit.sh <ip-or-host> [ssh-key]}"
KEY="${2:-$HOME/.ssh/id_ed25519_jlcodesource}"
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
. "$HERE/audit-lib.sh" # sets the AUDIT_ALLOWED_PORTS / AUDIT_PINNED_IMAGES defaults

out=$(mktemp)
boxout=$(mktemp)
trap 'rm -f "$out" "$boxout"' EXIT

echo "== from here: what the internet can reach"
# 1-1024, plus the usual database / docker / dev-server / mail ports (mailpit 1025 and 8025 among them).
EXTRA="${AUDIT_SCAN_PORTS:-1025 2375 2376 3000 3306 5000 5432 6379 8000 8025 8080 8443 9000 9090 11434 27017}"
{ seq 1 1024; for p in $EXTRA; do echo "$p"; done; } |
  xargs -P 64 -I{} sh -c 'nc -z -w2 "$1" "$2" >/dev/null 2>&1 && echo "$2"' _ "$HOST" {} | sort -un | check_open_ports "$AUDIT_ALLOWED_PORTS" >>"$out"

# The edge page, through Caddy (8000 is closed), must say it is test data, and plain http must only redirect to https.
EDGE_URL="${AUDIT_EDGE_URL:-https://edge.vtt-transcribe.co.uk/}"
curl -sL -m10 "$EDGE_URL" | check_banner >>"$out"
# Production's apex and www (Caddy sends both to https, www on to the apex) are probed the same way as edge.
EDGE_HOST="${EDGE_URL#https://}"
EDGE_HOST="${EDGE_HOST%%/*}"
for redirect_host in ${AUDIT_REDIRECT_HOSTS:-$EDGE_HOST vtt-transcribe.co.uk www.vtt-transcribe.co.uk}; do
  curl -sI -m10 "http://$redirect_host/" </dev/null | check_http_redirect "$redirect_host" >>"$out"
done

# Secrets are never in the repo: .env is ignored and no tracked file assigns a long secret. Excluded: tests, docs,
# .env.example (placeholders) and CI workflows (throwaway values for the test container, not the box's).
if ! git -C "$REPO" check-ignore -q deploy/aws-test/.env; then
  echo "FAIL repo-secrets: deploy/aws-test/.env is not git-ignored" >>"$out"
elif git -C "$REPO" grep -nEi '(SECRET_KEY|SESSION_SECRET|ENCRYPTION_KEY)[=:] *[A-Za-z0-9_=+/-]{32,}' -- . ':!tests' ':!*.md' ':!.env.example' ':!.github/workflows' >/dev/null; then
  echo "FAIL repo-secrets: a tracked file assigns a long secret value" >>"$out"
else
  echo "PASS repo-secrets: .env is git-ignored and no tracked file holds a secret value" >>"$out"
fi
cat "$out"

echo "== on the box"
box_fail() { echo "FAIL box: $1" | tee -a "$out"; }
# Into a file, not a pipe: dash has no pipefail, and a pipe would hide ssh's exit status behind tee's.
{ cat "$HERE/audit-lib.sh" "$HERE/audit-box.sh"; } |
  ssh -i "$KEY" -o BatchMode=yes -o StrictHostKeyChecking=accept-new "ubuntu@$HOST" \
    "AUDIT_ALLOWED_PORTS='$AUDIT_ALLOWED_PORTS' AUDIT_PINNED_IMAGES='$AUDIT_PINNED_IMAGES' sh -s" >"$boxout"
ssh_status=$?
# audit-box.sh ends by printing "END box": without it the remote shell stopped part way (the sentinel is not shown).
grep -vx 'END box' "$boxout" | tee -a "$out"
if [ "$ssh_status" -ne 0 ]; then
  box_fail "could not run the box checks (ssh exit $ssh_status)"
elif ! grep -qx 'END box' "$boxout"; then
  box_fail "the box checks stopped early (no 'END box' line)"
fi

echo "== summary"
fails=$(grep -c '^FAIL' "$out")
passes=$(grep -c '^PASS' "$out")
echo "$passes passed, $fails failed"
[ "$fails" -eq 0 ]
