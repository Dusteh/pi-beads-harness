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
- **Strict exit code 0 & no cached test skips:** A `Verify` command only passes when it exits with code `0` (zero errors and zero warnings) AND actually executes the tests—for cached build tools (e.g. Gradle, Bazel, Turbo), always include flags that force test execution (such as `gradle test --rerun-tasks` or `cleanTest test`).
- **Branch-per-epic & branch-per-bead git workflow:**
  - Never commit unreviewed work directly to `base` or `epic/*`.
  - All child beads of an epic `<epic-id>` accumulate on a dedicated epic branch `epic/<epic-id>` (auto-created from `base` when the first bead starts and kept up-to-date by merging `base` into `epic/<epic-id>` before building, merging, and hygiene).
  - Every bead works on its own branch `bead/<id>` in `<repo>`:
    - Regular epic task: branch off `epic/<epic-id>` (standalone non-epic tasks fall back to `base`).
    - Sub-task / P0 `bug` blocking another open bead `<blocked-id>`: branch off `bead/<blocked-id>`.
  - `builder` commits its verified changes to `bead/<id>` before tagging `needs-review` (leaving the working tree clean) and records `branch=bead/<id> parent=<parent-branch>` in its `READY FOR REVIEW` comment.
  - `reviewer` is a fast, diff-only merge gate: it checks out `bead/<id>`, runs `Verify` FIRST (strict exit code `0`), checks goal coverage, test integrity, scope, and runtime correctness on `git -C <repo> diff <parent-branch>...HEAD`, and only merges `bead/<id>` → `<parent-branch>` (and deletes `bead/<id>`) on `PASS` (or `/hitl pass`).
  - **Epic-level code hygiene (read-only feedback gate):** Defer style, naming, deduplication, and refactoring to the read-only `hygiene` specialist (`/hygiene-epic <epic-id>`) once all child beads of an epic are closed—it merges the root branch into `epic/<epic-id>`, runs the full test & lint suite (exit `0`), files atomic follow-up `chore`/`bug` tickets (labeled `needs-plan` for larger refactors) for any findings rather than editing code directly, and opens the consolidated Forgejo PR (`epic/<epic-id>` → root branch) once clean.
- **Favor immutability (`builder`):** Prefer pure functions, immutable data, and returning new values/copies over mutating inputs, shared state, or globals in place; restrict mutation to explicit, narrow boundaries when required.
- **Strict TDD (`builder`):** For every code or bug-fix bead (not pure docs/config), write/update a failing unit test first (Red), implement the minimal fix until `bead-verify <id>` exits `0` (Green), and document the tests + expected pass/fail criteria in `bead-build submit --tests`. `reviewer` auto-FAILs executable code diffs with zero test additions/updates.
- **Actionable HITL tests & zero manual fixture authoring (MANDATORY):** Any bead requiring manual verification (`Manual test (HITL)`) MUST provide clear, accurate, step-by-step instructions (exact startup/run commands, inputs/URLs, actions, and unambiguous PASS vs FAIL criteria) OR a dedicated testing utility/script—**AND must NEVER ask the human to construct test data, sample files, spreadsheets, or mock payloads by hand** (eliminating human-induced test errors for non-technical testers). Whenever a HITL test requires input files (e.g. `.xlsx`, `.csv`, `.json`, images, configs), `planner`/`builder` MUST generate and commit the ready-to-use fixture(s) and `reviewer` MUST attach them directly to the Forgejo issue via `bead-review hitl ... --attach <file>` (or `forgejo-sync attach --bead <id> <file>`). In-game HITL validation tests/harnesses MUST NOT auto-run on world entry or in the default execution space; they MUST only run when initiated by an explicit function call.
- **Never self-close implementation beads:** When your implementation passes `Verify` and is committed on `bead/<id>`, swap `in-progress` → `needs-review` via `bd comment <id> "READY FOR REVIEW: branch=bead/<id> parent=<parent-branch> | <summary>" && bd label remove <id> in-progress && bd label add <id> needs-review`, then **stop**. Only a separate review pass (or human via `/hitl`) merges and runs `bd close <id>`.

## Tool Preferences, Repo Contract & Verification
- Prefer Pi's built-in `read`, `edit`, and `write` (and `grep`/`find`/`ls` when enabled) over `bash` (`cat`, `sed`, `awk`, `echo >`).
- On existing files, always use targeted `edit` calls—never rewrite an entire file with `write`.
- When using `bash`, prefer `rg` over `grep -r`, `fd` over `find`, `ast-grep` for structural searches, and `jq`/`yq` for JSON/YAML.
- **Project-agnostic repo contract:** Follow stack-specific rules declared in the target repo's `AGENTS.md` (if present). Target repos declare CLI/runtime tooling via `mise.toml` (auto-installed by `entrypoint.sh` into a persistent cache), LSPs via `.pi-lsp.json`, and optional per-project LLM overrides via `.pi-harness.json`.
- **Harness feedback repo (`$HARNESS_REPO`):** Any ticket filed for harness/process/tooling improvements (`pi-agent/`, `tools/bead-*`, `tools/forgejo_sync.py`, `run-loop.sh`, `Dockerfile.agent`) MUST use `Repo: <$HARNESS_REPO>` (defaults to `<GIT_ORG>/pi-beads-harness`, i.e. `llm_org/pi-beads-harness`) and label `needs-plan` so `forgejo-sync` pushes it to the harness's own Forgejo repo—never use a free-text `Repo:` string or file harness issues against a target project repo.
- **Secret hygiene (MANDATORY):** Never print raw environment variables or secret files (`env`, `printenv`, `export -p`, `set`, `cat .env`, `cat ~/.git-credentials`). To check if a variable is set, use only a boolean check (e.g. `test -n "${VAR:-}" && echo set || echo unset`).
- **Missing tooling:** Never try to install OS packages (`apt`, `brew`, etc.) mid-task. If a required CLI/runtime is missing (`command not found`), stop immediately and report `BLOCKED: MISSING TOOLING (<tool>) — add to repo mise.toml or agent image`.
- Verify edits with the bead's `Verify` command (and full test/lint suite prior to final merge).
