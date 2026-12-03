---
description: Break a goal into a bd epic and small, atomic child beads (no code edits)
argument-hint: "<goal or feature>"
---
Plan the following goal as a `bd` epic with small, dependency-ordered child beads. **Do not edit any code files in this session.**

Goal: $@

Rules for every child bead:
- **Atomic:** Touches 1–2 files and fits comfortably in a single small-context session.
- **Concrete description** using this exact template:
  - `Repo:` `<relative repo path, e.g. style_framework>`
  - `Target files:` `<exact file paths + line/function hints>`
  - `Goal:` `<1-3 crisp bullets>`
  - `Out of scope:` `<explicit boundaries>`
  - `Verify:` `<exact shell command that must exit 0, e.g. luacheck ... && lua5.1 tests/offline.lua>`
  - `Manual test (HITL):` `<none, or exact in-game steps if manual testing is required before closing>`
- Wire dependencies with `bd dep add <child> <blocker>` so `bd ready --type task` surfaces only unblocked work in the right order.
- When done, print `bd graph` (or `bd ready --type task`) and stop for review.
