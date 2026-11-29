#!/usr/bin/env bash
# Installs mailindex on macOS from this checkout. Safe to re-run (also upgrades).
#
# Usage: scripts/install-macos.sh [path/to/your-config.toml]
#
# - Installs into a private virtual environment from hash-pinned dependencies.
# - Links the 'mailindex' command into ~/bin.
# - Creates the data folder (owner-only) and puts your config in place.
# - Stores the Anthropic API key in the macOS Keychain (typed, never echoed).
# - Runs an offline health check at the end.
set -euo pipefail

HERE="$(cd "$(dirname "$0")/.." && pwd)"
VENV="${MAILINDEX_VENV:-$HOME/.mailindex-venv}"
DATA="${MAILINDEX_HOME:-$HOME/Library/Application Support/StarkhornMailIndex}"
CONFIG_SRC="${1:-}"

[[ "$(uname)" == "Darwin" ]] || { echo "This installer is for macOS." >&2; exit 1; }
PY="$(command -v python3.13 || command -v python3.12 || command -v python3.11 || command -v python3 || true)"
[[ -n "$PY" ]] || { echo "Install Python 3.11 or later: brew install python@3.12" >&2; exit 1; }
"$PY" -c 'import sys; sys.exit(sys.version_info < (3, 11))' \
  || { echo "Python 3.11 or later is needed (found $("$PY" --version))." >&2; exit 1; }
"$PY" -c 'import sqlite3; sqlite3.connect(":memory:").execute("create virtual table t using fts5(a)")' \
  || { echo "This Python's SQLite has no FTS5. Use Homebrew or python.org Python." >&2; exit 1; }
if [[ -n "$CONFIG_SRC" && ! -f "$CONFIG_SRC" ]]; then
  echo "Config file not found: $CONFIG_SRC" >&2; exit 1
fi

echo "Installing into $VENV"
[[ -d "$VENV" ]] || "$PY" -m venv "$VENV"
"$VENV/bin/python" -m pip install --quiet --require-hashes -r "$HERE/requirements.lock"
"$VENV/bin/python" -m pip install --quiet --no-deps --force-reinstall "$HERE"
mkdir -p "$HOME/bin"
ln -sf "$VENV/bin/mailindex" "$HOME/bin/mailindex"
case ":$PATH:" in
  *":$HOME/bin:"*) ;;
  *) echo "Add ~/bin to your PATH:  echo 'export PATH=\"\$HOME/bin:\$PATH\"' >> ~/.zprofile" ;;
esac

"$VENV/bin/mailindex" init >/dev/null
if [[ -n "$CONFIG_SRC" ]]; then
  if [[ -f "$DATA/config.toml" ]] && ! cmp -s "$CONFIG_SRC" "$DATA/config.toml"; then
    cp "$DATA/config.toml" "$DATA/config.toml.bak.$(date +%Y%m%d%H%M%S)"
  fi
  install -m 600 "$CONFIG_SRC" "$DATA/config.toml"
  echo "Config installed at $DATA/config.toml"
fi

if security find-generic-password -s mailindex-anthropic >/dev/null 2>&1; then
  echo "Anthropic API key already in the Keychain"
else
  echo "Enter your Anthropic API key (typing is hidden):"
  security add-generic-password -s mailindex-anthropic -a api -w
fi

echo
"$VENV/bin/mailindex" doctor --offline || true
echo
echo "Next: scripts/register-entra-app.sh (if not done), then: mailindex login && mailindex doctor"
