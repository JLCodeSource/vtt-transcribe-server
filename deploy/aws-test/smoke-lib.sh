#!/bin/sh
# Parsing logic for the edge smoke test (smoke.sh). Each check reads a probe's body on stdin, takes the HTTP status as $1
# and prints one "PASS|FAIL <id> <detail>" line; the exit status is 0 for a pass, 1 for a fail. Uses verdict() from
# audit-lib.sh, which the runner sources first.

# check_health <status>: stdin is the body of GET /health.
check_health() { :; }
