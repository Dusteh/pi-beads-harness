---
description: Claim, implement, verify, and submit a single bd bead (bug or task) for review
argument-hint: "[bead-id]"
---
Implement **one** bead using the `bd` workflow and submit it for review. Do not close the bead yourself and do not claim a second bead.

1. **Select, claim, & sync (MANDATORY first tool call):**
   - If a bead ID was provided (`${1:-}`), run `bd show ${1:-} && bd comments ${1:-} && bd label add ${1:-} in-progress && (if command -v forgejo-sync >/dev/null 2>&1; then forgejo-sync sync; fi)`.
   - Otherwise, run `bd ready --exclude-type=epic --exclude-label=in-progress,needs-review,needs-hitl,needs-plan,needs-decompose`, pick the highest-priority ready bead (P0 `bug` beads first), and run `bd show <id> && bd comments <id> && bd label add <id> in-progress && (if command -v forgejo-sync >/dev/null 2>&1; then forgejo-sync sync; fi)`.
2. **Create/checkout working branch `bead/<id>`:**
   - Run `bead-build start <id>` (which automatically creates/syncs `epic/<epic-id>` from `base` for epic beads, or uses `bead/<blocked-id>` for blocking P0 bugs, and checks out `bead/<id>`). Never commit unreviewed work directly to `base` or `epic/*`.
3. **TDD: Red (failing test first) → Green (minimal implementation in scope):**
   - For any code or bug-fix bead (not pure docs/config), write or update a focused unit test covering expected pass & fail criteria **first** (preferring a small per-feature test file `<400` lines when supported) and run `bead-verify <id>` to confirm it fails for the right reason (Red).
   - Make only the changes described under `Goal`. Respect `Out of scope`.
   - **Favor immutability & avoid state mutation:** Prefer pure functions, immutable data, and returning new values/copies over mutating inputs, shared state, or globals in place.
   - Use targeted `edit` calls on existing files (never rewrite a whole existing file with `write`, and do not use `sed -i`).
   - Skip redundant environment probes (`--version`, `cat -A`, `ls -l`); rely on `read`, the target repo's `AGENTS.md` (if present), and `bead-verify <id>`.
4. **Verify Green (strict exit code 0; 2-strike rule):**
   - Run `bead-verify <id>`, then `git -C <repo> status --short` (and `git -C <repo> diff --stat`, with no extra path argument).
   - The `Verify` command must exit `0` (zero errors and zero warnings).
   - If a required CLI/runtime is missing (`command not found`), **STOP**, record `bd comment <id> "BLOCKED: MISSING TOOLING (<tool>) — add to repo mise.toml or agent image"`, and report back.
   - If an edit or verify step fails twice on the same issue, **STOP**, record what failed with `bd comment <id> "BLOCKED: <reason>"`, and report back.
5. **Commit to `bead/<id>` & submit for review via `bash` (MANDATORY):**
   - Run `bead-build submit` (which stages `Target files`, commits, pushes `bead/<id>`, records `commit=<sha>`, posts your implementation summary + tests & pass/fail criteria as a comment, swaps `in-progress` → `needs-review`, and syncs Forgejo):
     - `bead-build submit <id> <repo> <parent-branch> "<what was implemented and why>" --tests "<tests added/updated + expected pass & fail criteria, or 'Existing suite only (<verify result>)'>" -- <target-files-relative-to-repo>`
   - Summarize what changed and **stop** so a separate reviewer (or human) can review and close the bead.
