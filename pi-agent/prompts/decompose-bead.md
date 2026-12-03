---
description: "Decompose an oversized or timed-out bead (labeled needs-decompose) into 2-3 smaller 1-file atomic tasks via pure bd operations (no repo access)"
argument-hint: "<bead-id>"
---
You are acting as the **planner** in fast, pure-text decomposition mode. **Do NOT clone, inspect, or search any repository files**—decompose strictly from the ticket text using `bd`.

Target bead to decompose: `${1:-}`

1. **Read the ticket:**
   - Run `bd show <id> && bd comments <id>`.
   - Copy the exact `PARENT` epic ID, `Repo:` line (e.g. `Repo: admin_llm/style_framework`), `Target files`, `Goal`, `Verify`, and any downstream beads listed under `BLOCKS`.
2. **Create 2–3 smaller, 1-file atomic child tasks under the SAME epic (`--parent <epic-id>`, NEVER `--parent <id>`):**
   - Split the parent's `Target files` and `Goal` bullets so each new child touches **at most 1 file**.
   - Every child description MUST start with the exact same `Repo: <owner/repo>` line, followed by `Target files:`, `Goal:`, `Out of scope:`, and `Verify:` — **always keep the parent's full test suite command in every child's `Verify:`** (never strip unit tests down to a linter-only check).
   - For each created child `<child-id>`:
     - Add `decomposed-once`: `bd label add <child-id> decomposed-once`
     - Ensure it does NOT have `needs-decompose` (`bd label remove <child-id> needs-decompose 2>/dev/null || true`).
3. **Re-wire dependencies & close `<id>`:**
   - Wire sequential dependencies between the new children as needed (`bd dep add <child2> <child1>`, etc.).
   - For every downstream bead `<down-id>` under `BLOCKS` on `<id>`, wire `bd dep add <down-id> <last-child-id>`.
   - Close `<id>`:
     `bd label remove <id> needs-decompose && bd comment <id> "Decomposed into <child-ids>" && bd close <id>`
4. **Sync & stop:**
   - Run `command -v forgejo-sync >/dev/null 2>&1 && forgejo-sync push || true`.
   - Print the new child bead IDs and titles, then stop.
