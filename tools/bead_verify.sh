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
bash -lc "$verify_cmd"
