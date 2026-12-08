#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

read_dotenv_var() {
  local key="$1"
  local env_file="$SCRIPT_DIR/.env"
  [[ -f "$env_file" ]] || return 0
  grep -E "^[[:space:]]*${key}=" "$env_file" | tail -n 1 | cut -d= -f2- | tr -d '[:space:]"'\''' || true
}

BEADS_DB_ARG="${BEADS_DB:-}"
BEADS_PREFIX_ARG="${BEADS_PREFIX:-}"
if [[ -z "$BEADS_DB_ARG" ]]; then
  BEADS_DB_ARG="$(read_dotenv_var BEADS_DB)"
fi
if [[ -z "$BEADS_PREFIX_ARG" ]]; then
  BEADS_PREFIX_ARG="$(read_dotenv_var BEADS_PREFIX)"
fi
BEAD_ID_ARG=""
REPO_ARG=""
EXTRA_CMD=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --db)
      BEADS_DB_ARG="$2"
      shift 2
      ;;
    --prefix)
      BEADS_PREFIX_ARG="$2"
      shift 2
      ;;
    --bead)
      BEAD_ID_ARG="$2"
      shift 2
      ;;
    --repo)
      REPO_ARG="$2"
      shift 2
      ;;
    -h|--help)
      echo "Usage: $0 [--db <beads-db>] [--prefix <issue-prefix>] [--bead <bead-id>] [--repo <owner/repo>] [-- <pi args...>]"
      echo "BEADS_DB and BEADS_PREFIX default from .env or the environment (--db / --prefix take precedence)."
      exit 0
      ;;
    --)
      shift
      EXTRA_CMD=("$@")
      break
      ;;
    *)
      EXTRA_CMD+=("$1")
      shift
      ;;
  esac
done

missing_vars=()
[[ -z "$BEADS_DB_ARG" ]] && missing_vars+=("BEADS_DB (--db)")
[[ -z "$BEADS_PREFIX_ARG" ]] && missing_vars+=("BEADS_PREFIX (--prefix)")
if [[ ${#missing_vars[@]} -gt 0 ]]; then
  echo "Error: missing required configuration: ${missing_vars[*]}. Set BEADS_DB and BEADS_PREFIX in $SCRIPT_DIR/.env (or environment), or pass --db and --prefix." >&2
  exit 1
fi

cd "$SCRIPT_DIR"
mkdir -p "$SCRIPT_DIR/logs/sessions"
chmod 775 "$SCRIPT_DIR/logs/sessions" 2>/dev/null || true
run_args=()
[[ -n "$BEADS_DB_ARG" ]] && run_args+=(-e "BEADS_DB=${BEADS_DB_ARG}")
[[ -n "$BEADS_PREFIX_ARG" ]] && run_args+=(-e "BEADS_PREFIX=${BEADS_PREFIX_ARG}")
[[ -n "$BEAD_ID_ARG" ]] && run_args+=(-e "BEAD_ID=${BEAD_ID_ARG}")
[[ -n "$REPO_ARG" ]] && run_args+=(-e "REPO=${REPO_ARG}")

# Forward terminal capabilities for bracketed paste & OSC 52 clipboard support
term_val="${TERM:-xterm-256color}"
[[ "$term_val" == "dumb" ]] && term_val="xterm-256color"
run_args+=(-e "TERM=${term_val}" -e "COLORTERM=${COLORTERM:-truecolor}")

# Mount host Wayland/X11 clipboard socket for interactive sessions only
runtime_dir="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
if [[ -n "${WAYLAND_DISPLAY:-}" && -S "${runtime_dir}/${WAYLAND_DISPLAY}" ]]; then
  run_args+=(
    -e "XDG_RUNTIME_DIR=/tmp/wayland"
    -e "WAYLAND_DISPLAY=${WAYLAND_DISPLAY}"
    -v "${runtime_dir}/${WAYLAND_DISPLAY}:/tmp/wayland/${WAYLAND_DISPLAY}"
  )
elif [[ -n "${DISPLAY:-}" && -d /tmp/.X11-unix ]]; then
  run_args+=(
    -e "DISPLAY=${DISPLAY}"
    -v "/tmp/.X11-unix:/tmp/.X11-unix:ro"
  )
fi

if [[ ${#EXTRA_CMD[@]} -gt 0 ]]; then
  exec docker compose run --rm "${run_args[@]}" agent "${EXTRA_CMD[@]}"
else
  exec docker compose run --rm "${run_args[@]}" agent
fi
