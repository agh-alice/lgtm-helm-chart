#!/usr/bin/env bash
# Merge the original project into the current branch of this fork, in two commits:
# the merge, and this fork's version number. Prints the version. See FORK.md.
#
# Two files conflict on almost every merge and are settled here: Chart.yaml, where
# the fork differs only in its version, and values.yaml, which is generated. Any
# other conflict needs a person, and stops the script.
set -euo pipefail

upstream=${1:-upstream/main}
chart=charts/lgtm/Chart.yaml

if git merge-base --is-ancestor "$upstream" HEAD; then
  echo "already up to date with $upstream" >&2
  exit 0
fi

if ! git merge --no-commit --no-ff "$upstream" >&2; then
  for f in "$chart" charts/lgtm/values.yaml; do
    if git diff --name-only --diff-filter=U | grep -qx "$f"; then
      git checkout --theirs -- "$f"
      git add "$f"
    fi
  done
  left=$(git diff --name-only --diff-filter=U)
  if [ -n "$left" ]; then
    printf 'these files need a person to merge them:\n%s\n' "$left" >&2
    git merge --abort
    exit 1
  fi
fi
python3 scripts/assemble_values.py >&2
git add charts/lgtm/values.yaml
base=$(git show "$upstream:$chart" | sed -n 's/^version: *//p')
git commit -q -m "chore: merge the original project at $base"

# The next patch version of the original, marked as this fork's.
IFS=. read -r major minor patch <<<"$base"
version="$major.$minor.$((patch + 1))-fork.1"
sed -i "s/^version: .*/version: $version/" "$chart"
git add "$chart"
git commit -q -m "chore: set the fork's version to $version"
echo "$version"
