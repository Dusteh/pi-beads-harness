#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_DIR="${PI_CODING_AGENT_DIR:-$HOME/.pi/agent}"
MODE="copy"

if [[ "${1:-}" == "--link" ]]; then
  MODE="link"
elif [[ -n "${1:-}" ]]; then
  echo "Usage: $0 [--link]" >&2
  exit 1
fi

mkdir -p "$TARGET_DIR/agents" "$TARGET_DIR/prompts"

install_file() {
  local src="$1"
  local dst="$2"
  if [[ "$MODE" == "link" ]]; then
    ln -sfn "$src" "$dst"
  else
    cp "$src" "$dst"
  fi
}

install_file "$SCRIPT_DIR/pi-agent/AGENTS.md" "$TARGET_DIR/AGENTS.md"

for f in "$SCRIPT_DIR/pi-agent/agents"/*.md; do
  install_file "$f" "$TARGET_DIR/agents/$(basename "$f")"
done

for f in "$SCRIPT_DIR/pi-agent/prompts"/*.md; do
  install_file "$f" "$TARGET_DIR/prompts/$(basename "$f")"
done

echo "Installed pi-beads-harness ($MODE) into $TARGET_DIR"
echo "Run /reload in Pi (or restart Pi) to pick up changes."
