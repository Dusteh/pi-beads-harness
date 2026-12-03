# Global Agent Instructions

## Context, File-Size & Output Limits
- Check your configured context window and output token limits in `~/.pi/agent/models.json` before generating large responses or file edits, and do not exceed them—hitting the limit truncates the response and leads to data loss.
- Never `cat` or `read` whole large files (>400 lines) into context; inspect structure with `rg -n` and read only the needed line ranges with `read` (`offset`/`limit`).
- **Keep files small & modular (~400–500 line soft ceiling):** Prefer creating a focused per-module/per-feature file (especially for tests: e.g. `tests/test_<feature>.*` wired into the test runner) rather than appending to a monolithic file. Do not refactor unrelated legacy monoliths mid-feature; flag them for a dedicated split bead instead.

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
  - `reviewer` is a fast, diff-only merge gate: it checks out `bead/<id>`, runs `Verify` FIRST (strict exit code `0`), checks goal coverage, test integrity, scope, and runtime correctness on `git -C <repo> diff <parent-branch>...HEAD`, and only merges `bead/<id>` → `<parent-branch>` (and deletes `bead/<id>`) on `PASS` (or `/hitl pass`).
  - **Epic-level code hygiene:** Defer style, naming, deduplication, and refactoring to the `hygiene` specialist (`/hygiene-epic <epic-id>`) once all child beads of an epic are closed, with a mandatory full test & lint pass (exit `0`) prior to final merge.
- **Never self-close implementation beads:** When your implementation passes `Verify` and is committed on `bead/<id>`, swap `in-progress` → `needs-review` via `bd comment <id> "READY FOR REVIEW: branch=bead/<id> parent=<parent-branch> | <summary>" && bd label remove <id> in-progress && bd label add <id> needs-review`, then **stop**. Only a separate review pass (or human via `/hitl`) merges and runs `bd close <id>`.

## Tool Preferences, Repo Contract & Verification
- Prefer Pi's built-in `read`, `edit`, and `write` (and `grep`/`find`/`ls` when enabled) over `bash` (`cat`, `sed`, `awk`, `echo >`).
- On existing files, always use targeted `edit` calls—never rewrite an entire file with `write`.
- When using `bash`, prefer `rg` over `grep -r`, `fd` over `find`, `ast-grep` for structural searches, and `jq`/`yq` for JSON/YAML.
- **Project-agnostic repo contract:** Follow stack-specific rules declared in the target repo's `AGENTS.md` (if present). Target repos declare CLI/runtime tooling via `mise.toml` (auto-installed by `entrypoint.sh` into a persistent cache) and LSPs via `.pi-lsp.json`.
- **Missing tooling:** Never try to install OS packages (`apt`, `brew`, etc.) mid-task. If a required CLI/runtime is missing (`command not found`), stop immediately and report `BLOCKED: MISSING TOOLING (<tool>) — add to repo mise.toml or agent image`.
- Verify edits with the bead's `Verify` command (and full test/lint suite prior to final merge).
