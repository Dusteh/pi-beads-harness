---
description: Run the epic-level code hygiene and full-test pre-merge pass for a completed epic
argument-hint: "<epic-id> [target-branch=main]"
---
Run the epic-level **code hygiene and full-test pre-merge gate** for epic `$1` (target merge branch: `${2:-main}`).

1. Delegate to the **`hygiene`** subagent (ephemeral, fresh context) with:
   - Epic ID: `$1`
   - Target merge branch: `${2:-main}`
2. Confirm the subagent verified that:
   - All child beads under `$1` are `closed`
   - Any hygiene cleanups were strictly behavior-preserving and scoped to files touched by `$1`
   - The **full test suite and linters** exited `0` after the final edit
   - `forgejo-sync pr --epic $1 --head <branch> --base ${2:-main}` opened (or updated) the epic-level Forgejo PR linking `$1` and all child issues
3. Report the hygiene summary, branch (`hygiene/$1` if edits were made, else `base`), full test output, and the **Forgejo PR URL** so the user can review and merge into `${2:-main}` and close `$1`.
