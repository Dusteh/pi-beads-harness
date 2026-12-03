# Global Agent Instructions

## Context & Output Limits
- Check your configured context window and output token limits in `~/.pi/agent/models.json` before generating large responses or file edits, and do not exceed them—hitting the limit truncates the response and leads to data loss.
- Never `cat` whole large files into context; inspect structure with `rg -n` and read only the needed line ranges with `read`.

## Beads (`bd`) Loop (Label-Driven State Machine)
- **State labels (status stays `open` until `bd close`):**
  - Ready to build: `open` with no phase label (`bd ready --exclude-type=epic --exclude-label=in-progress,needs-review,needs-hitl,needs-plan,needs-decompose`)
  - Intake awaiting planning: label `needs-plan` (`bd list --label needs-plan`; decomposed via `/plan-loop`)
  - Oversized / timed-out awaiting split: label `needs-decompose` (`bd list --label needs-decompose`; split by `planner` via `/decompose-bead`, children tagged `decomposed-once`)
  - Actively building: label `in-progress` (`bd list --label in-progress`)
  - Ready for review / re-review: label `needs-review` (`bd ready --label needs-review` — auto-hides while blocked by P0 bugs, auto-surfaces once blockers close)
  - Waiting for manual test: label `needs-hitl` (`bd list --label needs-hitl`)
- **No bead, no edits:** Do not edit code unless you have claimed a bead with `bd label add <id> in-progress` (or the user explicitly says to skip `bd`).
- **Strict 1 bead per session:** Work or review **one** bead, then stop.
- **Stay in scope:** Read and modify **only** the `Target files` listed in the bead. Leave unrelated files and refactors out.
- **2-strike rule:** If an `edit` or verification command fails twice on the same problem, **STOP**. Do not thrash or fall back to `sed -i`. Log what failed with `bd comment <id> "BLOCKED: ..."` and hand back to the user.
- **Strict exit code 0:** A `Verify` command only passes when it exits with code `0` (zero errors and zero warnings).
- **Branch-per-bead git workflow:**
  - Never commit unreviewed work directly to `base`.
  - Every bead works on its own branch `bead/<id>` in `<repo>`:
    - Regular task: branch off `base` (`git -C <repo> checkout -B bead/<id> base`).
    - Sub-task / P0 `bug` blocking another open bead `<blocked-id>`: branch off `bead/<blocked-id>` (`git -C <repo> checkout -B bead/<id> bead/<blocked-id>`).
  - `builder` commits its verified changes to `bead/<id>` before tagging `needs-review` (leaving the working tree clean) and records `branch=bead/<id> parent=<parent-branch>` in its `READY FOR REVIEW` comment.
  - `reviewer` checks out `bead/<id>`, reviews `git -C <repo> diff <parent-branch>...HEAD`, and only merges `bead/<id>` → `<parent-branch>` (and deletes `bead/<id>`) on `PASS` (or `/hitl pass` after manual testing).
- **Never self-close implementation beads:** When your implementation passes `Verify` and is committed on `bead/<id>`, swap `in-progress` → `needs-review` via `bd comment <id> "READY FOR REVIEW: branch=bead/<id> parent=<parent-branch> | <summary>" && bd label remove <id> in-progress && bd label add <id> needs-review`, then **stop**. Only a separate review pass (or human via `/hitl`) merges and runs `bd close <id>`.

## Tool Preferences & Verification
- Prefer Pi's built-in `read`, `edit`, and `write` (and `grep`/`find`/`ls` when enabled) over `bash` (`cat`, `sed`, `awk`, `echo >`).
- On existing files, always use targeted `edit` calls—never rewrite an entire file with `write`.
- When using `bash`, prefer `rg` over `grep -r`, `fd` over `find`, `ast-grep` for structural searches, and `jq`/`yq` for JSON/YAML.
- Verify edits with the relevant linter/test (`luacheck` for Lua, `ruff check` for Python, `shellcheck` for shell scripts, plus project tests).
- Always run PZ Lua tests with `lua5.1`, never `lua` (Homebrew `lua` is Lua 5.5 and lacks `unpack`).
