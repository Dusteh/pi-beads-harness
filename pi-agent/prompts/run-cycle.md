---
description: "Run one deterministic single-phase cycle via bead-orch: pre-flight, then EITHER one builder, one reviewer, or one hygiene pass"
argument-hint: "[bead-id]"
---
Coordinate **one single-phase cycle** using **`bead-orch`**. Run **at most ONE subagent (`builder`, `reviewer`, or `hygiene`) per cycle**—never both in the same cycle, and never in parallel.

**Hard orchestrator rules (non-negotiable):**
- **Do not `read` project source or test files** in this coordinator session.
- **Never** run raw `git add`/`git commit` in project repos, and **never** manually replicate a failing harness CLI (`bead-orch`, `bead-hitl`, `bead-build`, `bead-review`) by hand.
- **Never pass a `session` parameter** when calling `builder`, `reviewer`, or `hygiene`.
- **Never retry** a failed or errored `subagent` call in the same cycle—stop immediately and output `BLOCKED: <agent> failed on <id>`.

1. **Deterministic pre-flight & selection (SINGLE bash call):**
   - If `${1:-}` was provided, run `bead-orch next --bead "${1}"`; otherwise run `bead-orch next`.
   - Inspect returned JSON `action`:
     - **`stop`**: Print the exact `reason` (`orphaned_in_progress`, `dirty_worktree`, `queue_drained`, or `error`) plus any `needs_hitl` reminders and **stop**.
     - **`build`**: Go to **Step 2**.
     - **`review`**: Go to **Step 3**.
     - **`hygiene`**: Delegate to **`hygiene`** (ephemeral) with `prompt`, then go to **Step 4**.

2. **Build phase ONLY:**
   - Delegate to **`builder`** (ephemeral) with the exact `prompt` from `bead-orch next`.
   - Run `bead-orch post-build <bead_id>`.
   - If `status` is `blocked` or `protocol_violation`, report the exact reason and **stop**.
   - **Do NOT call `reviewer` in this cycle**—go straight to **Step 4**.

3. **Review phase ONLY:**
   - Delegate to **`reviewer`** (ephemeral) with the exact `prompt` from `bead-orch next`.
   - Run `bead-orch post-review <bead_id>`.
   - If `outcome == "protocol_violation"`, report the violation and **stop**.
   - Go to **Step 4**.

4. **Report & stop:**
   - Run `bead-orch report`.
   - Report the single-phase outcome (`ready_for_review`, `passed`, `needs_hitl`, `failed_with_defect`, or `hygiene`), list any `needs_hitl` / `upcoming_hitl` beads, and **stop**.
