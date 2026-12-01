#!/bin/sh
# Run OpenTofu in a container, using your AWS credentials from ~/.aws (read-only mount) and your ssh key.
# State (terraform.tfstate) and terraform.tfvars stay in this folder, untracked (see .gitignore): never commit them.
#
# GUARD: the live state is not in git. Without terraform.tfstate here, plan/apply/destroy would try to create a SECOND box,
# so they are refused. Set NEW_BOX=1 only when you really mean to build a new one.
cd "$(dirname "$0")" || exit 1
case "${1:-}" in
  plan | apply | destroy)
    if [ ! -f terraform.tfstate ] && [ "${NEW_BOX:-}" != "1" ]; then
      echo "tofu.sh: no terraform.tfstate in $PWD, so this would create a second box. Run from the folder that holds the state (see vtt-prod-tofu-state), or set NEW_BOX=1 to build a new one on purpose." >&2
      exit 1
    fi
    ;;
esac
mkdir -p "$HOME/.aws"
# The Cloudflare API token (CLOUDFLARE_API_TOKEN) lives in ~/.config/vtt/.env, outside the repo; it reaches tofu as
# container environment only, never as a file in this folder.
TOKEN_FILE="$HOME/.config/vtt/.env"
ENV_FILE_ARGS=""
if [ -f "$TOKEN_FILE" ]; then ENV_FILE_ARGS="--env-file $TOKEN_FILE"; fi
# shellcheck disable=SC2086
exec docker run --rm -t $ENV_FILE_ARGS -v "$PWD":/w -w /w -v "$HOME/.aws":/root/.aws:ro -v "$HOME/.ssh":/root/.ssh:ro \
  -e AWS_PROFILE -e AWS_REGION ghcr.io/opentofu/opentofu:1.13.9 "$@"
