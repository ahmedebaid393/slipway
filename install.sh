#!/usr/bin/env bash
# install.sh: macOS bootstrapper for Slipway.
# Ensures `uv` and the Slipway Python environment are ready, then delegates to `slipway install "$@"`.
#   ./install.sh                     install or update
#   ./install.sh --chats             ask again which agents the Chats tab lists
#   ./install.sh --uninstall         remove what the installer added; keeps ~/.slipway
#   ./install.sh --uninstall --purge also remove ~/.slipway, ~/.claude/slipway.json and backups
set -euo pipefail

if [ "$(uname)" != Darwin ]; then
  echo "install: Slipway requires macOS (launchd, Keychain, Slipway.app)" >&2
  exit 1
fi

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_BIN="$REPO/.venv/bin/slipway"

if [ -n "${SLIPWAY_INSTALL_LIGHT:-}" ] && [ -x "$VENV_BIN" ]; then
  exec "$VENV_BIN" install "$@"
fi

if ! command -v uv >/dev/null 2>&1; then
  echo "install: missing uv (https://docs.astral.sh/uv/). Install it first:" >&2
  echo "  brew install uv   # or: curl -LsSf https://astral.sh/uv/install.sh | sh" >&2
  exit 1
fi

if [ -z "${SLIPWAY_INSTALL_LIGHT:-}" ]; then
  uv sync --project "$REPO" --python 3.12 >/dev/null
fi

if [ -x "$VENV_BIN" ]; then
  exec "$VENV_BIN" install "$@"
fi

exec uv run --project "$REPO" slipway install "$@"
