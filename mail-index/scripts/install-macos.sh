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
# Everything, including the build backend, comes from the hash-locked file;
# --no-build-isolation stops pip fetching an unverified setuptools.
"$VENV/bin/python" -m pip install --quiet --require-hashes -r "$HERE/requirements.lock"
rm -rf "$HERE/build" "$HERE"/src/*.egg-info
"$VENV/bin/python" -m pip install --quiet --no-deps --no-build-isolation --force-reinstall "$HERE"
mkdir -p "$HOME/bin"
ln -sf "$VENV/bin/mailindex" "$HOME/bin/mailindex"
case ":$PATH:" in
  *":$HOME/bin:"*) ;;
  *)
    # shellcheck disable=SC2016  # written literally to the profile, expanded at login
    LINE='export PATH="$HOME/bin:$PATH"'
    if ! grep -qsF "$LINE" "$HOME/.zprofile"; then
      read -r -p "Add ~/bin to your PATH in ~/.zprofile? [Y/n] " answer
      if [[ ! "$answer" =~ ^[Nn] ]]; then
        printf '\n%s\n' "$LINE" >> "$HOME/.zprofile"
        echo "Added. Open a new terminal window for it to take effect."
      fi
    fi
    export PATH="$HOME/bin:$PATH"
    ;;
esac

"$VENV/bin/mailindex" init >/dev/null
if [[ -n "$CONFIG_SRC" ]]; then
  EXAMPLE="$HERE/src/mailindex/config.example.toml"
  if [[ -f "$DATA/config.toml" ]] && ! cmp -s "$CONFIG_SRC" "$DATA/config.toml" \
     && ! cmp -s "$EXAMPLE" "$DATA/config.toml"; then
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

# On an upgrade, restart the always-on dashboard so it runs the new code.
if launchctl print "gui/$(id -u)/uk.co.starkhorn.mailindex.web" >/dev/null 2>&1; then
  launchctl kickstart -k "gui/$(id -u)/uk.co.starkhorn.mailindex.web"
  echo "Dashboard restarted on the new version"
fi

echo
"$VENV/bin/mailindex" doctor --offline || true
echo
echo "Next: scripts/register-entra-app.sh (if not done), then: mailindex login && mailindex doctor"
