---
description: Break a goal into a bd epic and small, atomic child beads (no code edits)
argument-hint: "<goal or feature>"
---
Plan the following goal as a `bd` epic with small, dependency-ordered child beads. **Do not edit any code files in this session.**

Goal: $@

0. **Intake pull (deterministic when no goal text was passed):**
   - If Goal is empty or references Forgejo intake issues, run `if command -v forgejo-sync >/dev/null 2>&1; then forgejo-sync sync; fi` (or `forgejo-sync sync --repo <owner/repo>` if a repo slug is known) BEFORE checking `bd list --label needs-plan` so pending Forgejo intake tickets are imported first (fail fast and alert the user if Forgejo is unreachable).

Rules for every child bead:
- **Ticket ID pattern:** Follow `[prefix]-[bd ticket number].[i|b|c].[sub child number]` (`i` for issue/task, `b` for bug, `c` for chore — e.g. `cat-33.i.1`, `cat-33.b.1`, `cat-33.c.1`; parent epic needs no type suffix). Note: `bd create` rejects `--id` and `--parent` together—create with `--id <child-id>` first, then attach via `bd update <child-id> --parent <epic-id>`.
- **Atomic:** Touches 1–2 files and fits comfortably in a single small-context session.
- **Concrete description** using this exact template:
  - `Repo:` `<relative repo path, e.g. style_framework>`
  - `Target files:` `<exact file paths + line/function hints>`
  - `Goal:` `<1-3 crisp bullets>`
  - `Out of scope:` `<explicit boundaries>`
  - `Verify:` `<exact shell command that must exit 0, e.g. project linter && test suite>`
  - `Manual test (HITL):` `<none, or concise HITL acceptance criteria if manual testing is required before closing>`
- **In-game HITL explicit invocation:** In-game HITL validation tests/harnesses MUST NOT auto-run on world entry or in the default execution space; they MUST only run when initiated by an explicit function call. For in-game HITL beads, `Manual test (HITL)` acceptance criteria MUST specify the explicit invocation entry point.
- Wire dependencies with `bd dep add <child> <blocker>` so `bd ready --type task` surfaces only unblocked work in the right order.
- When done, print `bd graph` (or `bd ready --type task`) and stop for review.
