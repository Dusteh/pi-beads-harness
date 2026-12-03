---
description: Claim, implement, verify, and submit a single bd bead (bug or task) for review
argument-hint: "[bead-id]"
---
Implement **one** bead using the `bd` workflow and submit it for review. Do not close the bead yourself and do not claim a second bead.

1. **Select, claim, & sync (MANDATORY first tool call):**
   - If a bead ID was provided (`${1:-}`), run `bd show ${1:-} && bd comments ${1:-} && bd label add ${1:-} in-progress && (command -v forgejo-sync >/dev/null 2>&1 && forgejo-sync push || true)`.
   - Otherwise, run `bd ready --exclude-type=epic --exclude-label=in-progress,needs-review,needs-hitl,needs-plan,needs-decompose`, pick the highest-priority ready bead (P0 `bug` beads first), and run `bd show <id> && bd comments <id> && bd label add <id> in-progress && (command -v forgejo-sync >/dev/null 2>&1 && forgejo-sync push || true)`.
2. **Create/checkout working branch `bead/<id>`:**
   - If `<id>` blocks an open bead `<blocked-id>` (check `BLOCKS` in `bd show <id>` or `Base branch:`), `<parent-branch>` is `bead/<blocked-id>`; otherwise `base`.
   - Run `git -C <repo> checkout -B bead/<id> <parent-branch>` (never commit unreviewed work directly to `base`).
3. **Read minimally & implement in scope:**
   - Make only the changes described under `Goal`. Respect `Out of scope`.
   - Use targeted `edit` calls on existing files (never rewrite a whole existing file with `write`, and do not use `sed -i`).
   - Skip redundant environment probes (`--version`, `cat -A`, `ls -l`); rely on `read`, the target repo's `AGENTS.md` (if present), and the bead's `Verify` command.
4. **Verify (strict exit code 0; 2-strike rule):**
   - Run the bead's `Verify` command, then `git -C <repo> status --short` (and `git -C <repo> diff --stat`, with no extra path argument).
   - The `Verify` command must exit `0` (zero errors and zero warnings).
   - If a required CLI/runtime is missing (`command not found`), **STOP**, record `bd comment <id> "BLOCKED: MISSING TOOLING (<tool>) — add to repo mise.toml or agent image"`, and report back.
   - If an edit or verify step fails twice on the same issue, **STOP**, record what failed with `bd comment <id> "BLOCKED: <reason>"`, and report back.
5. **Commit to `bead/<id>` & submit for review via `bash` (MANDATORY):**
   - Stage only `Target files`, commit on `bead/<id>`, and confirm clean working tree:
     - `git -C <repo> add <target-files-relative-to-repo> && git -C <repo> commit -m "<id>: <short summary>" && git -C <repo> status --short`
   - Once committed cleanly, run (including the commit SHA so Forgejo links the issue to the commit):
     - `sha="$(git -C <repo> rev-parse --short HEAD)" && bd comment <id> "READY FOR REVIEW: branch=bead/<id> parent=<parent-branch> commit=${sha} | <1-2 sentence summary>" && bd label remove <id> in-progress && bd label add <id> needs-review`
   - Summarize what changed and **stop** so a separate reviewer (or human) can review and close the bead.
