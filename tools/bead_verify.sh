#!/usr/bin/env bash
set -euo pipefail

if [[ $# -lt 1 || "$1" == "-h" || "$1" == "--help" ]]; then
  echo "Usage: bead-verify <bead-id>"
  exit 0
fi

id="$1"

verify_cmd="$(bd show "$id" --json 2>/dev/null | python3 -c '
import json, re, sys
s = sys.stdin.read()
i = s.find("[")
if i == -1:
    sys.exit(0)
items = json.loads(s[i:])
desc = (items[0].get("description") or "") if items else ""
m = re.search(r"^Verify:\s*(.+)$", desc, re.MULTILINE)
if m:
    print(m.group(1).strip())
')"

if [[ -z "$verify_cmd" ]]; then
  echo "ERROR: No 'Verify:' line found in bead '$id'." >&2
  exit 2
fi

echo "=== [bead-verify] $id: $verify_cmd ==="
if [[ "$verify_cmd" == *gradle* ]]; then
  out_log="$(mktemp)"
  trap 'rm -f "$out_log"' EXIT
  set +e
  bash -lc "$verify_cmd" 2>&1 | tee "$out_log"
  rc="${PIPESTATUS[0]}"
  set -e
  if [[ "$rc" -eq 0 ]] && grep -qE 'Task :.*test UP-TO-DATE' "$out_log"; then
    echo "WARNING: [bead-verify] Gradle reported test task UP-TO-DATE (tests may not have executed). Add --rerun-tasks or cleanTest to Verify:." >&2
  fi
  exit "$rc"
fi
bash -lc "$verify_cmd"
