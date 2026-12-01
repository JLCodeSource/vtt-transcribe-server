#!/bin/sh
# Run OpenTofu in a container, using your AWS credentials from ~/.aws (read-only mount) and your ssh key.
# State lives in the S3 backend (backend.tf, docs/AWS_EDGE.md "OpenTofu state"); terraform.tfvars and backend.hcl stay in
# this folder, untracked (see .gitignore): never commit them.
#
# GUARD: the live state is not in git. Without state, plan/apply/destroy would try to create a SECOND box, so they are
# refused. State is either a local terraform.tfstate here, or a remote S3 backend (backend.tf) that `tofu init` has
# configured (recorded in .terraform/terraform.tfstate). Set NEW_BOX=1 only when you really mean to build a new box.
cd "$(dirname "$0")" || exit 1
case "${1:-}" in
  plan | apply | destroy)
    if [ ! -f terraform.tfstate ] && ! grep -q '"type": *"s3"' .terraform/terraform.tfstate 2>/dev/null &&
      [ "${NEW_BOX:-}" != "1" ]; then
      echo "tofu.sh: no terraform.tfstate and no S3 backend configured in $PWD, so this would create a second box. Run 'tofu.sh init -backend-config=backend.hcl' to attach the remote state (see vtt-prod-tofu-state and docs/AWS_EDGE.md), or set NEW_BOX=1 to build a new one on purpose." >&2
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
# Mount the whole deploy folder, not just tofu/: main.tf embeds ../harden-host.sh and its config files in user_data.
DEPLOY_DIR="$(cd .. && pwd)"
exec docker run --rm -t $ENV_FILE_ARGS -v "$DEPLOY_DIR":/w -w /w/tofu -v "$HOME/.aws":/root/.aws:ro -v "$HOME/.ssh":/root/.ssh:ro \
  -e AWS_PROFILE -e AWS_REGION ghcr.io/opentofu/opentofu:1.13.9 "$@"
