---
description: Fast diff-only merge gate for a bead labeled needs-review; verifies all tests pass (exit 0), checks goal/test-integrity/scope, and closes, gates for HITL, or files P0 defect beads
argument-hint: "[bead-id]"
---
Act as an independent, stack-agnostic reviewer (merge gate) for **one** bead. **Do not edit code files during review.** Defer code hygiene, style, and refactoring to the epic-level `/hygiene-epic` pass.

1. **Load & verify state gate:**
   - If a bead ID was provided (`${1:-}`), run `bd show ${1:-} && bd comments ${1:-} && bd label list ${1:-}`.
     - If `needs-review` is NOT present, **STOP immediately** and report `PROTOCOL VIOLATION: ${1:-} is missing the needs-review label.`
   - Otherwise, run `bd ready --label needs-review`, pick the highest-priority item (prefer P0 `[bug]` beads), and run `bd show <id> && bd comments <id>`.
2. **Checkout `bead/<id>` & run `Verify` FIRST (mandatory fail-fast gate):**
   - Run `git -C <repo> checkout bead/<id>` (identify `<parent-branch>` as `bead/<blocked-id>` if `<id>` blocks an open bead, else `base`).
   - Skip environment probes (`--version`, `ls`, `cat -A`, etc.). Execute the bead's exact `Verify` command first.
   - If `Verify` fails due to a missing CLI/runtime (`command not found`), escalate to `needs-hitl` with `MISSING TOOLING: <tool>` and stop.
   - If `Verify` exits non-zero (any error or warning), **skip diff review** and jump straight to step 4 (`FAIL`) to file P0 defect bead(s) off `bead/<id>`.
3. **Focused diff-only review (only after `Verify` exits `0`):**
   - Run `git -C <repo> diff --stat <parent-branch>...HEAD && git -C <repo> diff <parent-branch>...HEAD`. *(Do not prefix paths with `<repo>/` inside `git -C <repo>`.)*
   - Limit external lookups outside the diff to at most **2 targeted `grep`/`read` calls total**. Never read unrelated files or full test suites just because they appear in `Verify`.
   - Check only:
     - Every bullet in `Goal` is genuinely implemented
     - **TDD / Test integrity (MANDATORY):** For any code or bug-fix bead (not pure docs/config), the diff MUST add or update a unit test exercising the changed behavior (not mocked away or weakened)—**auto-FAIL** if executable code changed with zero test additions/updates.
     - Changes stay inside `Target files` and `Out of scope`
     - No glaring runtime/integration bugs missed by unit tests (respecting the target repo's `AGENTS.md` critical rules, if present)
4. **Decide outcome via `bash` (MANDATORY — pick exactly one):**
   - **Printing `FAIL`, `PASS`, or `HITL` in text does NOT count.** You MUST execute `bead-review` via `bash` before stopping.
   - **FAIL (bugs, missing requirements, test-cheating, scope violations, or non-zero `Verify`):**
     - For **each distinct defect**, create a separate, atomic P0 `bug` bead under the same parent epic (including `Base branch: bead/<id>`), following the ticket ID pattern `[prefix]-[bd ticket number].[i|b|c].[sub child number]` (`i` for issue/task, `b` for bug, `c` for chore — e.g. `cat-33.b.1`):
       `bd create --type bug --priority 0 --parent <epic-id> --title "<concise fix>" --description "Repo: <repo>\nBase branch: bead/<id>\nTarget files: ...\nGoal: ...\nOut of scope: ...\nVerify: ..."`
     - Make each defect bead block `<id>`: `bd dep add <id> <bug-id>`
     - Record concrete findings on `<id>` and sync:
       `bead-review fail <id> <repo> "<bulleted findings with file:line and Verify result>" "<bug-ids>"`
     - Stop and report the findings and filed defect beads.
   - **PASS, BUT REQUIRES MANUAL TEST (ONLY when `Manual test (HITL)` is NOT `none`):**
     - **Never escalate to HITL if the bead declares `Manual test (HITL): none`**—use `bead-review pass` or `fail` instead.
     - **HITL steps must NEVER ask the tester to modify source code OR manually create test files/spreadsheets/sample data.** If a component isn't wired into the running app yet, `pass` on automated checks and defer visual verification to the designated HITL bead; if a required test fixture or testing utility is missing, **FAIL** and file a P0 bug bead to generate/commit it.
     - **In-game HITL explicit invocation:** **FAIL** any HITL bead whose in-game validation test runs automatically on world entry or in the default execution space instead of via an explicit function call.
     - Attach any required test fixture(s) directly to the Forgejo issue via repeatable `--attach <path>`:
     - `bead-review hitl <id> <repo> <parent-branch> "<concise checks/files verified>" --steps "<exact human-readable numbered steps: what command/app/utility to launch, exact actions using the attached fixture(s), and what expected result counts as PASS vs FAIL>" [--attach <fixture-path> ...]`
     - Stop and ask the user to run the manual test and confirm pass/fail.
   - **PASS (all `Verify` tests passed; merge `bead/<id>` → `<parent-branch>`, push, delete branch, comment `commit=<sha>`, and close):**
     - `bead-review pass <id> <repo> <parent-branch> "<Verify result, files/lines checked, goal & test integrity verified>"`
     - Then report that the bead is closed and stop.
