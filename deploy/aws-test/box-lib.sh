# Sourced (never run) by the host scripts: reading .env (env_value, on_standby), signing in to AWS (aws_auth) and running its CLI
# (aws_cli). One copy each, so the scripts cannot disagree about them.
#
# VTT_AWS_AUTH in .env says how this box signs in to AWS:
#   role (or nothing)  the EC2 instance role: the CLI finds it by itself, nothing is set here;
#   keys               a server with no instance role (Lightsail): the ops user's access key, OPS_AWS_ACCESS_KEY_ID and
#                      OPS_AWS_SECRET_ACCESS_KEY in .env (tofu/lightsail.tf, docs/AWS_EDGE.md "Moving to Lightsail").
# Keys mode without its keys is an error, never a fall back to the metadata service: on Lightsail that answers with a role
# in an account of AWS's own.

AWSCLI_IMAGE=amazon/aws-cli:2.22.35 # prune-images.sh reads the pin from this line

env_value() { # $1: env file, $2: key. The value docker compose would use: the last one
  if [ -f "$1" ]; then sed -n "s/^$2=//p" "$1" | tail -n 1; fi
}

# VTT_STANDBY=on: another box is the live one (this one is not live yet, or no longer). Production must not run here: its
# database is empty or stale, and the server's orphan sweep deletes from the shared media bucket every job it does not know.
on_standby() { # $1: env file
  [ "$(env_value "$1" VTT_STANDBY)" = on ]
}

aws_auth() { # $1: env file. Exports the keys in keys mode; returns 1, saying why, when they are not usable
  mode=$(env_value "$1" VTT_AWS_AUTH)
  case "$mode" in
    "" | role) return 0 ;;
    keys) ;;
    *)
      echo "ERROR: VTT_AWS_AUTH in .env must be role or keys, not '$mode'" >&2
      return 1
      ;;
  esac
  AWS_ACCESS_KEY_ID=$(env_value "$1" OPS_AWS_ACCESS_KEY_ID)
  AWS_SECRET_ACCESS_KEY=$(env_value "$1" OPS_AWS_SECRET_ACCESS_KEY)
  if [ -z "$AWS_ACCESS_KEY_ID" ] || [ -z "$AWS_SECRET_ACCESS_KEY" ]; then
    echo "ERROR: VTT_AWS_AUTH=keys needs OPS_AWS_ACCESS_KEY_ID and OPS_AWS_SECRET_ACCESS_KEY in .env" >&2
    return 1
  fi
  export AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY
}

# The pinned CLI image as the calling user. On the host network, so it reaches the metadata service as the host does
# (imds-guard.sh filters only containers on Docker's bridges); in keys mode the keys are passed on by name, never on the
# command line, and docker leaves them out when they are unset.
aws_cli() { # $1: a docker -v mount, or "" for none; the rest are the CLI's arguments
  mount=$1
  shift
  docker run --rm --user "$(id -u):$(id -g)" --network host -e HOME=/tmp \
    -e AWS_DEFAULT_REGION="${AWS_DEFAULT_REGION:-eu-west-2}" -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY \
    ${mount:+-v "$mount"} "$AWSCLI_IMAGE" "$@"
}
