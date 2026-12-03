#!/bin/sh
# Only production's server container may reach the instance metadata service (and so the box role's credentials).
# The metadata hop limit is 2 (tofu/main.tf) so the bridged production server can use the role for its S3 media. Every
# other container (edge, which runs the latest main for test users; Caddy; Mailpit; the databases) is dropped in Docker's
# DOCKER-USER chain. Processes on the host itself (the backup and monitor run the AWS CLI with --network host) are not
# forwarded traffic and are unaffected.
# Installed by harden-host.sh as /usr/local/sbin/vtt-imds-guard and run at boot by vtt-imds-guard.service, before Docker
# starts any container. Idempotent: the VTT-IMDS chain is rebuilt, the jump into it added once.
# Keep ALLOWED in step with the server's ipv4_address entries in compose.prod.yml (a test checks).
set -eu
ALLOWED="172.31.41.20 172.31.42.20"

iptables -N DOCKER-USER 2>/dev/null || true # Docker creates it too, and leaves rules in it alone
iptables -N VTT-IMDS 2>/dev/null || iptables -F VTT-IMDS
for address in $ALLOWED; do
  iptables -A VTT-IMDS -s "$address/32" -j RETURN
done
iptables -A VTT-IMDS -j DROP
iptables -C DOCKER-USER -d 169.254.169.254/32 -j VTT-IMDS 2>/dev/null ||
  iptables -I DOCKER-USER 1 -d 169.254.169.254/32 -j VTT-IMDS
