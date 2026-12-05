---
description: "Continuously run sequential build -> review cycles until no workable bugs, reviews, or tasks remain (with safety circuit-breakers)"
argument-hint: "[max-cycles=10]"
---
Run sequential build → review cycles continuously until the queue has **no workable beads left** (or a safety circuit-breaker trips). Run subagents **one at a time** (never in parallel—the local GPU runs `--parallel 1`), and **never batch dependent steps** (e.g. `builder` → label check → `reviewer`) into one message/turn since parallel tool calls execute concurrently. **Do not `read` project source or test files in this coordinator session.** **Never pass a `session` parameter when calling `builder` or `reviewer`** (omitting `session` guarantees a strictly fresh, ephemeral context every call).

Max cycles for this run: `${1:-10}`

Repeat for `cycle = 1 .. ${1:-10}`:

1. **Pre-flight check:**
   - Run `bd list --label in-progress`. If any bead is labeled `in-progress`, **STOP immediately** (orphaned build) and ask the user how to proceed.

2. **Select next workable item (strict priority order):**
   - **Priority 1 — Open unbuilt `bug` beads:**
     Run `bd ready --type bug --exclude-label=in-progress,needs-review,needs-hitl,needs-plan`.
     If non-empty, pick the highest-priority `bug` → go to **Step 3 (Build → Review)**.
   - **Priority 2 — Unblocked `needs-review` beads:**
     Run `bd ready --label needs-review`.
     If non-empty, pick the highest-priority bead `<id>`, sanity-check `bd comments <id>` (if it is a brand-new `bug` with no `READY FOR REVIEW:` comment, run `bd label remove <id> needs-review` and send it to **Step 3** instead); otherwise delegate `<id>` directly to **`reviewer`** (ephemeral) and jump to **Step 5**.
   - **Priority 3 — Open unbuilt `task` beads:**
     Run `bd ready --type task --exclude-label=in-progress,needs-review,needs-hitl,needs-plan,needs-decompose,external,chore`.
     If non-empty, pick the highest-priority `task` → go to **Step 3 (Build → Review)**.
   - **Priority 4 — Fallback `chore` beads (ONLY when Priorities 1–3 are all empty):**
     Run `bd ready --type chore --exclude-label=in-progress,needs-review,needs-hitl,needs-plan,needs-decompose,external` and `bd ready --label chore --exclude-type=epic --exclude-label=in-progress,needs-review,needs-hitl,needs-plan,needs-decompose,external`.
     If non-empty, deterministically pick the highest-priority `chore` → go to **Step 3 (Build → Review)**. Never stop early while ready chores remain.
   - **Done condition:** Only when all four queues (`bug`, `needs-review`, `task`, `chore`) are empty, **exit the loop** and go to **Step 6 (Final Report)**.

3. **Dirty-tree check & Build:**
   - Check `Repo:` via `bd show <id>`. If `<repo>` is already cloned locally, run `git -C <repo> status --short`. If dirty, **STOP immediately** and ask the user how to handle uncommitted changes.
   - Delegate `<id>` to **`builder`** (ephemeral).
   - **Circuit-breaker & out-of-scope `BLOCKED` runbook:**
     - If `builder` reports `BLOCKED` due to an out-of-scope defect/prerequisite in untouched code: push the WIP `bead/<id>` branch, file an atomic P0 `bug` bead under the parent epic with `Base branch: bead/<id>`, wire `bd dep add <id> <bug-id>`, remove `in-progress` from `<id>`, and continue to the next cycle (the P0 bug will run first).
     - For any other `BLOCKED` (2-strike failure, missing tooling, unresolvable ambiguity), **STOP immediately** and go to Step 6.
   - **Verify handoff (use exact label/JSON commands only):** Run `bd label list <id>` (or `bd show <id> --json`)—never splice `head`/`tail` across multiple `bd` outputs. If `needs-review` is missing or `in-progress` is still present, **STOP immediately** with `BUILDER PROTOCOL VIOLATION` and go to Step 6.

4. **Review:**
   - Delegate `<id>` to **`reviewer`** (ephemeral, fresh context).
   - **Circuit-breaker:** If the **same** bead ID has already failed review twice in this `/run-loop` run, **STOP immediately** to prevent an infinite rework loop and go to Step 6.

5. **Sync & continue:**
   - If `forgejo-sync` is installed, run `forgejo-sync push` so Forgejo's Issues tab updates after each cycle.
   - Record a 1-line summary of this cycle (`cycle #`, `bead ID`, `outcome`) and proceed to the next iteration.

6. **Final Report:**
   - Print a concise table/list of every cycle completed and why the loop stopped (`Queue drained`, `Max cycles reached`, `BLOCKED`, or `Circuit-breaker`).
   - Run `bd list --label needs-hitl` and print a prominent **`ACTION NEEDED (HITL)`** section with exact manual test instructions for any waiting HITL beads (reminding the user of `/hitl <id> pass|fail`).
   - Also run `bd list --label hitl-required --status open` and list upcoming HITL beads (ID, ready/blocked, where the steps live) under **`ACTION NEEDED (HITL)`** even if none are labeled `needs-hitl` yet (and flag any other open bead whose `Manual test (HITL):` is not `none`/`n/a`).
   - Run `bd status` to show overall remaining open/blocked/closed counts.
