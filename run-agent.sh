#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

BEADS_DB_ARG=""
BEADS_PREFIX_ARG=""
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
    -h|--help)
      echo "Usage: $0 [--db <beads-db>] [--prefix <issue-prefix>] [-- <pi args...>]"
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

cd "$SCRIPT_DIR"
env_args=()
[[ -n "$BEADS_DB_ARG" ]] && env_args+=(-e "BEADS_DB=${BEADS_DB_ARG}")
[[ -n "$BEADS_PREFIX_ARG" ]] && env_args+=(-e "BEADS_PREFIX=${BEADS_PREFIX_ARG}")

if [[ ${#EXTRA_CMD[@]} -gt 0 ]]; then
  exec docker compose run --rm "${env_args[@]}" agent "${EXTRA_CMD[@]}"
else
  exec docker compose run --rm "${env_args[@]}" agent
fi
