#!/bin/sh
# Wait for the edge box to serve a given commit: poll GET <base-url>/health every EDGE_POLL_INTERVAL seconds (default
# 300, the box's own update interval) up to EDGE_POLLS times (default 8, about 35 minutes), until build.server_sha is
# a prefix of the commit. Public HTTPS only; maintenance mode does not matter because /health still answers.
#   scripts/edge-smoke-wait.sh <base-url> <commit>
# Prints a PASS or FAIL line; exit 0 when the box serves the commit, 1 when it never did, 2 for a bad call.
set -u
if [ "$#" -ne 2 ]; then
  echo "usage: $0 <base-url> <commit>" >&2
  exit 2
fi
BASE=${1%/}
COMMIT=$2
INTERVAL=${EDGE_POLL_INTERVAL:-300}
POLLS=${EDGE_POLLS:-8}
. "$(dirname "$0")/../deploy/aws-test/smoke-lib.sh" # json_string

seen="no answer"
i=0
while [ "$i" -lt "$POLLS" ]; do
  i=$((i + 1))
  if body=$(curl -s -m10 "$BASE/health"); then
    server_sha=$(json_string server_sha "$body")
    case "${server_sha:-unknown}" in
      unknown) ;;
      *)
        case "$COMMIT" in
          "$server_sha"*)
            echo "PASS edge-wait: $BASE serves $server_sha (poll $i of $POLLS)"
            exit 0
            ;;
        esac
        ;;
    esac
    seen="server_sha ${server_sha:-unset}"
  else
    seen="no answer"
  fi
  echo "poll $i of $POLLS: $seen, waiting for $COMMIT"
  [ "$i" -lt "$POLLS" ] && sleep "$INTERVAL"
done
echo "FAIL edge-wait: $BASE did not serve $COMMIT after $POLLS polls (last: $seen)"
exit 1
