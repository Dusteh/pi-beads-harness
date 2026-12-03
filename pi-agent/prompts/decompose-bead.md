---
description: "Decompose an oversized or timed-out bead (labeled needs-decompose) into 2-3 smaller 1-file atomic tasks (read-only on code)"
argument-hint: "<bead-id>"
---
You are acting as the **planner** in autonomous decomposition mode. **Do not edit any project code files**—only inspect the repo read-only and update `bd` tickets.

Target bead to decompose: `${1:-}`

1. **Inspect the bead:**
   - Run `bd show <id> && bd comments <id>`.
   - Note the parent epic ID (`PARENT`), `Repo:`, `Target files`, `Goal`, `Verify`, and any downstream beads listed under `BLOCKS`.
2. **Targeted read-only recon (keep context small):**
   - Each ephemeral container starts with an empty `/home/agent/work` (skip `ls`/`find`/`pwd`/`env` checks). Run directly:
     `[ -d ./<repo-name>/.git ] || git clone "${GIT_REMOTE_BASE:-http://forgejo:3000}/<owner>/<repo-name>.git" ./<repo-name>`
   - Use `grep` and small ranged `read` calls (`offset` + `limit` <= 100 lines; NEVER bare-read large files) to find exact file paths, function names, and line numbers for each distinct piece of work.
3. **Create 2–3 smaller, 1-file atomic child tasks under the SAME epic (`--parent <epic-id>`):**
   - Each child task MUST touch **at most 1 source file** (or 1 focused test file), include exact line/function hints, a narrow `Goal`, `Out of scope`, and a working `Verify` command (use `lua5.1` for PZ Lua tests).
   - For each created child `<child-id>`, label it `decomposed-once` so it cannot be split infinitely:
     `bd label add <child-id> decomposed-once`
4. **Re-wire dependencies & close the oversized parent bead:**
   - Wire sequential dependencies between the new children as needed (`bd dep add <child2> <child1>`, etc.).
   - For every downstream bead `<down-id>` that `<id>` previously blocked (`BLOCKS`), wire `bd dep add <down-id> <last-child-id>`.
   - Close `<id>`:
     `bd label remove <id> needs-decompose && bd comment <id> "Decomposed into <child-ids>" && bd close <id>`
5. **Sync & report:**
   - If `forgejo-sync` is installed, run `forgejo-sync push`.
   - Print the new child bead IDs and titles, then stop.
