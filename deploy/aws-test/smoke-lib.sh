#!/bin/sh
# Parsing logic for the edge smoke test (smoke.sh). Each check reads a probe's body on stdin, takes the HTTP status as $1
# and prints one "PASS|FAIL <id> <detail>" line; the exit status is 0 for a pass, 1 for a fail. Uses verdict() from
# audit-lib.sh, which the runner sources first.

# json_string <key> "<json>": the first string value of the key (no jq on the runners; /health's JSON is flat enough).
json_string() {
  printf '%s' "$2" | grep -o "\"$1\" *: *\"[^\"]*\"" | head -n 1 | sed 's/.*: *"\(.*\)"/\1/'
}

# status_problem <got> <want>: prints a problem (with a leading space, ready to append to a message) unless they match.
status_problem() {
  [ "$1" = "$2" ] || printf ' status %s, not %s' "${1:-none}" "$2"
}

# check_health <status>: stdin is the body of GET /health.
check_health() {
  body=$(cat)
  problems=$(status_problem "$1" 200)
  [ "$(json_string status "$body")" = healthy ] || problems="$problems not healthy"
  server_sha=$(json_string server_sha "$body")
  core_sha=$(json_string core_sha "$body")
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

# check_signin <status>: stdin is the body of GET / (the web UI's shell, which draws the sign-in page in the browser).
check_signin() {
  body=$(cat)
  problems=$(status_problem "$1" 200)
  printf '%s' "$body" | grep -q 'id="app"' || problems="$problems no web UI root (id=\"app\") in the page"
  verdict signin "$problems" "the sign-in page is not served:" "the web UI is served (the sign-in page draws in it)"
}

# check_api_refusal <status>: the status of an API route that needs a token (GET /api/profile), asked for without one.
check_api_refusal() {
  case "$1" in
    401 | 403) verdict api-auth "" "" "a request without a token is refused ($1)" ;;
    *) verdict api-auth " status ${1:-none}, want 401 or 403" "an API route is not refusing a request without a token:" "" ;;
  esac
}

# is_maintenance <status>: stdin is the body of GET /. Succeeds when Caddy is answering with its maintenance page: a 503 whose
# <body> carries data-vtt-maintenance (both sites' pages do; a crashed upstream's 503 does not).
is_maintenance() {
  [ "$1" = 503 ] && grep -q 'data-vtt-maintenance'
}

# check_maintenance_503 <id> <status>: in maintenance every route but /health answers 503; prints the verdict for <id>.
check_maintenance_503() {
  verdict "$1" "$(status_problem "$2" 503)" "maintenance is on but the route still answers:" "503 (maintenance mode: only /health answers)"
}
