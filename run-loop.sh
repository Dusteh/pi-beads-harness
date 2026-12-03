#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

BEADS_DB_ARG="gm"
BEADS_PREFIX_ARG="gm"
MAX_CYCLES=10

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
    --max)
      MAX_CYCLES="$2"
      shift 2
      ;;
    -h|--help)
      echo "Usage: $0 [--db <beads-db>] [--prefix <prefix>] [--max <cycles=10>]"
      echo "Runs one fresh ephemeral Pi agent container per cycle (headless, 0% carry-over context) until the bd queue drains."
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 1
      ;;
  esac
done

cd "$SCRIPT_DIR"
IS_TTY=false
[[ -t 0 ]] && IS_TTY=true
ACTIVE_CONTAINER=""
cleanup_container() {
  if [[ -n "${ACTIVE_CONTAINER:-}" ]]; then
    docker rm -f "$ACTIVE_CONTAINER" >/dev/null 2>&1 || true
    ACTIVE_CONTAINER=""
  fi
}
trap cleanup_container INT TERM EXIT
mkdir -p "$SCRIPT_DIR/logs"
RUN_LOG="$SCRIPT_DIR/logs/run-loop-$(date +%Y%m%d-%H%M%S).log"
ln -sfn "$(basename "$RUN_LOG")" "$SCRIPT_DIR/logs/run-loop-latest.log"
exec > >(tee -a "$RUN_LOG") 2>&1

echo "Live log: $RUN_LOG (follow from another terminal: tail -f $SCRIPT_DIR/logs/run-loop-latest.log)"

# Build the headless /run-cycle prompt body (strip YAML frontmatter and empty $1 placeholder)
CYCLE_PROMPT="$(python3 - "$SCRIPT_DIR/pi-agent/prompts/run-cycle.md" <<'PY'
import sys
text = open(sys.argv[1], encoding="utf-8").read()
if text.startswith("---\n"):
    end = text.find("\n---\n", 4)
    if end != -1:
        text = text[end + 5:]
text = text.replace("${1:-}", "").replace("${1:-from Step 1 or bd ready --type task --exclude-label=in-progress,needs-review,needs-hitl,needs-plan}", "from Step 1 or bd ready --type task --exclude-label=in-progress,needs-review,needs-hitl,needs-plan")
print(text.strip())
PY
)"

run_bd_check() {
  local cmd="$1"
  docker compose run --rm -T \
    -e "BEADS_DB=${BEADS_DB_ARG}" \
    -e "BEADS_PREFIX=${BEADS_PREFIX_ARG}" \
    agent bash -lc "$cmd"
}

echo "=== pi-beads-harness: Headless Loop (db=${BEADS_DB_ARG}, max=${MAX_CYCLES}) ==="

last_sig=""
same_sig_count=0

for cycle in $(seq 1 "$MAX_CYCLES"); do
  echo ""
  echo ">>> [Cycle ${cycle}/${MAX_CYCLES}] Syncing Forgejo <-> bd issue trackers..."
  run_bd_check "forgejo-sync sync || true"

  echo ">>> [Cycle ${cycle}/${MAX_CYCLES}] Checking bd queue..."

  # 1. Check for orphaned in-progress beads
  orphans="$(run_bd_check "bd list --label in-progress --json 2>/dev/null || echo '[]'")"
  orphan_lines="$(python3 -c '
import json, sys
s = sys.stdin.read()
i = s.find("[")
items = json.loads(s[i:]) if i != -1 else []
for x in items:
    bid = x.get("id", "")
    title = x.get("title", "")
    print(f"{bid}\t{title}")
' <<< "$orphans")"

  if [[ -n "$orphan_lines" ]]; then
    echo "[ORPHAN] Found in-progress bead(s) from an interrupted run:"
    while IFS=$'\t' read -r oid otitle; do
      [[ -z "$oid" ]] && continue
      echo "  - ${oid}: ${otitle}"
      if [[ "$IS_TTY" == "true" ]]; then
        echo "    [r] Reset to ready (remove 'in-progress' so builder retries fresh)"
        echo "    [v] Mark ready for review (swap 'in-progress' -> 'needs-review')"
        echo "    [q] Quit and handle manually"
        read -r -p "    Resolve ${oid} [r/v/q]: " choice < /dev/tty
        case "$choice" in
          r|R)
            run_bd_check "bd label remove ${oid} in-progress"
            echo "    [OK] Reset ${oid} to ready."
            ;;
          v|V)
            run_bd_check "bd label remove ${oid} in-progress && bd label add ${oid} needs-review"
            echo "    [OK] Moved ${oid} to needs-review."
            ;;
          *)
            echo "[STOP] Leaving ${oid} as in-progress." >&2
            echo "  To reset:  ./run-agent.sh --db ${BEADS_DB_ARG} --prefix ${BEADS_PREFIX_ARG} -- bd label remove ${oid} in-progress" >&2
            echo "  To review: ./run-agent.sh --db ${BEADS_DB_ARG} --prefix ${BEADS_PREFIX_ARG} -- bash -lc 'bd label remove ${oid} in-progress && bd label add ${oid} needs-review'" >&2
            exit 2
            ;;
        esac
      else
        echo "[STOP] Non-interactive mode; resolve manually before re-running:" >&2
        echo "  To reset:  ./run-agent.sh --db ${BEADS_DB_ARG} --prefix ${BEADS_PREFIX_ARG} -- bd label remove ${oid} in-progress" >&2
        echo "  To review: ./run-agent.sh --db ${BEADS_DB_ARG} --prefix ${BEADS_PREFIX_ARG} -- bash -lc 'bd label remove ${oid} in-progress && bd label add ${oid} needs-review'" >&2
        exit 2
      fi
    done <<< "$orphan_lines"
  fi

  # 2. Check if any workable bug, ready review, or ready task exists
  queue_sig="$(run_bd_check '
    python3 - <<'\''PY'\''
import json, subprocess
def ids(args):
    r = subprocess.run(["bd"] + args + ["--json"], capture_output=True, text=True)
    s = r.stdout
    i = s.find("[")
    if i == -1: return []
    return [x["id"] for x in json.loads(s[i:])]
bugs = ids(["ready", "--type", "bug", "--exclude-label=in-progress,needs-review,needs-hitl,needs-plan"])
revs = ids(["ready", "--label", "needs-review"])
tasks = ids(["ready", "--type", "task", "--exclude-label=in-progress,needs-review,needs-hitl,needs-plan"])
print(f"bugs={bugs} revs={revs} tasks={tasks}")
PY
  ')"
  echo "  Queue: $queue_sig"

  if [[ "$queue_sig" == "bugs=[] revs=[] tasks=[]" ]]; then
    echo "=== Queue drained! No workable bugs, reviews, or tasks remain. ==="
    break
  fi

  # Circuit-breaker: stop if the exact same queue signature repeats 3 times (no progress)
  if [[ "$queue_sig" == "$last_sig" ]]; then
    same_sig_count=$((same_sig_count + 1))
    if [[ "$same_sig_count" -ge 2 ]]; then
      echo "[STOP] Circuit-breaker: queue state unchanged across 3 consecutive cycles ($queue_sig)." >&2
      exit 3
    fi
  else
    last_sig="$queue_sig"
    same_sig_count=0
  fi

  # 3. Run one fresh, headless, ephemeral Pi container with live streaming progress
  echo ">>> [Cycle ${cycle}/${MAX_CYCLES}] Launching fresh ephemeral agent container..."
  cycle_log="$(mktemp)"
  ACTIVE_CONTAINER="pi-loop-$$-c${cycle}"
  set +e
  docker compose run --rm -T --name "$ACTIVE_CONTAINER" \
    -e "BEADS_DB=${BEADS_DB_ARG}" \
    -e "BEADS_PREFIX=${BEADS_PREFIX_ARG}" \
    agent pi --tools +grep,+find,+ls --no-session --mode json "$CYCLE_PROMPT" < /dev/null \
    | python3 -u -c '
import json, sys, datetime
last_update = ""
for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    ts = datetime.datetime.now().strftime("%H:%M:%S")
    try:
        ev = json.loads(line)
    except Exception:
        print(f"[{ts}] {line}", flush=True)
        continue
    t = ev.get("type", "")
    if t == "turn_start":
        print(f"[{ts}] ... thinking", flush=True)
    elif t == "tool_execution_start":
        name = ev.get("toolName", "?")
        args = str(ev.get("args", ""))[:140].replace("\n", " ")
        print(f"[{ts}] -> {name} {args}", flush=True)
    elif t == "tool_execution_update":
        name = ev.get("toolName", "?")
        partial = ev.get("partialResult") or ev.get("result") or ""
        if isinstance(partial, dict):
            content = partial.get("content") or []
            if isinstance(content, list) and content:
                partial = content[0].get("text", str(partial)) if isinstance(content[0], dict) else str(content[0])
        snip = str(partial).strip().splitlines()
        msg_line = snip[-1][:160] if snip else ""
        if msg_line and msg_line != last_update:
            last_update = msg_line
            print(f"[{ts}]    [{name}] {msg_line}", flush=True)
    elif t == "tool_execution_end":
        name = ev.get("toolName", "?")
        err = "ERR" if ev.get("isError") else "ok"
        res = str(ev.get("result", ""))[:180].replace("\n", " ")
        print(f"[{ts}] <- {name} ({err}): {res}", flush=True)
        last_update = ""
    elif t == "message_end":
        msg = ev.get("message") or {}
        if msg.get("role") == "assistant":
            for c in (msg.get("content") or []):
                if isinstance(c, dict) and c.get("type") == "text":
                    txt = (c.get("text") or "").strip()
                    if txt:
                        print(f"[{ts}] [assistant]\n{txt}", flush=True)
    elif t in ("agent_end", "turn_end", "error"):
        err_msg = ev.get("error")
        if err_msg:
            print(f"[{ts}] [error] {err_msg}", flush=True)
' | tee "$cycle_log"
  rc="${PIPESTATUS[0]}"
  ACTIVE_CONTAINER=""
  set -e

  if [[ "$rc" -ne 0 ]]; then
    echo "[STOP] Cycle ${cycle} exited with code ${rc}." >&2
    rm -f "$cycle_log"
    exit "$rc"
  fi

  if grep -qE 'BUILDER PROTOCOL VIOLATION|PROTOCOL VIOLATION:|BLOCKED:' "$cycle_log"; then
    echo "[STOP] Circuit-breaker tripped in cycle ${cycle} (BLOCKED or PROTOCOL VIOLATION)." >&2
    rm -f "$cycle_log"
    exit 4
  fi
  rm -f "$cycle_log"
done

echo ""
echo "=== Final Status ==="
run_bd_check "bd status && echo '' && echo '--- ACTION NEEDED (HITL) ---' && bd list --label needs-hitl"
