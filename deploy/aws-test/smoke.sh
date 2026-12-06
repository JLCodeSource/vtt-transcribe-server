#!/bin/sh
# Live smoke test for the edge: run it after each auto-deploy. Read-only: three GETs, and the audit if asked.
#   deploy/aws-test/smoke.sh [base-url]        (default https://edge.vtt-transcribe.co.uk)
# Probes, one "PASS|FAIL <id>: ..." line each, exit 1 if any fails:
#   health    GET /health: 200, healthy, server_sha and core_sha set (and SMOKE_EXPECT_SERVER_SHA, if given, a prefix match)
#   signin    GET /: the web UI shell that draws the sign-in page
#   api-auth  GET /api/profile without a token: 401 or 403
# Maintenance mode (the site's switch on: VTT_MAINTENANCE_EDGE for edge, VTT_MAINTENANCE_PROD for production when [base-url] is the apex:
# 503 and Caddy's page everywhere except /health) is recognised from GET /: it prints
# "PASS maintenance" and expects 503 from signin and api-auth instead, while health must still pass.
# SMOKE_AUDIT_HOST=<ip-or-host> [SMOKE_AUDIT_KEY=<ssh key>] also runs audit.sh against the box (needs ssh from an allow-listed
# address) and fails on any audit FAIL; it is not repeated here. See docs/AWS_EDGE.md ("Edge smoke test").
set -u
BASE="${1:-https://edge.vtt-transcribe.co.uk}"
BASE="${BASE%/}"
HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/audit-lib.sh" # verdict()
. "$HERE/smoke-lib.sh"

# A failed mktemp leaves an empty path: stop rather than lose a probe's body and report a bogus verdict.
out=""
body=""
audit_out=""
trap 'rm -f "$out" "$body" "$audit_out"' EXIT
for name in out body audit_out; do
  file=$(mktemp) || {
    echo "smoke.sh: mktemp failed (TMPDIR=${TMPDIR:-unset}); cannot run the probes" >&2
    exit 2
  }
  eval "$name=\$file"
done

# probe <path>: the status of GET <path> (000 when nothing answers); the body is left in $body.
probe() {
  : >"$body"
  curl -s -m10 -o "$body" -w '%{http_code}' "$BASE$1" 2>/dev/null || true
}

root_status=$(probe /)
if is_maintenance "$root_status" <"$body"; then
  maintenance=1
  echo "PASS maintenance: Caddy is serving its maintenance page (503); only /health is expected to answer" >>"$out"
else
  maintenance=0
fi
root_body=$(cat "$body")

health_status=$(probe /health)
check_health "$health_status" <"$body" >>"$out"

api_status=$(probe /api/profile)
if [ "$maintenance" = 1 ]; then
  check_maintenance_503 signin "$root_status" >>"$out"
  check_maintenance_503 api-auth "$api_status" >>"$out"
else
  printf '%s' "$root_body" | check_signin "$root_status" >>"$out"
  check_api_refusal "$api_status" >>"$out"
fi
cat "$out"

if [ -n "${SMOKE_AUDIT_HOST:-}" ]; then
  echo "== audit.sh $SMOKE_AUDIT_HOST"
  if "$HERE/audit.sh" "$SMOKE_AUDIT_HOST" ${SMOKE_AUDIT_KEY:+"$SMOKE_AUDIT_KEY"} >"$audit_out" 2>&1; then
    cat "$audit_out"
    echo "PASS audit: audit.sh found no problems" | tee -a "$out"
  else
    cat "$audit_out"
    echo "FAIL audit: audit.sh failed (see its FAIL lines above)" | tee -a "$out"
  fi
fi

echo "== summary"
passes=$(grep -c '^PASS' "$out")
fails=$(grep -c '^FAIL' "$out")
echo "$passes passed, $fails failed"
[ "$fails" -eq 0 ]
