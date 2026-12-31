#!/bin/sh
set -eu

# Installs pre-commit hooks for this repository only.
# Prefers `pre-commit` if installed; otherwise configures repo-local `.githooks`.

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
chmod +x "$ROOT_DIR/.githooks/pre-commit"

if command -v pre-commit >/dev/null 2>&1; then
  echo "Installing hooks via pre-commit..."
  (cd "$ROOT_DIR" && pre-commit install)
else
  echo "pre-commit CLI not found; activating repo-local .githooks/pre-commit..."
  git -C "$ROOT_DIR" config core.hooksPath .githooks
  echo "Done. Install https://pre-commit.com if you want full .pre-commit-config.yaml hooks."
fi
