#!/bin/sh
# Remove the Docker images nothing on the box uses. Run by update.sh after edge and production are updated, inside its
# lock, so no update is half-way through a pull. Keeps:
#   - every image a container uses, running or stopped (edge's server, a SERVER_IMAGE digest pin, production's db and
#     server, Mailpit, Caddy);
#   - the pinned images the compose files and scripts name (`image:` lines, `*IMAGE=` assignments): the backup and
#     monitor timers' AWS CLI and alpine, Mailpit, Caddy, postgres. They are read from those files, never listed twice;
#   - production's applied release (.release.env) and the two newest <version>-local tags of our server image, so the
#     release before the current one is still on the box for a rollback.
# Everything else goes, dangling images included. Removal is never forced: Docker refuses an image a container started
# using in the meantime, and that refusal is only a warning.
set -eu
cd "$(dirname "$0")"
RELEASE_REPO=ghcr.io/jlcodesource/vtt-transcribe-server
KEEP_RELEASES=2

pinned() { # fixed image references only: a value with a variable in it is not a pin
  sed -n 's/^[[:space:]]*image:[[:space:]]*\([^$[:space:]]*\)[[:space:]]*$/\1/p' compose*.yml
  sed -n 's/^[A-Z_]*IMAGE="\{0,1\}\([^"$[:space:]]*\)"\{0,1\}\([[:space:]].*\)\{0,1\}$/\1/p' ./*.sh
}

releases() { # the newest release tags on the box, and the one production has applied (newest or not, after a rollback)
  printf '%s\n' "$LISTING" | awk '{ print $2 }' |
    sed -n "s|^$RELEASE_REPO:\([0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*-local\)$|\1|p" |
    sort -t. -k1,1n -k2,2n -k3,3n | tail -n "$KEEP_RELEASES" | sed "s|^|$RELEASE_REPO:|"
  if [ -f .release.env ]; then sed -n "s|^VTT_SERVER_TAG=|$RELEASE_REPO:|p" .release.env; fi
}

LISTING=$(docker image ls --no-trunc --format '{{.ID}} {{.Repository}}:{{.Tag}}')
KEEP=$({ pinned; releases; } | sort -u)
USED=""
containers=$(docker ps -aq)
# shellcheck disable=SC2086 # one container id per word
[ -z "$containers" ] || USED=$(docker inspect --format '{{.Image}}' $containers)
export KEEP USED

# An image is kept if a container uses it or any of its tags is kept; the rest are removed by tag, or by id if untagged.
unused=$(printf '%s\n' "$LISTING" | awk '
  BEGIN {
    n = split(ENVIRON["KEEP"], a, "\n"); for (i = 1; i <= n; i++) keep[a[i]] = 1
    n = split(ENVIRON["USED"], a, "\n"); for (i = 1; i <= n; i++) used[a[i]] = 1
  }
  NF == 2 { id[NR] = $1; ref[NR] = $2; if ($2 in keep) used[$1] = 1 }
  END { for (i = 1; i <= NR; i++) if ((i in id) && !(id[i] in used)) print (ref[i] ~ /:<none>$/ ? id[i] : ref[i]) }
')

removed=0
for image in $unused; do
  if docker image rm "$image" >/dev/null; then
    removed=$((removed + 1))
  else
    echo "WARN: could not remove image $image" >&2
  fi
done
echo "pruned images: $removed removed"
