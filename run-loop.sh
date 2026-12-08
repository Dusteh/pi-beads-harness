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
MAX_CYCLES=10

if [[ -z "${IDLE_TIMEOUT:-}" ]]; then
  env_timeout="$(read_dotenv_var IDLE_TIMEOUT)"
  [[ -n "$env_timeout" ]] && IDLE_TIMEOUT="$env_timeout"
fi
IDLE_TIMEOUT="${IDLE_TIMEOUT:-900}"

if [[ -z "${MAX_CYCLE_SECONDS:-}" ]]; then
  env_cycle_timeout="$(read_dotenv_var MAX_CYCLE_SECONDS)"
  [[ -n "$env_cycle_timeout" ]] && MAX_CYCLE_SECONDS="$env_cycle_timeout"
fi
MAX_CYCLE_SECONDS="${MAX_CYCLE_SECONDS:-1800}"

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
    --idle-timeout)
      IDLE_TIMEOUT="$2"
      shift 2
      ;;
    --cycle-timeout)
      MAX_CYCLE_SECONDS="$2"
      shift 2
      ;;
    -h|--help)
      echo "Usage: $0 [--db <beads-db>] [--prefix <prefix>] [--max <cycles=10>] [--idle-timeout <sec=900>] [--cycle-timeout <sec=1800>]"
      echo "Runs one fresh ephemeral Pi agent container per cycle (headless, 0% carry-over context) until the bd queue drains."
      echo "BEADS_DB, BEADS_PREFIX, IDLE_TIMEOUT, and MAX_CYCLE_SECONDS can be set in .env or the environment (CLI flags take precedence)."
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 1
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
IS_TTY=false
[[ -t 0 ]] && IS_TTY=true
ACTIVE_CONTAINER=""
WATCHDOG_PID=""
LAST_PI_RC=0

cleanup_all() {
  if [[ -n "${WATCHDOG_PID:-}" ]]; then
    kill "$WATCHDOG_PID" >/dev/null 2>&1 || true
    WATCHDOG_PID=""
  fi
  if [[ -n "${ACTIVE_CONTAINER:-}" ]]; then
    docker rm -f "$ACTIVE_CONTAINER" >/dev/null 2>&1 || true
    ACTIVE_CONTAINER=""
  fi
}
trap cleanup_all INT TERM EXIT

mkdir -p "$SCRIPT_DIR/logs/sessions"
chmod 775 "$SCRIPT_DIR/logs/sessions" 2>/dev/null || true
RUN_LOG="$SCRIPT_DIR/logs/run-loop-$(date +%Y%m%d-%H%M%S).log"
ln -sfn "$(basename "$RUN_LOG")" "$SCRIPT_DIR/logs/run-loop-latest.log"
exec > >(tee -a "$RUN_LOG") 2>&1

echo "Live log: $RUN_LOG (follow from another terminal: tail -f $SCRIPT_DIR/logs/run-loop-latest.log)"

load_prompt() {
  local path="$1"
  local arg1="${2:-}"
  python3 - "$path" "$arg1" <<'PY'
import sys
text = open(sys.argv[1], encoding="utf-8").read()
arg1 = sys.argv[2]
if text.startswith("---\n"):
    end = text.find("\n---\n", 4)
    if end != -1:
        text = text[end + 5:]
text = text.replace("${1:-}", arg1)
text = text.replace(
    "${1:-from Step 1 or bd ready --type task --exclude-label=in-progress,needs-review,needs-hitl,needs-plan,needs-decompose}",
    arg1 or "from Step 1 or bd ready --type task --exclude-label=in-progress,needs-review,needs-hitl,needs-plan,needs-decompose",
)
print(text.strip())
PY
}

CYCLE_PROMPT="$(load_prompt "$SCRIPT_DIR/pi-agent/prompts/run-cycle.md" "")"

run_bd_check() {
  local cmd="$1"
  docker compose run --rm -T \
    -e "BEADS_DB=${BEADS_DB_ARG}" \
    -e "BEADS_PREFIX=${BEADS_PREFIX_ARG}" \
    agent bash -lc "$cmd" < /dev/null
}

# shellcheck disable=SC1091
source "$SCRIPT_DIR/lib/run_loop_watch.sh"

# Print the first "id" of a bd --json list read from stdin ("" if none)
json_first_id() {
  python3 -c '
import json, sys
s = sys.stdin.read()
i = s.find("[")
items = json.loads(s[i:]) if i != -1 else []
print(items[0]["id"] if items else "")
'
}

# Run a headless Pi container with live JSON streaming and an idle watchdog
run_watched_pi() {
  local container_name="$1" tools_arg="$2" prompt="$3" log_file="$4" timeout_flag="$5"
  local bead_id="${6:-}"

  ACTIVE_CONTAINER="$container_name"
  rm -f "$timeout_flag"
  : > "$log_file"
  local run_start_iso
  run_start_iso="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

  watchdog_loop "$container_name" "$log_file" "$timeout_flag" &
  WATCHDOG_PID=$!

  set +e
  docker compose run --rm -T --name "$container_name" \
    -e "BEADS_DB=${BEADS_DB_ARG}" \
    -e "BEADS_PREFIX=${BEADS_PREFIX_ARG}" \
    -e "BEAD_ID=${bead_id}" \
    agent pi --tools "$tools_arg" --mode json "$prompt" < /dev/null \
    | python3 -u "$SCRIPT_DIR/lib/run_loop_stream.py" | tee "$log_file"
  local rc="${PIPESTATUS[0]}"
  set -e

  if [[ -n "${WATCHDOG_PID:-}" ]]; then
    kill "$WATCHDOG_PID" >/dev/null 2>&1 || true
    wait "$WATCHDOG_PID" 2>/dev/null || true
    WATCHDOG_PID=""
  fi
  write_run_record "$container_name" "$bead_id" "$run_start_iso" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$rc" "$log_file" "$timeout_flag"
  ACTIVE_CONTAINER=""
  LAST_PI_RC="$rc"
  return 0
}

echo "=== pi-beads-harness: Headless Loop (db=${BEADS_DB_ARG}, max=${MAX_CYCLES}, idle-timeout=${IDLE_TIMEOUT}s, cycle-timeout=${MAX_CYCLE_SECONDS}s) ==="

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
        echo "    [d] Hand off to planner for decomposition (swap 'in-progress' -> 'needs-decompose')"
        echo "    [v] Mark ready for review (swap 'in-progress' -> 'needs-review')"
        echo "    [q] Quit and handle manually"
        read -r -p "    Resolve ${oid} [r/d/v/q]: " choice < /dev/tty
        case "$choice" in
          r|R)
            run_bd_check "bd label remove ${oid} in-progress"
            echo "    [OK] Reset ${oid} to ready."
            ;;
          d|D)
            run_bd_check "bd label remove ${oid} in-progress && bd label add ${oid} needs-decompose"
            echo "    [OK] Handed ${oid} off to planner (needs-decompose)."
            ;;
          v|V)
            run_bd_check "bd label remove ${oid} in-progress && bd label add ${oid} needs-review"
            echo "    [OK] Moved ${oid} to needs-review."
            ;;
          *)
            echo "[STOP] Leaving ${oid} as in-progress." >&2
            echo "  To reset:     ./run-agent.sh --db ${BEADS_DB_ARG} --prefix ${BEADS_PREFIX_ARG} -- bd label remove ${oid} in-progress" >&2
            echo "  To decompose: ./run-agent.sh --db ${BEADS_DB_ARG} --prefix ${BEADS_PREFIX_ARG} -- bash -lc 'bd label remove ${oid} in-progress && bd label add ${oid} needs-decompose'" >&2
            exit 2
            ;;
        esac
      else
        echo "[STOP] Non-interactive mode; resolve manually before re-running:" >&2
        echo "  To reset:     ./run-agent.sh --db ${BEADS_DB_ARG} --prefix ${BEADS_PREFIX_ARG} -- bd label remove ${oid} in-progress" >&2
        echo "  To decompose: ./run-agent.sh --db ${BEADS_DB_ARG} --prefix ${BEADS_PREFIX_ARG} -- bash -lc 'bd label remove ${oid} in-progress && bd label add ${oid} needs-decompose'" >&2
        exit 2
      fi
    done <<< "$orphan_lines"
  fi

  # 2. Planner decomposition handoff (runs BEFORE builder when any bead is labeled needs-decompose)
  decomp_raw="$(run_bd_check "bd list --label needs-decompose --json 2>/dev/null || echo '[]'")"
  decomp_id="$(json_first_id <<< "$decomp_raw")"

  if [[ -n "$decomp_id" ]]; then
    echo ">>> [Cycle ${cycle}/${MAX_CYCLES}] Handing ${decomp_id} to planner for decomposition..."
    DECOMPOSE_PROMPT="$(load_prompt "$SCRIPT_DIR/pi-agent/prompts/decompose-bead.md" "$decomp_id")"
    decomp_log="$(mktemp)"
    decomp_timeout="$(mktemp -u)"
    run_watched_pi "pi-loop-$$-decomp-${cycle}" "bash" "$DECOMPOSE_PROMPT" "$decomp_log" "$decomp_timeout" "$decomp_id"
    drc="$LAST_PI_RC"
    if [[ -f "$decomp_timeout" ]]; then
      echo "[STOP] Planner timed out decomposing ${decomp_id}; escalating to needs-hitl." >&2
      watchdog_escalate "$decomp_id" "needs-decompose" "needs-hitl" \
        "TIMEOUT: planner timed out decomposing this bead; needs human breakdown." \
        "$decomp_log"
      rm -f "$decomp_log" "$decomp_timeout"
      continue
    fi
    rm -f "$decomp_log" "$decomp_timeout"
    if [[ "$drc" -ne 0 ]]; then
      echo "[STOP] Planner decomposition exited with code ${drc}." >&2
      exit "$drc"
    fi
    continue
  fi

  # 3. Check if any workable bug, ready review, ready task, or fallback chore exists
  queue_sig="$(run_bd_check '
    python3 - <<'\''PY'\''
import json, subprocess
def ids(args):
    r = subprocess.run(["bd"] + args + ["--json"], capture_output=True, text=True)
    s = r.stdout
    i = s.find("[")
    if i == -1: return []
    return [x["id"] for x in json.loads(s[i:])]
excl = "in-progress,needs-review,needs-hitl,needs-plan,needs-decompose,external"
bugs = ids(["ready", "--type", "bug", f"--exclude-label={excl}"])
revs = ids(["ready", "--label", "needs-review"])
tasks = ids(["ready", "--type", "task", f"--exclude-label={excl},chore"])
chore_by_type = ids(["ready", "--type", "chore", f"--exclude-label={excl}"])
chore_by_label = ids(["ready", "--label", "chore", "--exclude-type=epic", f"--exclude-label={excl}"])
seen = set(bugs) | set(revs) | set(tasks)
chores = []
for cid in chore_by_type + chore_by_label:
    if cid not in seen:
        seen.add(cid)
        chores.append(cid)
print(f"bugs={bugs} revs={revs} tasks={tasks} chores={chores}")
PY
  ')"
  echo "  Queue: $queue_sig"

  if [[ "$queue_sig" == "bugs=[] revs=[] tasks=[] chores=[]" ]]; then
    echo "=== Queue drained! No workable bugs, reviews, tasks, or chores remain. ==="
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

  # Pick the top bead ID so entrypoint.sh can deterministically pre-clone its Repo:
  next_bead_id="$(python3 -c '
import ast, re, sys
s = sys.argv[1]
for key in ("bugs", "revs", "tasks", "chores"):
    m = re.search(key + r"=(\[.*?\])", s)
    if m:
        arr = ast.literal_eval(m.group(1))
        if arr:
            print(arr[0])
            break
' "$queue_sig")"

  # 4. Run one fresh, headless, ephemeral Pi container with idle watchdog
  echo ">>> [Cycle ${cycle}/${MAX_CYCLES}] Launching fresh ephemeral agent container (target=${next_bead_id})..."
  cycle_log="$(mktemp)"
  timeout_flag="$(mktemp -u)"
  run_watched_pi "pi-loop-$$-c${cycle}" "+grep,+find,+ls" "$CYCLE_PROMPT" "$cycle_log" "$timeout_flag" "$next_bead_id"
  rc="$LAST_PI_RC"

  if [[ -f "$timeout_flag" ]]; then
    timeout_reason="$(cat "$timeout_flag" 2>/dev/null || echo "timeout")"
    # Find the hung in-progress bead and hand off to planner (1st hang) or HITL (2nd hang)
    hung_raw="$(run_bd_check "bd list --label in-progress --json 2>/dev/null || echo '[]'")"
    hung_id="$(json_first_id <<< "$hung_raw")"
    if [[ -n "$hung_id" ]]; then
      labels_out="$(run_bd_check "bd label list ${hung_id} 2>/dev/null || true")"
      if grep -q "decomposed-once" <<< "$labels_out"; then
        echo "[WATCHDOG] ${hung_id} already decomposed once (${timeout_reason}) — escalating to needs-hitl."
        watchdog_escalate "$hung_id" "in-progress" "needs-hitl" \
          "TIMEOUT (2nd strike, ${timeout_reason}): exceeded limit after decomposition; escalating to human (needs-hitl)." \
          "$cycle_log"
      else
        echo "[WATCHDOG] First hang on ${hung_id} (${timeout_reason}) — handing off to planner (needs-decompose)."
        watchdog_escalate "$hung_id" "in-progress" "needs-decompose" \
          "TIMEOUT (${timeout_reason}): handing off to planner to split into smaller atomic beads." \
          "$cycle_log"
      fi
      rm -f "$cycle_log" "$timeout_flag"
      continue
    elif [[ -n "$next_bead_id" ]]; then
      next_state="$(run_bd_check "bd show ${next_bead_id} --json 2>/dev/null || echo '[]'" | python3 -c '
import json, sys
s = sys.stdin.read()
i = s.find("[")
items = json.loads(s[i:]) if i != -1 else []
if not items:
    print("unknown")
else:
    st = (items[0].get("status") or "").lower()
    lbs = set(items[0].get("labels") or [])
    if st == "closed":
        print("closed")
    elif "needs-hitl" in lbs:
        print("needs-hitl")
    elif "needs-review" in lbs:
        print("needs-review")
    else:
        print(st or "open")
')"
      if [[ "$next_state" == "closed" || "$next_state" == "needs-hitl" ]]; then
        echo "[WATCHDOG] ${next_bead_id} already reached terminal state (${next_state}) before ${timeout_reason} — continuing to next cycle."
        rm -f "$cycle_log" "$timeout_flag"
        continue
      fi
      if [[ "$next_state" == "needs-review" ]]; then
        echo "[WATCHDOG] Review of ${next_bead_id} timed out (${timeout_reason}) — escalating to needs-hitl."
        watchdog_escalate "$next_bead_id" "needs-review" "needs-hitl" \
          "TIMEOUT (${timeout_reason}): reviewer exceeded cycle limit; escalating to human (needs-hitl)." \
          "$cycle_log"
        rm -f "$cycle_log" "$timeout_flag"
        continue
      fi
      rm -f "$cycle_log" "$timeout_flag"
      echo "[STOP] Cycle ${cycle} timed out (${timeout_reason}) on ${next_bead_id} (state=${next_state})." >&2
      exit 5
    else
      rm -f "$cycle_log" "$timeout_flag"
      echo "[STOP] Cycle ${cycle} timed out (${timeout_reason}) with no in-progress bead claimed." >&2
      exit 5
    fi
  fi

  if [[ "$rc" -ne 0 ]]; then
    echo "[STOP] Cycle ${cycle} exited with code ${rc}." >&2
    rm -f "$cycle_log" "$timeout_flag"
    exit "$rc"
  fi

  if grep -qE 'BUILDER PROTOCOL VIOLATION|PROTOCOL VIOLATION:|BLOCKED:' "$cycle_log"; then
    echo "[STOP] Circuit-breaker tripped in cycle ${cycle} (BLOCKED or PROTOCOL VIOLATION)." >&2
    rm -f "$cycle_log" "$timeout_flag"
    exit 4
  fi
  rm -f "$cycle_log" "$timeout_flag"
done

echo ""
BD_JSON_PY='import json, subprocess
def bd_json(args):
    r = subprocess.run(["bd"] + args + ["--json"], capture_output=True, text=True)
    s = r.stdout
    i = s.find("[")
    return json.loads(s[i:]) if i != -1 else []'
echo "=== Final Status ==="
run_bd_check 'bd status && echo "" && echo "--- ACTION NEEDED (HITL: needs-hitl) ---" && bd list --label needs-hitl && echo "" && echo "--- UPCOMING HITL (hitl-required / Manual test != none) ---" && python3 - <<'\''PY'\''
import re
'"$BD_JSON_PY"'
ready_ids = {x["id"] for x in bd_json(["ready"])}
upcoming = []
for item in bd_json(["list", "--status", "open"]):
    if (item.get("issue_type") or "").lower() == "epic":
        continue
    lbs = set(item.get("labels") or [])
    if "needs-hitl" in lbs:
        continue
    desc = item.get("description") or ""
    mh = re.search(r"^Manual test \(HITL\):\s*(.+)$", desc, re.MULTILINE)
    has_manual = bool(mh and not re.match(r"^(none|n/a)(\b|\s|\(|$)", mh.group(1).strip(), re.IGNORECASE))
    if "hitl-required" in lbs or has_manual:
        st = "ready" if item["id"] in ready_ids else "blocked/waiting"
        upcoming.append((item["id"], st, item.get("title", "")))
if upcoming:
    for bid, st, title in upcoming:
        print(f"  {bid} [{st}]: {title}  (see: bd show {bid})")
else:
    print("  (none)")
PY
echo "" && echo "--- EPICS READY FOR HYGIENE & FINAL MERGE ---" && python3 - <<'\''PY'\''
'"$BD_JSON_PY"'
epics = bd_json(["list", "--type", "epic", "--status", "open"])
ready = []
for ep in epics:
    eid = ep.get("id", "")
    if not eid:
        continue
    kids = bd_json(["list", "--parent", eid, "--all"])
    if kids and all((k.get("status") or "").lower() == "closed" for k in kids):
        ready.append((eid, ep.get("title", "")))
if ready:
    for eid, title in ready:
        print(f"  {eid}: {title}  -> run: /hygiene-epic {eid}")
else:
    print("  (none)")
PY'
