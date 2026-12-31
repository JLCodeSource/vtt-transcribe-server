# Sourced (never run) by restore-prod-backup.sh and recover-prod.sh: find a backup in the S3 bucket, download it and verify its
# checksums, the same way for the scratch drill and for the live recovery. The caller sets WORK (its work directory, relative
# to the stack directory) before sourcing, runs with `set -eu` from the stack directory, and reads the AWS CLI only through aws()
# below. Nothing here writes to S3 or touches a stack.

AWSCLI_IMAGE=amazon/aws-cli:2.22.35
REGION="${AWS_DEFAULT_REGION:-eu-west-2}"
UID_GID="$(id -u):$(id -g)"
. ./aws-auth.sh
aws_auth .env

aws() { # the AWS CLI, keys passed by name (unset: the instance role); the work directory is /s inside
  docker run --rm --user "$UID_GID" --network host -e HOME=/tmp -e AWS_DEFAULT_REGION="$REGION" \
    -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY -v "$PWD/$WORK":/s "$AWSCLI_IMAGE" "$@"
}

backup_bucket() { # prints the backups bucket's name
  account=$(aws sts get-caller-identity --query Account --output text) || return 1
  echo "vtt-backups-$account"
}

backup_complete_ids() { # $1: bucket. Prints the ids of the complete backups (those holding SHA256SUMS), oldest first
  aws s3 ls "s3://$1/prod/" --recursive | sed -n 's|.* prod/\([0-9T]*Z\)/SHA256SUMS$|\1|p' | sort
}

backup_download() { # $1: bucket, $2: backup id. Fetches SHA256SUMS and every file it lists into $WORK
  aws s3 cp --only-show-errors "s3://$1/prod/$2/SHA256SUMS" /s/SHA256SUMS
  awk '{ print $2 }' "$WORK/SHA256SUMS" | while read -r f; do # a failure here ends the pipeline, and set -e the script
    case "$f" in db.dump | tables.txt | files.tar.gz) ;; *) echo "ERROR: unexpected file in SHA256SUMS: $f" >&2; exit 1 ;; esac
    aws s3 cp --only-show-errors "s3://$1/prod/$2/$f" "/s/$f" </dev/null
  done
  for f in db.dump tables.txt; do
    [ -f "$WORK/$f" ] || { echo "ERROR: the backup has no $f" >&2; exit 1; }
  done
}

backup_verify() { # the downloaded files against SHA256SUMS
  (cd "$WORK" && sha256sum -c SHA256SUMS)
}
