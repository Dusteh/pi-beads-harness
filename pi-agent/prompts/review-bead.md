---
description: Code-review and test a bead labeled needs-review; close, gate for HITL, or file P0 defect beads
argument-hint: "[bead-id]"
---
Act as an independent reviewer for **one** bead. **Do not edit code files during review.**

1. **Load & verify state gate:**
   - If a bead ID was provided (`${1:-}`), run `bd show ${1:-} && bd comments ${1:-} && bd label list ${1:-}`.
     - If `needs-review` is NOT present, **STOP immediately** and report `PROTOCOL VIOLATION: ${1:-} is missing the needs-review label.`
   - Otherwise, run `bd ready --label needs-review`, pick the highest-priority item (prefer P0 `[bug]` beads), and run `bd show <id> && bd comments <id>`.
2. **Checkout `bead/<id>` & run verification FIRST (fail-fast gate):**
   - Run `git -C <repo> checkout bead/<id>` (identify `<parent-branch>` as `bead/<blocked-id>` if `<id>` blocks an open bead, else `base`).
   - Skip redundant environment probes (`lua5.1 -v`, `cat -A`, etc.). Execute the bead's exact `Verify` command first.
   - If `Verify` exits non-zero (any error or warning), **skip code review** and jump straight to step 4 (`FAIL`) to file P0 defect bead(s) off `bead/<id>`.
3. **Code review (only after `Verify` exits `0`):**
   - Run `git -C <repo> diff --stat <parent-branch>...HEAD` and `git -C <repo> diff <parent-branch>...HEAD`, and `read` **only** the files/lines listed in `Target files`.
   - Never `read` or lint files outside `Target files` (such as `tests/offline.lua`) just because they appear in `Verify`.
   - Check against:
     - Every bullet in the bead's `Goal` and `Out of scope`
     - Repo conventions (`AGENTS.md`: Lua 5.1 compatibility, `return SF`, `pcall` around callbacks, PZ API accuracy, no stray edits)
     - Edge cases, nil guards, and return types
4. **Decide outcome (pick exactly one):**
   - **FAIL (bugs, missing requirements, scope violations, or non-zero `Verify`):**
     - For **each distinct defect**, create a separate, atomic P0 `bug` bead under the same parent epic (including `Base branch: bead/<id>`):
       `bd create --type bug --priority 0 --parent <epic-id> --title "<concise fix>" --description "Repo: <repo>\nBase branch: bead/<id>\nTarget files: ...\nGoal: ...\nOut of scope: ...\nVerify: ..."`
     - Make each defect bead block `<id>`:
       `bd dep add <id> <bug-id>`
     - Keep `<id>` labeled `needs-review` (automatically blocked until all P0 defect beads close) and record your **concrete findings** (`Verify` output, `file:line` defects, and filed P0 IDs) on `<id>`:
       `bd comment <id> "REVIEW FAILED (base branch: bead/<id>): <bulleted findings with file:line and Verify result> | Filed P0 defects: <ids>" && (command -v forgejo-sync >/dev/null 2>&1 && forgejo-sync push || true)`
     - Stop and report the findings and filed defect beads.
   - **PASS, BUT REQUIRES MANUAL / IN-GAME TEST (`Manual test (HITL)` present or UI/in-game behavior changed):**
     - `bd comment <id> "READY FOR MANUAL TEST (HITL): <review findings + exact steps for the user to verify in game>" && bd label remove <id> needs-review && bd label add <id> needs-hitl && (command -v forgejo-sync >/dev/null 2>&1 && forgejo-sync push || true)`
     - Stop and ask the user to run the manual test and confirm pass/fail.
   - **PASS (merge `bead/<id>` → `<parent-branch>`, delete `bead/<id>`, record findings, and close):**
     - Run this single chained command:
       `git -C <repo> checkout <parent-branch> && git -C <repo> merge --no-ff bead/<id> -m "Merge bead/<id> into <parent-branch>" && git -C <repo> branch -d bead/<id> && bd comment <id> "REVIEW PASSED: merged bead/<id> into <parent-branch> | Findings: <Verify result, files/lines checked, edge cases verified>" && bd label remove <id> needs-review && bd close <id> && (command -v forgejo-sync >/dev/null 2>&1 && forgejo-sync push || true)`
     - Then report that the bead is closed and stop.
