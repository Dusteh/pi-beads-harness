---
description: "Continuously run deterministic sequential build -> review cycles via bead-orch until no workable beads remain (with safety circuit-breakers)"
argument-hint: "[max-cycles=10] [--epic <epic-id>] [--repo <owner/repo>]"
---
Run sequential build → review cycles continuously using the deterministic **`bead-orch`** control-plane CLI until the queue drains or a safety circuit-breaker trips.

**Hard orchestrator rules (non-negotiable):**
- Run subagents **one at a time** (never in parallel) and **never batch dependent steps** (`bead-orch next` → `subagent` → `bead-orch post-*`) into one turn.
- **Never** `read` project source/test files, **never** run raw `git add`/`git commit` in project repos, and **never** manually replicate a failing harness CLI (`bead-orch`, `bead-hitl`, `bead-build`, `bead-review`) by hand—if a harness tool fails, **STOP immediately** and report the exact error.
- **Never pass a `session` parameter** when calling `builder`, `reviewer`, or `hygiene` (omitting `session` guarantees a fresh ephemeral context every call).

Arguments: `$@` (optional numeric `max-cycles`, default `10`; optional `--epic <epic-id>` and/or `--repo <owner/repo>` scope flags).

Repeat for `cycle = 1 .. <max-cycles>` (default `10`):

1. **Deterministic pre-flight & next action (SINGLE bash call):**
   - Run `bead-orch next`, forwarding `--epic <epic-id>` and/or `--repo <owner/repo>` whenever provided in `/run-loop` arguments (e.g. `bead-orch next --epic <epic-id> --repo <owner/repo>`).
   - Inspect the returned JSON `action`:
     - **`stop`**: **STOP immediately** and go to **Step 4 (Final Report)** with `reason` (`orphaned_in_progress`, `dirty_worktree`, `queue_drained`, `forgejo_unreachable`, or `error`) and any `orphans` / `dirty_files` / `error` details. If `reason == "forgejo_unreachable"`, stop immediately and alert the user that Forgejo cannot be reached (include the exact `error` output). Do not auto-mutate orphaned `in-progress` beads or dirty worktrees without asking the user.
     - **`build`**: Go to **Step 2 (Build → Review)** with `bead_id` and `prompt`.
     - **`review`**: Go to **Step 3 (Review)** with `bead_id` and `prompt`.
     - **`hygiene`**: Delegate `bead_id` (the completed epic) to **`hygiene`** (ephemeral) using `prompt`, then record the outcome and continue to the next cycle (if hygiene filed chore beads, the next `bead-orch next` will pick them up automatically).

2. **Build phase & deterministic handoff verification:**
   - Delegate to **`builder`** (ephemeral) with the exact `prompt` returned by `bead-orch next`.
   - Run `bead-orch post-build <bead_id>`.
   - Inspect returned JSON `status`:
     - **`ready_for_review`**: Proceed to **Step 3 (Review)** for `<bead_id>`.
     - **`blocked`**, **`protocol_violation`**, or **`forgejo_unreachable`** (`reason == "forgejo_unreachable"`): **STOP immediately** (do NOT commit WIP changes or file ad-hoc blocker beads from the orchestrator) and go to **Step 4 (Final Report)** with `blocked_reason` / `reason` / `error` and any deterministically auto-filed P0 ticket fields (`filed_ticket_id`, `filed_ticket_repo`, `auto_blocked_bead`).

3. **Review phase & deterministic outcome verification:**
   - **Circuit-breaker:** If the **same** `<bead_id>` has already returned `failed_with_defect` twice in this `/run-loop` run, **STOP immediately** and go to **Step 4 (Final Report)**.
   - Delegate to **`reviewer`** (ephemeral) with `Review bead <bead_id> (Repo: <repo>, local dir: <local_dir>) following the reviewer merge-gate workflow (bead-review start -> evaluate 4 criteria -> bead-review pass|hitl|fail).` (or the `prompt` from `bead-orch next` when dispatched directly to review).
   - Run `bead-orch post-review <bead_id>` (this validates the `bd` state transition AND runs scoped `forgejo-sync sync --repo <repo>`).
   - If `reason == "forgejo_unreachable"` or `outcome == "protocol_violation"`, **STOP immediately** and go to **Step 4 (Final Report)** with `reason` / `error` and any auto-filed P0 ticket fields (`filed_ticket_id`, `filed_ticket_repo`, `auto_blocked_bead`).
   - Record a 1-line cycle summary (`cycle #`, `bead_id`, `outcome`) and proceed to the next iteration.

4. **Final Report:**
   - Run `bead-orch report && bd status`.
   - Print a concise table of every cycle completed and the exact stop reason.
   - If stopped on `forgejo_unreachable` (from `next`, `post-build`, `post-review`, or `report`), alert the user immediately that Forgejo cannot be reached, print the exact `error` output, and do not continue until Forgejo connectivity is restored.
   - If stopped on `blocked` or `protocol_violation`, report the deterministically auto-filed P0 ticket (`filed_ticket_id`, `filed_ticket_repo`, `auto_blocked_bead`). **NEVER** ask the human to manually fix a process-created issue—only direct them to plan/approve the filed P0 ticket if it is labeled `needs-plan`.
   - From `bead-orch report`, print a prominent **`ACTION NEEDED (HITL)`** section **ONLY** for `needs_hitl` beads actually labeled `needs-hitl` (with a reviewer-posted HITL comment), printing their actionable steps from the reviewer-posted HITL comment and `/hitl <id> pass|fail`.
   - List any unbuilt/in-queue `upcoming_hitl` (`hitl-required`) beads separately under **`Upcoming (not yet ready for HITL — still in build/review queue)`** (IDs/titles only—without dumping pre-filled steps or suggesting `/hitl`).
