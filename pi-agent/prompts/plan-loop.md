---
description: "Run the interactive 4-stage planning loop (intake/clarify -> recon -> draft & approve -> commit to bd + sync to Forgejo) without editing code"
argument-hint: "[goal, feature idea, or Forgejo owner/repo to pull intake issues]"
---
Run the **planning loop**. **Do not edit any project code files and do not run `bd create` until the user explicitly approves the drafted plan.**

Input: ${@:-}

0. **Check Forgejo / `needs-plan` intake (when input is empty or an `owner/repo` slug):**
   - If input looks like `owner/repo` and `forgejo-sync` is installed, run `forgejo-sync sync --repo <owner/repo>` first to import any new Forgejo issues labeled `needs-plan` (if Forgejo is unreachable, stop and alert the user).
   - Run `bd list --label needs-plan`. If an intake issue is waiting and no separate goal was given, run `bd show <intake-id>` and use it as the goal (remember its `<intake-id>` so you can close/supersede it once decomposed).
1. **Clarify:** Ask at most 3 short, high-impact questions (scope, target repo(s), edge cases, or manual HITL criteria) and **wait for the user's reply** before continuing.
2. **Recon:** Once clarified, clone the target repo into `./<name>` if not already present (`[ -d ./<name>/.git ] && git -C ./<name> fetch origin --prune || git clone "${GIT_REMOTE_BASE:-http://forgejo:3000}/<owner>/<name>.git" ./<name>`), then use the `explore` subagent (or targeted `find`/`grep` + small `read` slices—never dump large files) to confirm exact file paths, line/function hints, and the exact working `Verify` command.
3. **Draft & Review Gate:** Present the proposed **Epic** and **atomic child beads** (1–2 files each) using the standard Bead Contract (`Repo: owner/repo`, `Target files`, `Goal`, `Out of scope`, `Verify`, `Manual test (HITL)`) plus their dependency graph. For any bead with `Manual test (HITL)` ≠ `none`, make it `--type task`, title it `[HITL] …`, label it `hitl-required`, specify concise HITL acceptance criteria, expected-output fixture / `--actual-cmd` expectations (or mechanically checkable PASS fixtures/scripts), and any side-effecting `Reviewer prep:` items in the ticket description—not final human work instructions (actionable step-by-step HITL work instructions MUST be authored and posted as a ticket comment by `reviewer` via `bead-review hitl --steps` when transitioning to `needs-hitl`)—and add a `=== HUMAN ACTION REQUIRED ===` section to the epic description naming the HITL bead(s). **In-game HITL explicit invocation:** In-game HITL validation tests/harnesses MUST NOT auto-run on world entry or in the default execution space; they MUST only run when initiated by an explicit function call. For in-game HITL beads, `Manual test (HITL)` acceptance criteria MUST specify the explicit invocation entry point. **Stop and ask the user to approve or adjust** before creating any `bd` tickets.
4. **Commit to `bd` & sync to Forgejo:** Only after user approval:
   - **Ticket ID pattern:** Follow `[prefix]-[bd ticket number].[i|b|c].[sub child number]` (`i` for issue/task, `b` for bug, `c` for chore — e.g. `cat-33.i.1`, `cat-33.b.1`, `cat-33.c.1`; parent epic needs no type suffix). Note: `bd create` rejects `--id` and `--parent` together—create with `--id <child-id>` first, then attach via `bd update <child-id> --parent <epic-id>`.
   - Create the epic (`bd create --type epic ...`) and each child bead (`bd create --type task ...`, attaching with `bd update <child-id> --parent <epic-id>`, and adding `bd label add <child-id> hitl-required` for every `[HITL]` bead).
   - Wire blocking edges (`bd dep add <child> <blocker>`).
   - If decomposed from an intake bead `<intake-id>`, run `bd label remove <intake-id> needs-plan && bd comment <intake-id> "Decomposed into epic <epic>" && bd close <intake-id>`.
   - If `forgejo-sync` is installed, run `forgejo-sync sync` so the epic and all child beads appear in Forgejo's Issues tab (fail fast and alert the user if Forgejo is unreachable).
   - Print `bd graph <epic>` and `bd ready --exclude-type=epic --exclude-label=in-progress,needs-review,needs-hitl,needs-plan`, and stop—ready for `/run-cycle`.
