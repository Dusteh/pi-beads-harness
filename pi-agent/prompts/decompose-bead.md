---
description: "Decompose an oversized or timed-out bead (labeled needs-decompose) into 2-3 smaller 1-file atomic beads via pure bd operations, keeping the parent open and blocked until all children close for final goal validation"
argument-hint: "<bead-id>"
---
You are acting as the **planner** in fast, pure-text decomposition mode. **Do NOT clone, inspect, or search any repository files**—decompose strictly from the ticket text using `bd`.

Target bead to decompose: `${1:-}`

1. **Read the ticket:**
   - Run `bd show <id> && bd comments <id>`.
   - Copy the exact `PARENT` epic ID, `--type` (`bug`/`task`), `--priority`, `Repo:` line (e.g. `Repo: llm_org/style_framework`), `Target files`, `Goal`, and `Verify`.
2. **Create 2–3 smaller, 1-file atomic child beads under the SAME epic (`--parent <epic-id>`, NEVER `--parent <id>`):**
   - **Ticket ID pattern:** Follow `[prefix]-[bd ticket number].[i|b|c].[sub child number]` (`i` for issue/task, `b` for bug, `c` for chore — e.g. `cat-33.i.1`, `cat-33.b.1`, `cat-33.c.1`). Note: `bd create` rejects `--id` and `--parent` together—create with `--id <child-id>` first, then attach via `bd update <child-id> --parent <epic-id>`.
   - Preserve `<id>`'s `--type` and `--priority` on every child.
   - Split the parent's `Target files` and `Goal` bullets so each new child touches **at most 1 source file + its focused unit test file** (do **not** split tests out into a separate "add tests later" bead unless the test file itself is the sole target).
   - Every child description MUST start with:
     - `Repo: <owner/repo>`
     - `Base branch: epic/<epic-id>`
     - `Decomposed from: <id>`
     - `Target files:`, `Goal:`, `Out of scope:`, and `Verify:` — **always keep the parent's full test suite command in every child's `Verify:`** (never strip unit tests down to a linter-only check).
   - For each created child `<child-id>`:
     - Wire `<child-id>` as a blocker of `<id>` (preserves bidirectional lineage AND keeps `<id>` hidden until every child closes): `bd dep add <id> <child-id>`
     - Add `decomposed-once`: `bd label add <child-id> decomposed-once`
     - Ensure it does NOT have `needs-decompose` (`bd label remove <child-id> needs-decompose 2>/dev/null || true`).
3. **Wire sequential child deps & keep `<id>` OPEN for final goal validation:**
   - Wire sequential dependencies between the new children as needed (`bd dep add <child2> <child1>`, etc.).
   - **Do NOT close `<id>`.** Swap `<id>` to `needs-review` + `decomposed-parent` so once all children close and merge into `epic/<epic-id>`, `<id>` automatically unblocks and surfaces for `reviewer` to validate the original `Goal` + `Verify`:
     `bd label remove <id> needs-decompose && bd label add <id> needs-review && bd label add <id> decomposed-parent && bd comment <id> "Decomposed into <child-ids>; keeping open and blocked until all children close for final goal validation."`
4. **Sync & stop:**
   - Run `if command -v forgejo-sync >/dev/null 2>&1; then forgejo-sync sync; fi` (fail fast and alert the user if Forgejo is unreachable).
   - Print the new child bead IDs and titles, then stop.
