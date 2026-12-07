#!/bin/sh
# Start a locally built edge image with a throwaway dev environment and check that GET /health reports the commits it
# was built from. Run by .github/workflows/edge.yml before anything is pushed.
#   scripts/edge-image-smoke.sh <image> <expected server sha> <expected core sha>
# Prints one "PASS|FAIL ..." line and exits 0 or 1 (2 for a bad call). Needs docker and curl; no jq.
# SMOKE_PORT (default 8000) is the loopback port, SMOKE_TRIES x SMOKE_SLEEP (default 30 x 2 s) how long to wait.
set -u
if [ "$#" -ne 3 ]; then
  echo "usage: $0 <image> <expected server sha> <expected core sha>" >&2
  exit 2
fi
IMAGE=$1
EXPECT_SERVER=$2
EXPECT_CORE=$3
PORT=${SMOKE_PORT:-8000}
TRIES=${SMOKE_TRIES:-30}
SLEEP=${SMOKE_SLEEP:-2}
NAME="vtt-edge-smoke-$$"
. "$(dirname "$0")/../deploy/aws-test/smoke-lib.sh" # json_string

cleanup() { docker rm -f "$NAME" >/dev/null 2>&1; }
trap cleanup EXIT

fail() {
  echo "FAIL edge-image: $1"
  docker logs "$NAME" 2>&1 | tail -n 50
  exit 1
}

# A throwaway dev environment: fresh keys for each run (32 random bytes, urlsafe base64 as Fernet needs), and the
# database is a file inside the container.
key() { head -c 32 /dev/urandom | base64 | tr '+/' '-_'; }
docker run -d --name "$NAME" -p "127.0.0.1:$PORT:8000" \
  -e SECRET_KEY="$(key)" \
  -e ENCRYPTION_KEY="$(key)" \
  -e DATABASE_URL=sqlite+aiosqlite:////tmp/ci.db \
  "$IMAGE" >/dev/null || fail "docker could not start $IMAGE"

body=""
i=0
while [ "$i" -lt "$TRIES" ]; do
  i=$((i + 1))
  if body=$(curl -fs -m5 "http://127.0.0.1:$PORT/health"); then break; fi
  body=""
  sleep "$SLEEP"
done
[ -n "$body" ] || fail "/health did not answer after $TRIES tries"

problems=""
[ "$(json_string status "$body")" = healthy ] || problems="$problems status is not healthy;"
server_sha=$(json_string server_sha "$body")
core_sha=$(json_string core_sha "$body")
[ "$server_sha" = "$EXPECT_SERVER" ] || problems="$problems server_sha '$server_sha' is not the built $EXPECT_SERVER;"
[ "$core_sha" = "$EXPECT_CORE" ] || problems="$problems core_sha '$core_sha' is not the built $EXPECT_CORE;"
[ -z "$problems" ] || fail "/health is wrong:$problems"
echo "PASS edge-image: $IMAGE reports server $server_sha and core $core_sha"
