#!/usr/bin/env bash
set -euo pipefail

_bead_dir="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
_verify_preflight_lib="${_bead_dir}/lib"
# shellcheck source=lib/bead_workspace.sh disable=SC1091
source "${_bead_dir}/lib/bead_workspace.sh"

usage() {
  cat <<'EOF'
Usage: bead-verify <bead-id> [--repo-dir <path>]
       bead-verify --check-open
       bead-verify --fix-open
EOF
}

if [[ $# -lt 1 || "$1" == "-h" || "$1" == "--help" ]]; then
  usage
  exit 0
fi

id=""
repo_dir_arg=""
check_open=0
fix_open=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --check-open)
      check_open=1
      shift
      ;;
    --fix-open)
      fix_open=1
      shift
      ;;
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
    --*)
      echo "ERROR: unknown option '$1'" >&2
      usage >&2
      exit 2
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

if [[ "$check_open" -eq 1 && "$fix_open" -eq 1 ]]; then
  echo "ERROR: --check-open and --fix-open cannot be combined." >&2
  exit 2
fi

if [[ "$check_open" -eq 1 || "$fix_open" -eq 1 ]]; then
  if [[ -n "$id" || -n "$repo_dir_arg" ]]; then
    echo "ERROR: --check-open/--fix-open do not accept a bead ID or --repo-dir." >&2
    exit 2
  fi
  if [[ ! -f "${_verify_preflight_lib}/verify_preflight.py" ]]; then
    echo "ERROR: verify_preflight.py not found under '${_verify_preflight_lib}'." >&2
    exit 2
  fi
  open_json="$(bd list --status=open --json)"
  if [[ "$check_open" -eq 1 ]]; then
    python3 - "${_verify_preflight_lib}" 3<<< "$open_json" <<'PY'
import json
import os
import sys

lib_dir = sys.argv[1]
sys.path.insert(0, lib_dir)
import verify_preflight

with os.fdopen(3, "r", encoding="utf-8") as fh:
    raw = fh.read()
idx = raw.find("[")
issues = json.loads(raw[idx:]) if idx != -1 else []

findings = verify_preflight.audit_open_beads(issues)
if not findings:
    print("OK: [bead-verify] All open beads have valid Verify: commands.")
    sys.exit(0)

for finding in findings:
    bead_id = finding["id"]
    for err in finding["errors"]:
        print(f"{bead_id}: {err}", file=sys.stderr)
sys.exit(2)
PY
    exit $?
  fi

  python3 - "${_verify_preflight_lib}" 3<<< "$open_json" <<'PY'
import json
import os
import subprocess
import sys

lib_dir = sys.argv[1]
sys.path.insert(0, lib_dir)
import verify_preflight

with os.fdopen(3, "r", encoding="utf-8") as fh:
    raw = fh.read()
idx = raw.find("[")
issues = json.loads(raw[idx:]) if idx != -1 else []


def updater(bead_id, new_desc):
    subprocess.run(
        ["bd", "update", bead_id, "--description", new_desc],
        check=True,
    )


updated = verify_preflight.fix_open_beads(issues, updater)
if not updated:
    print("OK: [bead-verify] No open beads required Verify: rewrites.")
    sys.exit(0)

for item in updated:
    print(f"UPDATED: {item['id']}")
    for err in item["remaining_errors"]:
        print(f"WARNING: {item['id']}: {err}", file=sys.stderr)
sys.exit(0)
PY
  exit $?
fi

if [[ -z "$id" ]]; then
  usage >&2
  exit 2
fi

if [[ ! -f "${_verify_preflight_lib}/verify_preflight.py" ]]; then
  echo "ERROR: verify_preflight.py not found under '${_verify_preflight_lib}'." >&2
  exit 2
fi

bd_json="$(bd show "$id" --json 2>/dev/null || true)"
verify_cmd=""
repo_spec=""
{
  IFS= read -r -d '' verify_cmd || true
  IFS= read -r -d '' repo_spec || true
} < <(python3 - "${_verify_preflight_lib}" 3<<< "$bd_json" <<'PY'
import json
import os
import re
import sys

sys.path.insert(0, sys.argv[1])
import verify_preflight

with os.fdopen(3, "r", encoding="utf-8") as fh:
    s = fh.read()
i = s.find("[")
if i == -1:
    sys.exit(0)
items = json.loads(s[i:])
desc = (items[0].get("description") or "") if items else ""
verify_cmd = verify_preflight.extract_verify_cmd(desc)
mr = re.search(r"^Repo:\s*([A-Za-z0-9_.:/@-]+)", desc, re.MULTILINE)
repo_spec = mr.group(1).rstrip("/") if mr else ""
sys.stdout.write(verify_cmd + "\0" + repo_spec + "\0")
PY
)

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

preflight_rc=0
python3 - "${_verify_preflight_lib}" "$verify_cmd" "$run_dir" 3<<< "$bd_json" <<'PY' || preflight_rc=$?
import json
import os
import sys

lib_dir, verify_cmd, run_dir = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path.insert(0, lib_dir)
import verify_preflight

with os.fdopen(3, "r", encoding="utf-8") as fh:
    raw_json = fh.read()

desc = ""
idx = raw_json.find("[")
if idx != -1:
    try:
        items = json.loads(raw_json[idx:])
        desc = (items[0].get("description") or "") if items else ""
    except json.JSONDecodeError:
        desc = ""

errors = verify_preflight.validate_verify_cmd(verify_cmd, desc, run_dir)
if errors:
    for err in errors:
        print(err, file=sys.stderr)
    sys.exit(2)
PY
if [[ "$preflight_rc" -ne 0 ]]; then
  exit "$preflight_rc"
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
