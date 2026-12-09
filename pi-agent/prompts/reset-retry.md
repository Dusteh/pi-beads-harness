---
description: "Reset a stuck in-progress bead (discard dirty tree, delete bead/<id>, clear in-progress) and immediately retry with a fresh ephemeral builder -> label-check -> reviewer -> forgejo-sync sync cycle"
argument-hint: "[bead-id]"
---
Reset a stuck `in-progress` bead and immediately retry it end-to-end. **Do not `read` project source or test files in this coordinator session**—leave code inspection to `builder` and `reviewer`. **Never pass a `session` parameter when calling `builder` or `reviewer`** (omitting `session` guarantees a strictly fresh, ephemeral context every call).

1. **Reset the stuck bead (MANDATORY first step):**
   - Run `bead-reset-retry ${1:-}` via `bash`.
   - If `bead-reset-retry` exits non-zero (e.g., 0 or >1 `in-progress` beads without an explicit ID, bead not labeled `in-progress`, or protected branch refusal), **STOP immediately** and report the exact error to the user.
   - Note the resolved bead ID `<id>` from `bead-reset-retry`'s output (`bead=<id> ...`).

2. **Fresh ephemeral `builder` run:**
   - Delegate `<id>` to the **`builder`** subagent (ephemeral — omit `session`) with instructions to implement `<id>` following strict TDD and submit via `bead-build submit`.
   - If `builder` reports `BLOCKED` or returns an error, **STOP immediately** and report the blocker to the user.

3. **Label-check handoff gate (MANDATORY):**
   - Run `bd label list <id>`.
   - Confirm `needs-review` is present and `in-progress` is NOT present.
   - If `needs-review` is missing or `in-progress` is still present, **STOP immediately** and report `BUILDER PROTOCOL VIOLATION: <id> was not cleanly handed off to needs-review`.

4. **Fresh ephemeral `reviewer` run:**
   - Delegate `<id>` to the **`reviewer`** subagent (ephemeral — omit `session`) to review `<id>` and finalize via `bead-review`.
   - Verify `reviewer` mutated `bd` by running `bd show <id> && bd label list <id>`:
     - Valid post-states are: `closed` (`REVIEW PASSED`), labeled `needs-hitl` (`READY FOR MANUAL TEST`), or still `needs-review` AND blocked by at least one open P0 `bug` bead (`REVIEW FAILED`).
     - If none of those hold, **STOP immediately** and report `PROTOCOL VIOLATION: reviewer did not update bd state for <id>`.

5. **Sync & report:**
   - If `forgejo-sync` is installed, run `forgejo-sync sync` so Forgejo reflects the final status, labels, and commit links (fail fast and alert the user if Forgejo is unreachable).
   - Report the reset + retry outcome (`REVIEW PASSED & CLOSED`, `READY FOR MANUAL TEST (HITL)`, or `REVIEW FAILED + P0 defect IDs`) and stop.
