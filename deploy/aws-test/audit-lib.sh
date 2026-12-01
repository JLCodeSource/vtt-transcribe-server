#!/bin/sh
# Parsing logic for the AWS box exposure audit (audit.sh). Pure functions: each reads a probe's raw output on stdin and
# prints one "PASS|FAIL <id> <detail>" line; the exit status is 0 for a pass, 1 for a fail.

check_open_ports() { :; }
