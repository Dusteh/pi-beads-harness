---
description: "Run one sequential cycle: pre-flight checks, surface HITL, re-review unblocked needs-review, or build -> review one ready bead"
argument-hint: "[bead-id]"
---
Coordinate **one** sequential cycle using your subagents. Run subagents **one at a time** (never in parallel—the local GPU runs `--parallel 1`). **Do not `read` project source or test files in this coordinator session**—leave file inspection to `builder` and `reviewer`. **Never pass a `session` parameter when calling `builder` or `reviewer`** (omitting `session` guarantees a strictly fresh, ephemeral context every call). **Never retry a failed or errored `subagent` call in the same cycle**—if `builder` or `reviewer` fails or returns empty/error, stop immediately and output `BLOCKED: <agent> failed on <id>` so the outer loop handles recovery in a fresh container.

0. **Pre-flight state & HITL check (MANDATORY):**
   - Run `bd list --label needs-hitl` and `bd list --label in-progress`.
   - **Surface HITL:** If any bead is labeled `needs-hitl`, print a prominent `ACTION NEEDED (HITL)` banner listing its ID and latest `READY FOR MANUAL TEST` comment (`bd comments <id>`), and remind the user they can resolve it with `/hitl <id> pass` or `/hitl <id> fail <reason>`. (Do not re-dispatch `needs-hitl` beads to `builder` or `reviewer`.)
   - **Orphaned `in-progress` check:** If any bead is labeled `in-progress`, **STOP immediately** and ask the user whether to swap it to `needs-review`, resume building it, or remove `in-progress` to return it to ready.

1. **P0 / Bug-fix Gate FIRST (if no bead ID was passed):**
   - If `${1:-}` is empty, run `bd ready --type bug --exclude-label=in-progress,needs-review,needs-hitl,needs-plan,needs-decompose`.
   - **If any ready `bug` bead exists:** Always fix open bugs BEFORE re-reviewing parent tasks—set target bead ID to the highest-priority ready `bug` and go straight to Step 3 (Build → Review).

2. **Check for unblocked reviews / re-reviews (only when no ready unbuilt `bug` exists, and no bead ID was passed):**
   - Run `bd ready --label needs-review`.
   - **If `bd ready --label needs-review` returns a bead `<id>`:**
     - Sanity-check `bd comments <id>`: a bead is only reviewable if `builder` actually submitted it (or it is a previously reviewed parent task whose P0 blockers are now closed). If a newly filed `bug` bead was mistakenly labeled `needs-review` with no `READY FOR REVIEW:` comment, run `bd label remove <id> needs-review` and treat it as a ready bug in Step 3 instead.
     - Otherwise, skip `builder` and delegate `<id>` directly to the **`reviewer`** subagent (ephemeral, fresh context), then jump to Step 5.

3. **Dirty-tree check & Build (for the selected `bug` from Step 1, explicit bead ID, or next ready `task`):**
   - Pick the target bead ID (`${1:-from Step 1 or bd ready --type task --exclude-label=in-progress,needs-review,needs-hitl,needs-plan,needs-decompose}`) and check its `Repo:` via `bd show <id>`.
   - If `<repo>` is already cloned locally, run `git -C <repo> status --short`. If it has uncommitted changes, **STOP** and ask the user whether to commit, stash, or revert them before branching `bead/<id>`.
   - Delegate to the **`builder`** subagent (ephemeral) with the exact bead ID (it will clone/fetch if needed, branch `bead/<id>` off `base` or `bead/<blocked-id>`, commit + push its verified changes, and swap `in-progress` → `needs-review`).
   - If `builder` reports `BLOCKED`, stop immediately and report the blocker to the user.
   - Verify handoff via `bd label list <id>`: if `needs-review` is missing or `in-progress` is still present, stop and report a `BUILDER PROTOCOL VIOLATION` to the user (do not call `reviewer`).

4. **Review:**
   - Once `bd label list <id>` confirms `needs-review`, delegate that exact bead ID to the **`reviewer`** subagent (ephemeral, fresh context).

5. **Sync, report & stop:**
   - If `forgejo-sync` is installed, run `forgejo-sync push` so Forgejo's Issues tab reflects the updated statuses/labels.
   - Report the final outcome (`REVIEW PASSED & CLOSED`, `READY FOR MANUAL TEST (HITL)`, or `REVIEW FAILED + P0 defect IDs`).
   - Run `bd list --label needs-hitl`, `bd ready --type bug --exclude-label=in-progress,needs-review,needs-hitl,needs-plan,needs-decompose`, `bd ready --label needs-review`, and `bd ready --type task --exclude-label=in-progress,needs-review,needs-hitl,needs-plan,needs-decompose` to show the full queue, then **stop** for human review.
