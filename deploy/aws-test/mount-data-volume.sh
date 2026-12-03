#!/bin/sh
# Mount PostgreSQL's data volume (tofu/media.tf: aws_ebs_volume.pgdata) at /srv/vtt-pgdata, so the database is not on the
# root disk. Run as root by OpenTofu's user_data (first boot; the volume is usually attached a moment later, so this
# then skips) and by deploy.sh (existing box), never by hand:
#   sudo ./mount-data-volume.sh
# Idempotent. The volume is found by its filesystem label (vtt-pgdata), never by a device name. It is formatted only when
# no volume carries the label yet AND exactly one disk is blank: no partitions, no filesystem, no signature. Anything
# else is refused, so a disk holding data is never formatted. compose.prod.yml binds /srv/vtt-pgdata/pgdata with
# create_host_path off, and that folder is made only on the mounted volume: PostgreSQL cannot start on the root disk.
# DATA_MOUNT and HARDEN_ETC exist so the tests can run this against a temp dir.
set -eu
LABEL=vtt-pgdata
MOUNT="${DATA_MOUNT:-/srv/vtt-pgdata}"
ETC="${HARDEN_ETC:-/etc}"

# blank_disks: whole disks with no filesystem and no partitions (no other device names them as parent).
blank_disks() {
  devices=$(lsblk -P -n -o NAME,TYPE,FSTYPE,PKNAME)
  parents=$(printf '%s\n' "$devices" | sed -n 's/.*PKNAME="\([^"]\{1,\}\)".*/\1/p')
  printf '%s\n' "$devices" | sed -n 's/^NAME="\([^"]*\)" TYPE="disk" FSTYPE="" .*/\1/p' | while read -r disk; do
    printf '%s\n' "$parents" | grep -qx "$disk" && continue
    blkid -p "/dev/$disk" >/dev/null 2>&1 && continue # any signature at all: not blank
    echo "$disk"
  done
}

if ! blkid -L "$LABEL" >/dev/null 2>&1; then
  disks=$(blank_disks)
  case $(printf '%s' "$disks" | grep -c .) in
    0)
      echo "mount-data-volume.sh: data volume not attached yet (no disk labelled $LABEL, no blank disk): skipped"
      exit 0
      ;;
    1) mkfs.ext4 -q -L "$LABEL" "/dev/$disks" ;;
    *)
      echo "mount-data-volume.sh: more than one blank disk ($(printf '%s' "$disks" | tr '\n' ' ')); refusing to guess which to format" >&2
      exit 1
      ;;
  esac
fi

mkdir -p "$MOUNT"
line="LABEL=$LABEL $MOUNT ext4 defaults,nofail,noatime 0 2"
grep -qxF "$line" "$ETC/fstab" 2>/dev/null || echo "$line" >>"$ETC/fstab"
mountpoint -q "$MOUNT" || mount "$MOUNT" || true # a failed mount is reported just below
if ! mountpoint -q "$MOUNT"; then
  echo "mount-data-volume.sh: $MOUNT is not mounted; not creating PostgreSQL's folder on the root disk" >&2
  exit 1
fi
install -d -m 700 "$MOUNT/pgdata"
echo "mount-data-volume.sh: $LABEL mounted at $MOUNT"
