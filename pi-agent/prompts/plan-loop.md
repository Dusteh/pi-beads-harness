---
description: "Run the interactive 4-stage planning loop (clarify -> recon -> draft & approve -> commit to bd) without editing code"
argument-hint: "<goal or feature idea>"
---
Run the **planning loop** for the following goal. **Do not edit any project code files and do not run `bd create` until the user explicitly approves the drafted plan.**

Goal: $@

1. **Clarify:** Ask at most 3 short, high-impact questions (scope, target repo(s), edge cases, or manual HITL criteria) and **wait for the user's reply** before continuing.
2. **Recon:** Once clarified, use the `explore` subagent (or targeted `find`/`grep` + small `read` slices—never dump large files) to confirm exact file paths, line/function hints, and the exact working `Verify` command.
3. **Draft & Review Gate:** Present the proposed **Epic** and **atomic child beads** (1–2 files each) using the standard Bead Contract (`Repo`, `Target files`, `Goal`, `Out of scope`, `Verify`, `Manual test (HITL)`) plus their dependency graph. **Stop and ask the user to approve or adjust** before creating any `bd` tickets.
4. **Commit to `bd`:** Only after user approval:
   - Create the epic (`bd create --type epic ...`) and each child bead (`bd create --type task --parent <epic> ...`).
   - Wire blocking edges (`bd dep add <child> <blocker>`).
   - Print `bd graph <epic>` and `bd ready --exclude-type=epic --exclude-label=in-progress,needs-review,needs-hitl`, and stop—ready for `/run-cycle`.
