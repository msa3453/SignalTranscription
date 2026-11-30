#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
HOOK_SRC="${REPO_ROOT}/scripts/pre-commit"
HOOK_DST="${REPO_ROOT}/.git/hooks/pre-commit"

if [ ! -d "${REPO_ROOT}/.git" ]; then
  echo "Not a git repository yet. Run 'git init' first." >&2
  exit 1
fi

cp "$HOOK_SRC" "$HOOK_DST"
chmod +x "$HOOK_DST"
echo "Installed secret-leak pre-commit hook to ${HOOK_DST}."
