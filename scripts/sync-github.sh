#!/usr/bin/env bash
# Publish GitLab main to the public GitHub mirror as one squashed commit.
#
# The mirror has its own root, so GitLab history (which once carried private
# trading data) never reaches GitHub. Each sync is a single commit whose tree
# is exactly origin/main's tree and whose parent is github/main, so the push is
# always a fast-forward. Never push main itself to the github remote.
#
# Usage: scripts/sync-github.sh [--push] [-m "message"]
#   Default is a dry run: build the commit, run every check, show the delta.
#   --push publishes it. -m overrides the generated "Sync with main: ..." message.
set -euo pipefail

SRC_REMOTE=origin
DST_REMOTE=github
BRANCH=main
PUSH=0
MESSAGE=""

# Paths that hold per-deployment or account data. They are gitignored; this
# refuses the sync if any of them ever end up tracked. *.example templates pass.
FORBIDDEN_RE='(^|/)\.env($|\.)|\.db(-shm|-wal)?$|\.db\.unrecorded\.jsonl$|^config/reconciliation-(baseline|attribution)\.json$|^deploy/inventory\.ini$|^docs/strategy-analysis|\.(pem|key|p8|p12)$'

while [ $# -gt 0 ]; do
  case "$1" in
    --push) PUSH=1 ;;
    -m) MESSAGE="${2:?-m needs a message}"; shift ;;
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
  shift
done

cd "$(git rev-parse --show-toplevel)"
fail() { echo "✗ $*" >&2; exit 1; }

git fetch -q "$SRC_REMOTE" "$BRANCH"
git fetch -q "$DST_REMOTE" "$BRANCH"
SRC="$SRC_REMOTE/$BRANCH"
DST="$DST_REMOTE/$BRANCH"
SRC_TREE=$(git rev-parse "$SRC^{tree}")
DST_TREE=$(git rev-parse "$DST^{tree}")

if [ "$SRC_TREE" = "$DST_TREE" ]; then
  echo "✓ already in sync: $SRC and $DST have the same tree ($(git rev-parse --short "$DST"))"
  exit 0
fi

# GitHub must hold a tree that once existed on GitLab main. If not, someone
# changed GitHub directly and this sync would silently erase that change.
LAST_SYNCED=$(git log --first-parent --format='%H %T' "$SRC" | awk -v t="$DST_TREE" '!found && $2 == t { print $1; found = 1 }')
[ -n "$LAST_SYNCED" ] || fail "$DST's tree is not in $SRC's history: GitHub has changes GitLab lacks. Bring them into GitLab first."

FORBIDDEN=$(git ls-tree -r --name-only "$SRC" | grep -E "$FORBIDDEN_RE" | grep -vE '\.example$' || true)
[ -z "$FORBIDDEN" ] || fail "private paths are tracked on $SRC and would be published:
$FORBIDDEN"

if [ -z "$MESSAGE" ]; then
  SUBJECTS=$(git log --reverse --first-parent --format=%s "$LAST_SYNCED..$SRC" \
    | sed -E "s/^Merge branch '([^']*)' into '$BRANCH'$/\1/" | paste -sd ';' | sed 's/;/; /g')
  MESSAGE="Sync with main: $SUBJECTS"
fi

NEW=$(git commit-tree "$SRC_TREE" -p "$DST" -m "$MESSAGE")

echo "Delta $DST..sync (GitLab $(git rev-parse --short "$LAST_SYNCED") -> $(git rev-parse --short "$SRC")):"
git diff --stat "$DST" "$NEW" | tail -20

CHANGED=$(git diff --name-only --diff-filter=d "$DST" "$NEW")
if [ -n "$CHANGED" ]; then
  command -v trivy >/dev/null || fail "trivy is not installed; it runs the secret scan"
  SCAN_DIR=$(mktemp -d)
  trap 'rm -rf "$SCAN_DIR"' EXIT
  mapfile -t CHANGED_FILES <<< "$CHANGED"
  git archive --format=tar "$NEW" -- "${CHANGED_FILES[@]}" | tar -x -C "$SCAN_DIR"
  # Scan from inside the dir: a containerised trivy wrapper may mount only $PWD.
  (cd "$SCAN_DIR" && trivy fs --quiet --scanners secret --exit-code 1 .) || fail "secret scan failed or found a secret in the delta"
  echo "✓ secret scan clean ($(printf '%s\n' "$CHANGED" | wc -l) changed files)"
fi

echo "Commit: $(git rev-parse --short "$NEW")  $MESSAGE"

if [ "$PUSH" = 0 ]; then
  echo "Dry run. Re-run with --push to publish."
  exit 0
fi

git push "$DST_REMOTE" "$NEW:refs/heads/$BRANCH"

REMOTE_HEAD=$(git ls-remote "$DST_REMOTE" "refs/heads/$BRANCH" | cut -f1)
[ "$REMOTE_HEAD" = "$NEW" ] || fail "GitHub $BRANCH is $REMOTE_HEAD, expected $NEW"
git fetch -q "$DST_REMOTE" "$BRANCH"
[ "$(git rev-parse "$DST^{tree}")" = "$SRC_TREE" ] || fail "GitHub tree does not match $SRC after push"
echo "✓ GitHub $BRANCH is $(git rev-parse --short "$NEW"), same tree as $SRC"
