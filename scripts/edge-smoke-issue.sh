#!/bin/sh
# Report a failed edge smoke test in ONE GitHub issue: comment on the open issue labelled edge-smoke, or open it.
#   scripts/edge-smoke-issue.sh <smoke log file> <run url> <commit>
# Needs gh with GH_TOKEN (the workflow's own, issues: write) and GH_REPO. The log holds only public output.
set -eu
if [ "$#" -ne 3 ]; then
  echo "usage: $0 <smoke log file> <run url> <commit>" >&2
  exit 2
fi
LOGFILE=$1
RUN_URL=$2
COMMIT=$3
LABEL=edge-smoke
TITLE="Edge smoke test failing"

body="The edge smoke test failed for commit $COMMIT: $RUN_URL

\`\`\`
$(tail -n 40 "$LOGFILE")
\`\`\`"

number=$(gh issue list --state open --label "$LABEL" --json number --jq '.[0].number // empty')
if [ -n "$number" ]; then
  gh issue comment "$number" --body "$body"
else
  gh label create "$LABEL" --description "The post-publish edge smoke test failed" --color D93F0B --force
  gh issue create --title "$TITLE" --label "$LABEL" --body "$body"
fi
