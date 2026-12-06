#!/usr/bin/env bash
# Watchdog helpers for run-loop.sh (sourced; expects BEADS_DB_ARG, BEADS_PREFIX_ARG,
# RUN_LOG, IDLE_TIMEOUT, MAX_CYCLE_SECONDS and SCRIPT_DIR to be set by the caller).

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

# Stop and remove a container, recording the reason in the timeout flag file
watchdog_stop() {
  local container_name="$1" timeout_flag="$2" reason="$3" message="$4"
  echo "[WATCHDOG] ${message} — stopping ${container_name}..." >&2
  echo "$reason" > "$timeout_flag"
  docker stop -t 5 "$container_name" >/dev/null 2>&1 || true
  docker rm -f "$container_name" >/dev/null 2>&1 || true
}

# Poll the log file; stop the container when idle >= IDLE_TIMEOUT or elapsed >= MAX_CYCLE_SECONDS
watchdog_loop() {
  local container_name="$1" log_file="$2" timeout_flag="$3"
  local start_ts now last_mod idle elapsed
  start_ts="$(date +%s)"
  while true; do
    sleep 15
    now="$(date +%s)"
    last_mod="$start_ts"
    [[ -s "$log_file" ]] && last_mod="$(stat -c %Y "$log_file" 2>/dev/null || echo "$start_ts")"
    idle=$((now - last_mod))
    elapsed=$((now - start_ts))
    if [[ "$idle" -ge "$IDLE_TIMEOUT" ]]; then
      watchdog_stop "$container_name" "$timeout_flag" "idle (${idle}s >= ${IDLE_TIMEOUT}s)" \
        "No output for ${idle}s (idle limit ${IDLE_TIMEOUT}s)"
      return 0
    fi
    if [[ "$elapsed" -ge "$MAX_CYCLE_SECONDS" ]]; then
      watchdog_stop "$container_name" "$timeout_flag" \
        "wall-clock (${elapsed}s >= ${MAX_CYCLE_SECONDS}s)" \
        "Total cycle runtime ${elapsed}s reached wall-clock cap (${MAX_CYCLE_SECONDS}s)"
      return 0
    fi
  done
}
