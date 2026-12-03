---
description: "Run one sequential cycle: pre-flight checks, surface HITL, re-review unblocked needs-review, or build -> review one ready bead"
argument-hint: "[bead-id]"
---
Coordinate **one** sequential cycle using your subagents. Run subagents **one at a time** (never in parallel—the local GPU runs `--parallel 1`). **Do not `read` project source or test files in this coordinator session**—leave file inspection to `builder` and `reviewer`.

0. **Pre-flight state & HITL check (MANDATORY):**
   - Run `bd list --label needs-hitl` and `bd list --label in-progress`.
   - **Surface HITL:** If any bead is labeled `needs-hitl`, print a prominent `ACTION NEEDED (HITL)` banner listing its ID and latest `READY FOR MANUAL TEST` comment (`bd comments <id>`), and remind the user they can resolve it with `/hitl <id> pass` or `/hitl <id> fail <reason>`. (Do not re-dispatch `needs-hitl` beads to `builder` or `reviewer`.)
   - **Orphaned `in-progress` check:** If any bead is labeled `in-progress`, **STOP immediately** and ask the user whether to swap it to `needs-review`, resume building it, or remove `in-progress` to return it to ready.

1. **Check for unblocked reviews / re-reviews FIRST (if no bead ID was passed):**
   - If `${1:-}` is empty, run `bd ready --label needs-review` (this automatically returns ONLY unblocked `needs-review` beads whose P0 defect blockers are all closed).
   - **If `bd ready --label needs-review` returns a bead:**
     - Skip `builder` and delegate the highest-priority one directly to the **`reviewer`** subagent (ephemeral, fresh context).
     - Jump to step 4.

2. **Dirty-tree check & Build (when no unblocked `needs-review` bead is waiting, or when a specific bead ID was passed):**
   - Pick the target bead ID (`${1:-from bd ready --exclude-type=epic --exclude-label=in-progress,needs-review,needs-hitl,needs-plan}`) and check its `Repo:` via `bd show <id>`.
   - Run `git -C <repo> status --short`. If `<repo>` has uncommitted changes, **STOP** and ask the user whether to commit, stash, or revert them before branching `bead/<id>`.
   - Delegate to the **`builder`** subagent (ephemeral) with the exact bead ID (it will branch `bead/<id>` off `base` or `bead/<blocked-id>`, commit its verified changes, and swap `in-progress` → `needs-review`).
   - If `builder` reports `BLOCKED`, stop immediately and report the blocker to the user.
   - Verify handoff via `bd label list <id>` AND `git -C <repo> status --short`: if `needs-review` is missing, `in-progress` is still present, or the working tree is dirty, stop and report a `BUILDER PROTOCOL VIOLATION` to the user (do not call `reviewer`).

3. **Review:**
   - Once `bd label list <id>` confirms `needs-review`, delegate that exact bead ID to the **`reviewer`** subagent (ephemeral, fresh context).

4. **Sync, report & stop:**
   - If `forgejo-sync` is installed, run `forgejo-sync push` so Forgejo's Issues tab reflects the updated statuses/labels.
   - Report the final outcome (`REVIEW PASSED & CLOSED`, `READY FOR MANUAL TEST (HITL)`, or `REVIEW FAILED + P0 defect IDs`).
   - Run `bd list --label needs-hitl`, `bd ready --label needs-review`, and `bd ready --exclude-type=epic --exclude-label=in-progress,needs-review,needs-hitl,needs-plan` to show the full queue (with any `needs-hitl` items highlighted for the user), then **stop** for human review.
