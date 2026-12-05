---
description: "Run one single-phase cycle: pre-flight checks, surface HITL, then run EITHER one builder OR one reviewer (never both in the same cycle)"
argument-hint: "[bead-id]"
---
Coordinate **one single-phase cycle** using your subagents. Run **at most ONE subagent (`builder` OR `reviewer`) per cycle**—never both in the same cycle, and never in parallel (each phase gets its own fresh container and full timeout budget). **Do not `read` project source or test files in this coordinator session**—leave file inspection to `builder` and `reviewer`. **Never pass a `session` parameter when calling `builder` or `reviewer`** (omitting `session` guarantees a strictly fresh, ephemeral context every call). **Never retry a failed or errored `subagent` call in the same cycle**—if `builder` or `reviewer` fails or returns empty/error, stop immediately and output `BLOCKED: <agent> failed on <id>` so the outer loop handles recovery in a fresh container.

0. **Pre-flight state & HITL check (MANDATORY):**
   - Run `bd list --label needs-hitl` and `bd list --label in-progress`.
   - **Surface HITL (non-blocking):** If any bead is labeled `needs-hitl`, note its ID (do NOT re-dispatch `needs-hitl` beads to `builder` or `reviewer`, and do **NOT** stop the cycle here—**immediately continue to Step 1** to work on any ready bugs, reviews, or tasks; include the `ACTION NEEDED (HITL)` reminder in your final Step 5 report).
   - **Orphaned `in-progress` check:** If any bead is labeled `in-progress`, **STOP immediately** and ask the user whether to swap it to `needs-review`, resume building it, or remove `in-progress` to return it to ready.

1. **P0 / Bug-fix Gate FIRST (if no bead ID was passed):**
   - If `${1:-}` is empty, run `bd ready --type bug --exclude-label=in-progress,needs-review,needs-hitl,needs-plan,needs-decompose`.
   - **If any ready `bug` bead exists:** Always fix open bugs BEFORE reviewing parent tasks—set target bead ID to the highest-priority ready `bug` and go straight to Step 3 (Build only, then stop so the next cycle reviews it).

2. **Check for unblocked reviews / re-reviews (only when no ready unbuilt `bug` exists, and no bead ID was passed):**
   - Run `bd ready --label needs-review`.
   - **If `bd ready --label needs-review` returns a bead `<id>`:**
     - Sanity-check `bd comments <id>`: a bead is only reviewable if `builder` actually submitted it (or it is a previously reviewed parent task whose P0 blockers are now closed). If a newly filed `bug` bead was mistakenly labeled `needs-review` with no `READY FOR REVIEW:` comment, run `bd label remove <id> needs-review` and treat it as a ready bug in Step 3 instead.
     - Otherwise, skip `builder` (Step 3) and go straight to Step 4 to delegate `<id>` to **`reviewer`** and verify it mutated `bd`.

3. **Build phase ONLY (for the selected `bug` from Step 1, explicit bead ID, next ready `task`, or fallback `chore`):**
   - Pick the target bead ID in strict order:
     1. Explicit `${1:-}` or the `bug` from Step 1.
     2. Otherwise, highest-priority ready `task`: `bd ready --type task --exclude-label=in-progress,needs-review,needs-hitl,needs-plan,needs-decompose,external,chore`.
     3. **Fallback when nothing else is left (Priority 4 — Chores):** If no ready bugs, reviews, or tasks remain, deterministically pick the highest-priority ready `chore` (either `bd ready --type chore --exclude-label=in-progress,needs-review,needs-hitl,needs-plan,needs-decompose,external` or `bd ready --label chore --exclude-type=epic --exclude-label=in-progress,needs-review,needs-hitl,needs-plan,needs-decompose,external`). Never stop early while ready chores exist.
   - Check its `Repo:` via `bd show <id>`.
   - If `<repo>` is already cloned locally, run `git -C <repo> status --short`. If it has uncommitted changes, **STOP** and ask the user whether to commit, stash, or revert them before branching `bead/<id>`.
   - Delegate to the **`builder`** subagent (ephemeral) with the exact bead ID (it will clone/fetch if needed, branch `bead/<id>` off `base` or `bead/<blocked-id>`, commit + push its verified changes, record the commit SHA, and swap `in-progress` → `needs-review`).
   - If `builder` reports `BLOCKED`, stop immediately and report the blocker to the user.
   - Verify handoff via `bd label list <id>`: if `needs-review` is missing or `in-progress` is still present, stop and report a `BUILDER PROTOCOL VIOLATION` to the user.
   - **Do NOT call `reviewer` in this cycle**—jump straight to Step 5 so the next cycle reviews `<id>` in a fresh container with its own timeout budget.

4. **Review phase ONLY (when dispatched from Step 2):**
   - Confirm `bd label list <id>` includes `needs-review`, then delegate that exact bead ID to the **`reviewer`** subagent (ephemeral, fresh context).
   - **Verify reviewer actually updated `bd` (MANDATORY):** Run `bd show <id> && bd label list <id>` after `reviewer` returns. Valid post-states are:
     - `closed` (`REVIEW PASSED`), OR
     - labeled `needs-hitl` (`READY FOR MANUAL TEST`), OR
     - still `needs-review` AND now blocked by at least one open P0 `bug` bead (`REVIEW FAILED`).
   - If `<id>` is still `open`, still labeled `needs-review`, and has **no** open blocking `bug` bead (meaning `reviewer` only printed a verdict in text without running `bd`), **STOP** and report `PROTOCOL VIOLATION: reviewer did not update bd state for <id>`.

5. **Sync, report & stop:**
   - If `forgejo-sync` is installed, run `forgejo-sync push` so Forgejo's Issues tab reflects the updated statuses/labels and commit links.
   - Report the single-phase outcome (`READY FOR REVIEW`, `REVIEW PASSED & CLOSED`, `READY FOR MANUAL TEST (HITL)`, or `REVIEW FAILED + P0 defect IDs`).
   - Show the current queue (`bd list --label needs-hitl`, upcoming HITL via `bd list --label hitl-required --status open` plus any open bead whose `Manual test (HITL):` is not `none`/`n/a`, ready bugs, `needs-review`, ready tasks, ready chores) and **stop**.
