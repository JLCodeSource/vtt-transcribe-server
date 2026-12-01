#!/bin/sh
# Parsing logic for the AWS box exposure audit (audit.sh). Pure functions: each reads a probe's raw output on stdin and
# prints one "PASS|FAIL <id> <detail>" line; the exit status is 0 for a pass, 1 for a fail.

# check_open_ports "<allowed ports, space separated>": stdin is the open ports found by the scan, one per line.
check_open_ports() {
  unexpected=""
  while read -r port; do
    [ -n "$port" ] || continue
    case " $1 " in *" $port "*) ;; *) unexpected="$unexpected $port" ;; esac
  done
  if [ -n "$unexpected" ]; then
    echo "FAIL ports: open but not documented:$unexpected"
    return 1
  fi
  echo "PASS ports: only documented ports are open (allowed: $1)"
}

# check_sshd: stdin is `sshd -T` (effective settings, lower-case "key value" lines).
check_sshd() {
  settings=$(cat)
  bad=""
  for want in "passwordauthentication no" "kbdinteractiveauthentication no" "permitrootlogin no" \
      "pubkeyauthentication yes" "permitemptypasswords no"; do
    printf '%s\n' "$settings" | grep -qx "$want" || bad="$bad ${want% *} (want ${want#* })"
  done
  if [ -n "$bad" ]; then
    echo "FAIL ssh: not key-only / root login possible:$bad"
    return 1
  fi
  echo "PASS ssh: key-only, no password, no root login"
}
