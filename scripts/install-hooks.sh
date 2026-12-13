#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p .git/hooks
for hook in pre-commit pre-push; do
  cp "scripts/hooks/${hook}" ".git/hooks/${hook}"
  chmod +x ".git/hooks/${hook}"
done
echo "Git hooks installed."
