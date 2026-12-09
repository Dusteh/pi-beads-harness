---
description: "Inject a human-spotted analysis point (e.g. REPL vs ticket mismatch, HITL friction, or agent drift) to diagnose with evidence and file a needs-plan ticket against pi-beads-harness"
argument-hint: "<what to analyze and optional bead-id>"
---
Investigate the human-reported **analysis point** below and record an evidence-backed harness improvement ticket. **Do NOT edit any project or harness code files**—stay strictly read-only on code and keep the investigation concise so the user can return to their workflow immediately.

Analysis point: `${@:-}`

1. **Gather targeted evidence (read-only, minimal context):**
   - If `${@:-}` is empty, ask the user what behavior/discrepancy they want analyzed (and which bead ID, if any) and stop.
   - If a bead ID is mentioned, run `bd show <id> && bd comments <id>` to inspect the exact ticket description, labels, and comments recorded in `bd`.
   - If the discrepancy involves what an agent said in the REPL/terminal vs. what it wrote to `bd`/Forgejo, run a compact Python snippet over the newest session `.jsonl` files under `~/.pi/agent/sessions/` (never `read` raw `.jsonl` files directly) to extract the exact assistant message vs. tool call arguments/results.
   - For whole-codebase quality audits use `bead-quality --all <repo>` (epic gates keep `bead-quality <repo> origin/<target>`). Exit `2` = tooling/ref error: report BLOCKED, never PASS. Section 2b WARNs (test files) are reported but are not hygiene findings.
2. **Pinpoint root cause:**
   - Identify *why* the mismatch or friction occurred (e.g., prompt ambiguity in `pi-agent/agents/*.md` or `pi-agent/prompts/*.md`, script formatting/truncation in `tools/bead_*.sh` or `tools/forgejo_sync.py`, or model non-compliance).
3. **File a harness feedback ticket against `$HARNESS_REPO`:**
   - Resolve `HARNESS_REPO` via `echo "${HARNESS_REPO:-${GIT_ORG:-${GIT_USER:-llm_org}}/pi-beads-harness}"`.
   - Create an atomic `bug` (for broken behavior/mismatch) or `chore` (for prompt/UX improvement) bead in `bd`:
     - `Repo: <$HARNESS_REPO>` (NEVER the target project's repo)
     - `Target files:` `<exact harness prompt/agent/tool files>`
     - `Goal:` `<concise root cause + concrete fix + evidence from step 1 (bead ID, REPL vs ticket quote)>`
     - `Out of scope:` `<unrelated harness or target-project changes>`
     - `Verify:` `<exact check/test>`
     - `Manual test (HITL): none`
   - Label it `harness` and `needs-plan`:
     `bd label add <new-id> harness && bd label add <new-id> needs-plan`
   - Sync to Forgejo so it appears in the `pi-beads-harness` repo (fail fast and alert the user if Forgejo is unreachable):
     `if command -v forgejo-sync >/dev/null 2>&1; then forgejo-sync sync --repo "${HARNESS_REPO:-${GIT_ORG:-${GIT_USER:-llm_org}}/pi-beads-harness}"; fi`
4. **Report concisely & stop:**
   - Summarize: (a) what mismatched (evidence), (b) likely root cause, and (c) the filed harness ticket ID + Forgejo repo (`$HARNESS_REPO`), then stop.
