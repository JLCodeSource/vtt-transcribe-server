#!/bin/sh
# On-box monitor: publish CloudWatch custom metrics (namespace VTT/Box) every 5 minutes (vtt-monitor.timer).
# The alarms on them live in tofu/monitoring.tf and email the SNS topic there.
#   DiskUsedPercent  root filesystem use, in percent
#   DataVolumeUsedPercent  PostgreSQL's data volume (DATA_MOUNT), in percent; NOT published while nothing is mounted there
#   BackupAgeHours   hours since backup-state/last-success was written; 9999 if it is missing or backup-state/last-failure exists
#   UpdateFailed     1 while vtt-edge-update.service is in the failed state, else 0
#   Heartbeat        always 1: if it stops arriving, the box or this timer is dead
# `monitor.sh --fire disk|data|backup|update` publishes one breaching value so the alarm can be seen to fire (the next
# regular run puts the real value back and the alarm clears). See "Monitoring and alerts" in docs/AWS_EDGE.md.
# The AWS CLI runs from a pinned image on the host network, so it reads the instance role as the host, or gets the ops keys (aws-auth.sh; imds-guard.sh
# blocks bridged containers other than production's server). The only permission it needs is cloudwatch:PutMetricData (tofu/monitoring.tf).
# VTT_AWS, VTT_DF, VTT_MOUNTPOINT and VTT_SYSTEMCTL replace the real commands in the tests.
set -eu

REGION="eu-west-2"
NAMESPACE="VTT/Box"
AWS_CLI_IMAGE="amazon/aws-cli:2.22.35"
DATA_MOUNT="/srv/vtt-pgdata" # mount-data-volume.sh mounts PostgreSQL's volume here
UPDATE_UNIT="vtt-edge-update.service"
HERE="$(cd "$(dirname "$0")" && pwd)"
BACKUP_STATE="$HERE/backup-state" # written by backup-prod.sh: last-success, and last-failure after a failed run
NO_GOOD_BACKUP_HOURS=9999
. "$HERE/aws-auth.sh"
aws_auth "$HERE/.env"
FIRE_PERCENT=100 # what --fire publishes for a disk alarm: a full filesystem

aws_cli() {
  if [ -n "${VTT_AWS:-}" ]; then
    "$VTT_AWS" "$@"
  else
    docker run --rm --network host --user "$(id -u):$(id -g)" -e HOME=/tmp \
      -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY "$AWS_CLI_IMAGE" "$@"
  fi
}

publish() { # publish <metric=value>...
  data=""
  for kv in "$@"; do data="$data MetricName=${kv%%=*},Value=${kv#*=}"; done
  # shellcheck disable=SC2086 # one shorthand argument per metric, none contains a space
  aws_cli cloudwatch put-metric-data --region "$REGION" --namespace "$NAMESPACE" --metric-data $data
}

used_percent() { # used_percent <path>: the filesystem's use, digits only
  "${VTT_DF:-df}" --output=pcent "$1" | tail -n 1 | tr -dc '0-9'
}

# Prints the data volume's use, or nothing when it is not mounted: a missing metric is honest, a 0 would be a lie and
# alarming on the missing mount would fire for good until the volume exists. The alarm treats missing data as fine.
data_volume_used_percent() {
  if "${VTT_MOUNTPOINT:-mountpoint}" -q "$DATA_MOUNT"; then
    used_percent "$DATA_MOUNT"
  fi
}

backup_age_hours() {
  if [ -e "$BACKUP_STATE/last-failure" ] || [ ! -e "$BACKUP_STATE/last-success" ]; then
    echo "$NO_GOOD_BACKUP_HOURS"
    return
  fi
  awk -v now="$(date +%s)" -v then="$(stat -c %Y "$BACKUP_STATE/last-success")" 'BEGIN { printf "%.2f", (now - then) / 3600 }'
}

update_failed() {
  if [ "$("${VTT_SYSTEMCTL:-systemctl}" is-failed "$UPDATE_UNIT" || true)" = "failed" ]; then echo 1; else echo 0; fi
}

usage() {
  echo "usage: monitor.sh [--fire disk|data|backup|update]" >&2
  exit 2
}

case "${1:-}" in
  "")
    data_pct="$(data_volume_used_percent)"
    publish "DiskUsedPercent=$(used_percent /)" ${data_pct:+"DataVolumeUsedPercent=$data_pct"} \
      "BackupAgeHours=$(backup_age_hours)" "UpdateFailed=$(update_failed)" "Heartbeat=1"
    ;;
  --fire)
    case "${2:-}" in
      disk) publish "DiskUsedPercent=$FIRE_PERCENT" ;;
      data) publish "DataVolumeUsedPercent=$FIRE_PERCENT" ;; # published even before the volume is mounted
      backup) publish "BackupAgeHours=$NO_GOOD_BACKUP_HOURS" ;;
      update) publish "UpdateFailed=1" ;;
      *) usage ;;
    esac
    ;;
  *) usage ;;
esac
