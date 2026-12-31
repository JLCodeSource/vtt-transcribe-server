# Sourced (never run) by the host scripts that use the AWS CLI (backup-prod.sh, backup-lib.sh, monitor.sh): how this box signs
# in to AWS. VTT_AWS_AUTH in .env says which:
#   role (or nothing)  the EC2 instance role: the CLI finds it by itself, nothing is set here;
#   keys               a server with no instance role (Lightsail): the ops user's access key, OPS_AWS_ACCESS_KEY_ID and
#                      OPS_AWS_SECRET_ACCESS_KEY in .env (tofu/lightsail.tf, docs/AWS_EDGE.md "Moving to Lightsail").
# Keys mode without its keys is an error, never a fall back to the metadata service: on Lightsail that answers with a role
# in an account of AWS's own.

aws_auth_value() { # $1: env file, $2: key. The value docker compose would use: the last one
  if [ -f "$1" ]; then sed -n "s/^$2=//p" "$1" | tail -n 1; fi
}

aws_auth() { # $1: env file. Exports the keys in keys mode; returns 1, saying why, when they are not usable
  mode=$(aws_auth_value "$1" VTT_AWS_AUTH)
  case "$mode" in
    "" | role) return 0 ;;
    keys) ;;
    *)
      echo "ERROR: VTT_AWS_AUTH in .env must be role or keys, not '$mode'" >&2
      return 1
      ;;
  esac
  AWS_ACCESS_KEY_ID=$(aws_auth_value "$1" OPS_AWS_ACCESS_KEY_ID)
  AWS_SECRET_ACCESS_KEY=$(aws_auth_value "$1" OPS_AWS_SECRET_ACCESS_KEY)
  if [ -z "$AWS_ACCESS_KEY_ID" ] || [ -z "$AWS_SECRET_ACCESS_KEY" ]; then
    echo "ERROR: VTT_AWS_AUTH=keys needs OPS_AWS_ACCESS_KEY_ID and OPS_AWS_SECRET_ACCESS_KEY in .env" >&2
    return 1
  fi
  export AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY
}
