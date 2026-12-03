#!/bin/sh
# The full strict check, in containers (the host has no node or uv): Python (ruff format, ruff check, pytest -W error)
# and the frontend (svelte-check with warnings failing, ESLint, Prettier, Vitest). Needs Docker. Run from anywhere.
#
# Every step runs even when an earlier one fails, so one run shows all the failures. Each step passes or fails by its
# own command's exit status. The summary at the end names every step, and the exit status is non-zero if any failed.
# Each step is its own container, as the calling user, with HOME and the uv cache and venv in /tmp/check (a scratch
# directory on the host, removed on exit), so the steps share one venv and one npm cache and nothing is left root-owned.
set -u
cd "$(dirname "$0")/.."
PY_IMAGE=ghcr.io/astral-sh/uv:python3.12-bookworm-slim
NODE_IMAGE=node:22-slim

SCRATCH=$(mktemp -d "${TMPDIR:-/tmp}/vtt-check.XXXXXX")
trap 'rm -rf "$SCRATCH"' EXIT
SUMMARY="$SCRATCH/summary"
: > "$SUMMARY"
FAILED=0

# step <name> <image> <directory under the repo> <command>
step() {
  echo "==> $1"
  if docker run --rm --user "$(id -u):$(id -g)" --entrypoint sh \
    -v "$PWD:/w" -v "$SCRATCH:/tmp/check" -w "/w/$3" \
    -e HOME=/tmp/check/home -e UV_CACHE_DIR=/tmp/check/uv-cache -e UV_PROJECT_ENVIRONMENT=/tmp/check/venv \
    -e npm_config_cache=/tmp/check/npm-cache \
    "$2" -c "$4"; then
    echo "PASS  $1" >> "$SUMMARY"
  else
    echo "FAIL  $1" >> "$SUMMARY"
    FAILED=1
  fi
}

RUFF=/tmp/check/venv/bin/ruff
step "uv sync" "$PY_IMAGE" . "uv sync --frozen"
step "ruff format" "$PY_IMAGE" . "$RUFF format --check vtt_server tests scripts hatch_build.py"
step "ruff check" "$PY_IMAGE" . "$RUFF check ."
step "pytest" "$PY_IMAGE" . "/tmp/check/venv/bin/pytest -q -p no:cacheprovider -W error"
step "npm ci" "$NODE_IMAGE" frontend "npm ci"
step "svelte-check" "$NODE_IMAGE" frontend "npm run check"
step "eslint" "$NODE_IMAGE" frontend "npm run lint"
step "prettier" "$NODE_IMAGE" frontend "npm run format:check"
step "vitest" "$NODE_IMAGE" frontend "npm test"

echo
echo "Summary"
cat "$SUMMARY"
if [ "$FAILED" -ne 0 ]; then
  echo "check failed: $(sed -n 's/^FAIL  //p' "$SUMMARY" | paste -sd, - | sed 's/,/, /g')"
  exit 1
fi
echo "check passed"
