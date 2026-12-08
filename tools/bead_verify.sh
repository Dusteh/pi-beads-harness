#!/usr/bin/env bash
set -euo pipefail

_bead_dir="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
# shellcheck source=lib/bead_workspace.sh disable=SC1091
source "${_bead_dir}/lib/bead_workspace.sh"

usage() {
  echo "Usage: bead-verify <bead-id> [--repo-dir <path>]"
}

if [[ $# -lt 1 || "$1" == "-h" || "$1" == "--help" ]]; then
  usage
  exit 0
fi

id=""
repo_dir_arg=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --repo-dir)
      if [[ $# -lt 2 ]]; then
        echo "ERROR: --repo-dir requires an argument" >&2
        exit 2
      fi
      repo_dir_arg="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      if [[ -z "$id" ]]; then
        id="$1"
      else
        echo "ERROR: unexpected argument '$1'" >&2
        usage >&2
        exit 2
      fi
      shift
      ;;
  esac
done

if [[ -z "$id" ]]; then
  usage >&2
  exit 2
fi

meta="$(bd show "$id" --json 2>/dev/null | python3 -c '
import json, re, sys
s = sys.stdin.read()
i = s.find("[")
if i == -1:
    sys.exit(0)
items = json.loads(s[i:])
desc = (items[0].get("description") or "") if items else ""
mv = re.search(r"^Verify:\s*(.+)$", desc, re.MULTILINE)
mr = re.search(r"^Repo:\s*([A-Za-z0-9_.:/@-]+)", desc, re.MULTILINE)
print(mv.group(1).strip() if mv else "")
print(mr.group(1).rstrip("/") if mr else "")
')"

verify_cmd="$(sed -n '1p' <<< "$meta")"
repo_spec="$(sed -n '2p' <<< "$meta")"

if [[ -z "$verify_cmd" ]]; then
  echo "ERROR: No 'Verify:' line found in bead '$id'." >&2
  exit 2
fi

run_dir="$PWD"
if [[ -n "$repo_dir_arg" ]]; then
  if [[ ! -d "$repo_dir_arg" ]]; then
    echo "ERROR: --repo-dir '$repo_dir_arg' does not exist." >&2
    exit 2
  fi
  run_dir="$repo_dir_arg"
elif [[ -n "$repo_spec" ]]; then
  repo_name="$(basename "${repo_spec%.git}")"
  ws_dir="$(bead_ws_lookup build "$id" 2>/dev/null || bead_ws_lookup review "$id" 2>/dev/null || true)"
  if [[ -n "$ws_dir" && -d "${ws_dir}/${repo_name}/.git" ]]; then
    run_dir="${ws_dir}/${repo_name}"
  else
    toplevel="$(git rev-parse --show-toplevel 2>/dev/null || true)"
    if [[ -n "$toplevel" && "$(basename "$toplevel")" == "$repo_name" ]]; then
      run_dir="$toplevel"
    elif [[ -d "./${repo_name}/.git" ]]; then
      run_dir="./${repo_name}"
    fi
  fi
fi

echo "=== [bead-verify] $id (cwd=$run_dir): $verify_cmd ==="
if [[ "$verify_cmd" == *gradle* ]]; then
  out_log="$(mktemp)"
  trap 'rm -f "$out_log"' EXIT
  set +e
  (cd "$run_dir" && bash -lc "$verify_cmd") 2>&1 | tee "$out_log"
  rc="${PIPESTATUS[0]}"
  set -e
  if [[ "$rc" -eq 0 ]] && grep -qE 'Task :.*test UP-TO-DATE' "$out_log"; then
    echo "WARNING: [bead-verify] Gradle reported test task UP-TO-DATE (tests may not have executed). Add --rerun-tasks or cleanTest to Verify:." >&2
  fi
  exit "$rc"
fi
(cd "$run_dir" && bash -lc "$verify_cmd")
