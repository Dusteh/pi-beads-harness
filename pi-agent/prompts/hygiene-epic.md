---
description: Run the read-only epic-level code hygiene audit and full-test pre-merge gate for a completed epic
argument-hint: "<epic-id> [target-root-branch]"
---
Run the **read-only** epic-level **code hygiene audit and full-test pre-merge gate** for epic `$1` (epic branch: `epic/$1`, target root branch: `${2:-auto-detect repo default branch (e.g. base, main, master, core, trunk)}`). **Never edit source files directly**—any hygiene improvements must be filed as `bd` tickets to be planned/worked/reviewed through the normal pipeline.

1. Delegate to the **`hygiene`** subagent (ephemeral, fresh context) with:
   - Epic ID: `$1`
   - Epic branch: `epic/$1`
   - Target root branch: `${2:-auto-detect via origin/HEAD}`
2. Confirm the subagent verified that:
   - All child beads under `$1` are `closed`
   - `origin/<target-root-branch>` was merged into `epic/$1` so the epic branch is up to date
   - The **full test suite and linters** were executed
   - The deterministic quality gate (`bead-quality <repo-dir> origin/<target-root-branch>` — file size, `lizard` complexity, `jscpd` duplication, `ruff`/`shellcheck`) was run
   - **If findings or failures exist:** atomic follow-up `chore`/`bug` beads were filed under `$1` (with `needs-plan` for larger refactors) and synced to Forgejo—with **no direct code edits** and no PR opened yet.
   - **If clean & green (exit `0`):** `forgejo-sync pr --epic $1 --head epic/$1` opened (or updated) the epic-level Forgejo PR linking `$1` and all child issues.
3. Report either:
   - The list of filed hygiene/follow-up beads (ready for `/plan-loop` or `./run-loop.sh`), OR
   - The hygiene pass summary, branch (`epic/$1`), target root branch, full test output, and the **Forgejo PR URL** for human review and merge.
