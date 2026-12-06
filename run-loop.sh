#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

BEADS_DB_ARG="gm"
BEADS_PREFIX_ARG="gm"
MAX_CYCLES=10

if [[ -z "${IDLE_TIMEOUT:-}" && -f "$SCRIPT_DIR/.env" ]]; then
  env_timeout="$(grep -E '^[[:space:]]*IDLE_TIMEOUT=' "$SCRIPT_DIR/.env" | tail -n 1 | cut -d= -f2- | tr -d '[:space:]"'\''' || true)"
  [[ -n "$env_timeout" ]] && IDLE_TIMEOUT="$env_timeout"
fi
IDLE_TIMEOUT="${IDLE_TIMEOUT:-900}"

if [[ -z "${MAX_CYCLE_SECONDS:-}" && -f "$SCRIPT_DIR/.env" ]]; then
  env_cycle_timeout="$(grep -E '^[[:space:]]*MAX_CYCLE_SECONDS=' "$SCRIPT_DIR/.env" | tail -n 1 | cut -d= -f2- | tr -d '[:space:]"'\''' || true)"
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
      echo "IDLE_TIMEOUT and MAX_CYCLE_SECONDS can also be set in .env or the environment (CLI flags take precedence)."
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

# Attach diagnostic summary + collapsible cycle log tail to a bead comment, swap labels, and sync to Forgejo
watchdog_escalate() {
  local bead_id="$1"
  local remove_label="$2"
  local add_label="$3"
  local headline="$4"
  local log_path="$5"
  local comment_body
  comment_body="$(python3 - "$headline" "$log_path" "$(basename "$RUN_LOG")" "$add_label" "$bead_id" <<'PY'
import re, sys
headline, log_path, run_log_name, add_label, bead_id = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5]
try:
    lines = open(log_path, encoding="utf-8", errors="replace").read().splitlines()
except OSError:
    lines = []
peak_ctx = 0
last_turn = ""
tool_lines = []
for ln in lines:
    m = re.search(r"\[subagent\]\s+(\w+)\s+t=(\d+)\s+ctx=(\d+)k\s*(.*)", ln)
    if m:
        ag, tnum, ctx_k, rest = m.group(1), m.group(2), int(m.group(3)), m.group(4).strip()
        peak_ctx = max(peak_ctx, ctx_k)
        last_turn = f"{ag} t={tnum} ctx={ctx_k}k"
        if rest:
            tool_lines.append(f"t={tnum}({ctx_k}k) {rest[:90]}")
    elif "-> " in ln and "[" in ln:
        tool_lines.append(ln.split("-> ", 1)[1][:90])
tail_actions = " ; ".join(tool_lines[-3:]) if tool_lines else "no tool calls logged"
stats = f"{last_turn}, peak_ctx={peak_ctx}k" if last_turn else "no subagent turns"
log_tail = "\n".join(lines[-80:])[-6000:]
if add_label == "needs-hitl":
    body = (
        f"### Human Intervention Required (HITL)\n\n"
        f"**Reason:** {headline}\n\n"
        f"**Diagnostics:** {stats} | **Last actions:** {tail_actions} | **Log:** `logs/{run_log_name}`\n\n"
        f"#### How to Investigate & Resolve\n"
        f"1. Inspect the cycle log tail below (or `logs/{run_log_name}`) to see where the agent got stuck.\n"
        f"2. If a branch exists (`bead/{bead_id}`), check its current diff or partial commits.\n"
        f"3. Comment one of the commands below on this issue:\n"
        f"   - `/hitl retry [guidance]` — return `{bead_id}` to ready build queue with hints\n"
        f"   - `/hitl review [notes]` — move `{bead_id}` to `needs-review`\n"
        f"   - `/hitl decompose [notes]` — hand `{bead_id}` off to planner (`needs-decompose`)\n"
        f"   - `/hitl pass [notes]` — merge `bead/{bead_id}` and close\n"
        f"   - `/hitl fail <what failed>` — file a P0 bug blocking `{bead_id}`\n\n"
        f"<details>\n<summary>Cycle log tail (logs/{run_log_name})</summary>\n\n"
        f"~~~~text\n{log_tail}\n~~~~\n</details>"
    )
else:
    body = (
        f"{headline}\n\n"
        f"Diagnostics: {stats} | Last actions: {tail_actions} | Log: `logs/{run_log_name}`\n\n"
        f"<details>\n<summary>Cycle log tail (logs/{run_log_name})</summary>\n\n"
        f"~~~~text\n{log_tail}\n~~~~\n</details>"
    )
print(body)
PY
)"
  docker compose run --rm -T \
    -e "BEADS_DB=${BEADS_DB_ARG}" \
    -e "BEADS_PREFIX=${BEADS_PREFIX_ARG}" \
    -e "WATCHDOG_COMMENT=${comment_body}" \
    agent bash -lc "bd label remove \"$bead_id\" \"$remove_label\" || true; bd label add \"$bead_id\" \"$add_label\" && bd comment \"$bead_id\" \"\$WATCHDOG_COMMENT\" && (command -v forgejo-sync >/dev/null 2>&1 && forgejo-sync push || true)" < /dev/null
}

# Persist a per-subagent run record (start/end, exit code, last tool call, transcript path)
write_run_record() {
  local container="$1" bead_id="$2" start_iso="$3" end_iso="$4" rc="$5" log_file="$6" timeout_flag="$7"
  local dir="${RUN_RECORD_DIR:-${SCRIPT_DIR:-.}/logs/runs}"
  local last_tool="" timeout_reason=""
  mkdir -p "$dir" || return 0
  if [[ -f "$log_file" ]]; then
    last_tool="$(grep -E '^\[[0-9:]+\] -> ' "$log_file" | tail -n 1 | sed -E 's/^\[[0-9:]+\] -> //' || true)"
  fi
  [[ -f "$timeout_flag" ]] && timeout_reason="$(cat "$timeout_flag")"
  python3 -c '
import json, sys
k = ["container", "bead_id", "start", "end", "exit_code", "transcript", "last_tool_call", "timeout"]
v = sys.argv[1:]
rec = dict(zip(k, v))
rec["exit_code"] = int(rec["exit_code"])
print(json.dumps(rec, indent=2))
' "$container" "$bead_id" "$start_iso" "$end_iso" "$rc" "$log_file" "$last_tool" "$timeout_reason" > "$dir/${container}.json" || true
  return 0
}

# Run a headless Pi container with live JSON streaming and an idle watchdog
run_watched_pi() {
  local container_name="$1"
  local tools_arg="$2"
  local prompt="$3"
  local log_file="$4"
  local timeout_flag="$5"
  local bead_id="${6:-}"

  ACTIVE_CONTAINER="$container_name"
  rm -f "$timeout_flag"
  : > "$log_file"
  local run_start_iso
  run_start_iso="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

  # Background watchdog: kills container if idle >= IDLE_TIMEOUT or total elapsed >= MAX_CYCLE_SECONDS
  (
    local start_ts now last_mod idle elapsed
    start_ts="$(date +%s)"
    while true; do
      sleep 15
      now="$(date +%s)"
      if [[ -s "$log_file" ]]; then
        last_mod="$(stat -c %Y "$log_file" 2>/dev/null || echo "$start_ts")"
      else
        last_mod="$start_ts"
      fi
      idle=$((now - last_mod))
      elapsed=$((now - start_ts))
      if [[ "$idle" -ge "$IDLE_TIMEOUT" ]]; then
        echo "[WATCHDOG] No output for ${idle}s (idle limit ${IDLE_TIMEOUT}s) — stopping ${container_name}..." >&2
        echo "idle (${idle}s >= ${IDLE_TIMEOUT}s)" > "$timeout_flag"
        docker stop -t 5 "$container_name" >/dev/null 2>&1 || true
        docker rm -f "$container_name" >/dev/null 2>&1 || true
        exit 0
      fi
      if [[ "$elapsed" -ge "$MAX_CYCLE_SECONDS" ]]; then
        echo "[WATCHDOG] Total cycle runtime ${elapsed}s reached wall-clock cap (${MAX_CYCLE_SECONDS}s) — stopping ${container_name}..." >&2
        echo "wall-clock (${elapsed}s >= ${MAX_CYCLE_SECONDS}s)" > "$timeout_flag"
        docker stop -t 5 "$container_name" >/dev/null 2>&1 || true
        docker rm -f "$container_name" >/dev/null 2>&1 || true
        exit 0
      fi
    done
  ) &
  WATCHDOG_PID=$!

  set +e
  docker compose run --rm -T --name "$container_name" \
    -e "BEADS_DB=${BEADS_DB_ARG}" \
    -e "BEADS_PREFIX=${BEADS_PREFIX_ARG}" \
    -e "BEAD_ID=${bead_id}" \
    agent pi --tools "$tools_arg" --mode json "$prompt" < /dev/null \
    | python3 -u -c '
import json, sys, datetime, time
last_update = ""
turn_start_t = time.monotonic()
last_hb_t = turn_start_t
hb_chunks = 0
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
        turn_start_t = time.monotonic()
        last_hb_t = turn_start_t
        hb_chunks = 0
        print(f"[{ts}] ... thinking", flush=True)
    elif t == "message_update":
        hb_chunks += 1
        now_t = time.monotonic()
        if now_t - last_hb_t >= 15:
            elapsed = int(now_t - turn_start_t)
            sys.stderr.write(f"[{ts}] ... working ({elapsed}s, {hb_chunks} chunks)\n")
            sys.stderr.flush()
            last_hb_t = now_t
    elif t == "tool_execution_start":
        name = ev.get("toolName", "?")
        args = str(ev.get("args", ""))[:140].replace("\n", " ")
        print(f"[{ts}] -> {name} {args}", flush=True)
    elif t == "tool_execution_update":
        name = ev.get("toolName", "?")
        partial = ev.get("partialResult") or ev.get("result") or ""
        msg_line = ""
        if isinstance(partial, dict):
            details = partial.get("details") or {}
            if isinstance(details, dict) and details.get("kind") == "pi-subagent":
                results = details.get("results") or []
                parts = []
                for r in results:
                    ag = r.get("agent", "?")
                    u = r.get("usage") or {}
                    turns = u.get("turns", 0)
                    ctx_tok = u.get("contextTokens") or u.get("input") or 0
                    last_tool = ""
                    for m in reversed(r.get("messages") or []):
                        if m.get("role") == "assistant":
                            for c in reversed(m.get("content") or []):
                                if isinstance(c, dict) and c.get("type") == "toolCall":
                                    tn = c.get("name", "?")
                                    ta = str(c.get("arguments", ""))[:80].replace("\n", " ")
                                    last_tool = f"{tn} {ta}"
                                    break
                        if last_tool:
                            break
                    parts.append(f"{ag} t={turns} ctx={ctx_tok//1000}k {last_tool}".strip())
                msg_line = " | ".join(parts)
            if not msg_line:
                content = partial.get("content") or []
                if isinstance(content, list) and content:
                    first = content[0]
                    partial = first.get("text", str(partial)) if isinstance(first, dict) else str(first)
                snip = str(partial).strip().splitlines()
                msg_line = snip[-1][:160] if snip else ""
        else:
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
            if msg.get("errorMessage") or msg.get("stopReason") == "error":
                emsg = msg.get("errorMessage") or msg.get("stopReason")
                print(f"[{ts}] [error] {emsg}", flush=True)
            for c in (msg.get("content") or []):
                if isinstance(c, dict) and c.get("type") == "text":
                    txt = (c.get("text") or "").strip()
                    if txt:
                        print(f"[{ts}] [assistant]\n{txt}", flush=True)
    elif t in ("agent_end", "turn_end", "error"):
        err_msg = ev.get("error")
        if err_msg:
            print(f"[{ts}] [error] {err_msg}", flush=True)
' | tee "$log_file"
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
  decomp_id="$(python3 -c '
import json, sys
s = sys.stdin.read()
i = s.find("[")
items = json.loads(s[i:]) if i != -1 else []
print(items[0]["id"] if items else "")
' <<< "$decomp_raw")"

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
    hung_id="$(python3 -c '
import json, sys
s = sys.stdin.read()
i = s.find("[")
items = json.loads(s[i:]) if i != -1 else []
print(items[0]["id"] if items else "")
' <<< "$hung_raw")"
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
echo "=== Final Status ==="
run_bd_check 'bd status && echo "" && echo "--- ACTION NEEDED (HITL: needs-hitl) ---" && bd list --label needs-hitl && echo "" && echo "--- UPCOMING HITL (hitl-required / Manual test != none) ---" && python3 - <<'\''PY'\''
import json, re, subprocess
def bd_json(args):
    r = subprocess.run(["bd"] + args + ["--json"], capture_output=True, text=True)
    s = r.stdout
    i = s.find("[")
    return json.loads(s[i:]) if i != -1 else []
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
import json, subprocess
def bd_json(args):
    r = subprocess.run(["bd"] + args + ["--json"], capture_output=True, text=True)
    s = r.stdout
    i = s.find("[")
    return json.loads(s[i:]) if i != -1 else []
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
