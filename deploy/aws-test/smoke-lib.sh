#!/bin/sh
# Parsing logic for the edge smoke test (smoke.sh). Each check reads a probe's body on stdin, takes the HTTP status as $1
# and prints one "PASS|FAIL <id> <detail>" line; the exit status is 0 for a pass, 1 for a fail. Uses verdict() from
# audit-lib.sh, which the runner sources first.

# check_health <status>: stdin is the body of GET /health.
check_health() {
  body=$(cat)
  problems=""
  [ "$1" = 200 ] || problems=" status ${1:-none}, not 200"
  printf '%s' "$body" | grep -q '"status" *: *"healthy"' || problems="$problems not healthy"
  server_sha=$(printf '%s' "$body" | grep -o '"server_sha" *: *"[^"]*"' | head -n 1 | sed 's/.*: *"\(.*\)"/\1/')
  core_sha=$(printf '%s' "$body" | grep -o '"core_sha" *: *"[^"]*"' | head -n 1 | sed 's/.*: *"\(.*\)"/\1/')
  for sha in "server_sha=$server_sha" "core_sha=$core_sha"; do
    case "${sha#*=}" in "" | unknown) problems="$problems ${sha%%=*} unknown" ;; esac
  done
  if [ -n "${SMOKE_EXPECT_SERVER_SHA:-}" ]; then
    case "$SMOKE_EXPECT_SERVER_SHA" in
      "$server_sha"*) : ;;
      *) problems="$problems server_sha $server_sha is not the expected $SMOKE_EXPECT_SERVER_SHA" ;;
    esac
  fi
  verdict health "$problems" "the server's /health is wrong:" "healthy (server $server_sha, core $core_sha)"
}
