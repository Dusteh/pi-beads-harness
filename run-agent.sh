#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ $# -lt 1 ]]; then
  echo "Usage: $0 <owner/repo | full-git-url> [--db <beads-db>] [-- <pi args...>]" >&2
  exit 1
fi

REPO_ARG="$1"
shift

BEADS_DB_ARG=""
EXTRA_CMD=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --db)
      BEADS_DB_ARG="$2"
      shift 2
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

cd "$SCRIPT_DIR"
env_args=(-e "REPO=${REPO_ARG}")
if [[ -n "$BEADS_DB_ARG" ]]; then
  env_args+=(-e "BEADS_DB=${BEADS_DB_ARG}")
fi

if [[ ${#EXTRA_CMD[@]} -gt 0 ]]; then
  exec docker compose run --rm "${env_args[@]}" agent "${EXTRA_CMD[@]}"
else
  exec docker compose run --rm "${env_args[@]}" agent
fi
