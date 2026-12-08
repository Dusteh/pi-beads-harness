# pi-beads-harness

A small-context, guardrail-first workflow harness for running **Pi** (`pi-coding-agent`) with local LLMs (e.g., **Gemma 4 26B-A4B** via Docker Model Runner) inside ephemeral Docker containers, backed by **Forgejo** (git + issues) and **`bd` (Beads)** on a shared Dolt SQL server.

## Design Goals
- **One atomic bead per fresh ephemeral session** — keeps prompt sizes small and eliminates context truncation and memory carry-over.
- **Label-driven state machine** — `bd` status stays strictly `open` until `bd close`:

  | Label | Phase | Query |
  |---|---|---|
  | `(none)` | Ready to build | `bd ready --exclude-type=epic --exclude-label=in-progress,needs-review,needs-hitl,needs-plan,needs-decompose` |
  | `needs-plan` | Forgejo intake awaiting decomposition | `bd list --label needs-plan` (decomposed via `/plan-loop`) |
  | `needs-decompose` | Timed-out/oversized bead awaiting split | `bd list --label needs-decompose` (split by `planner` via `/decompose-bead`; children tagged `decomposed-once`) |
  | `in-progress` | Actively building (or orphaned if idle) | `bd list --label in-progress` |
  | `needs-review` | Waiting for review / re-review | `bd ready --label needs-review` (auto-hides while blocked by P0 bugs) |
  | `needs-hitl` | Waiting for human manual test / intervention | `bd list --label needs-hitl` (resolved via Forgejo `/hitl pass\|fail\|retry\|review\|decompose` comment or `/hitl <id> ...`) |

- **Bead-driven repos & branch-per-epic / branch-per-bead git isolation:**
  - Each bead specifies its own `Repo: owner/repo` (supports cross-repo epics). `entrypoint.sh` deterministically pre-clones the bead's repo into `/home/agent/work` before Pi starts.
  - Each epic `<epic-id>` gets a dedicated `epic/<epic-id>` branch auto-created from `base` on its first bead and kept up to date by merging `base` into `epic/<epic-id>` on build/merge/hygiene. Regular epic tasks branch `bead/<id>` off `epic/<epic-id>` (standalone tasks fall back to `base`); blocking sub-tasks / P0 `bug` beads branch `bead/<bug-id>` off `bead/<blocked-id>`.
  - `builder` (strict TDD, favoring immutability and avoiding state mutation) commits and pushes verified changes (strict exit code `0`) and records `commit=<sha>` before swapping `in-progress` → `needs-review`; `reviewer` (`thinking: low`, read-only) runs in its own single-phase cycle—it executes `Verify` first (fail-fast), checks goal coverage, test integrity, scope, and runtime bugs on `git diff <parent>...HEAD`, and merges + deletes `bead/<id>` (recording the merge `commit=<sha>`) on `PASS` (or `/hitl pass`).
  - **Epic-level code hygiene & Forgejo PR (`/hygiene-epic <epic-id>`):** Code style, dead code, deduplication, and refactoring are deferred until all child beads of an epic are closed. The **read-only** `hygiene` specialist merges the root branch into `epic/<epic-id>`, runs the **full test & lint suite (exit `0`)**, and delegates any hygiene findings into atomic `chore` beads (or `needs-plan` for larger refactors) so every change goes through the audited `builder` → `reviewer` pipeline; once clean, it opens one consolidated Forgejo PR (`epic/<epic-id>` → root branch) linking the epic and all child `#issues` for human sign-off and final merge.
- **Project-agnostic repo toolchain & model contract (`mise.toml` + `AGENTS.md` + `.pi/agents/*.md` + `.pi-harness.json`):**
  - Target repos declare their runtimes/linters in `mise.toml` (or `.tool-versions`), stack rules in repo-root `AGENTS.md`, LSPs in `.pi-lsp.json`, per-persona model/thinking/tool overrides in `.pi/agents/*.md` (composable onto the harness defaults—setting just `model` and `thinking` in frontmatter inherits all harness guardrails, tools, and prompt body; adding body text appends project-specific persona notes unless `replacePrompt: true`), and optional root-coordinator LLM overrides in `.pi-harness.json` (e.g. `{"model": "anthropic/claude-sonnet-4-5"}`, with optional `"provider"` and `"thinking"` fields).
  - `entrypoint.sh` automatically runs `mise trust && mise install --yes` in user-space backed by persistent Docker volumes (`mise-data`, `mise-cache`) so ephemeral containers acquire repo tooling once and stay stack-agnostic, and injects `--model`/`--provider`/`--thinking` into `pi` from `.pi-harness.json` (using cloud API keys supplied via `.env`, never stored in the target repo). Missing OS-level tools fail fast with `BLOCKED: MISSING TOOLING`.
- **Bug-first priority & single-defect P0 filing:** Open P0 `bug` beads are always built before re-reviewing parent tasks. On review failure, each distinct defect becomes its own P0 `bug` bead under the parent epic blocking the failed bead.
- **Idle watchdog & automatic planner decomposition (`run-loop.sh`):**
  - Monitors live output; stops the container cleanly if a cycle has no new tool activity for `--idle-timeout` / `IDLE_TIMEOUT` (default `900s` = 15 min) **or** exceeds the hard wall-clock cap `--cycle-timeout` / `MAX_CYCLE_SECONDS` (default `1800s` = 30 min).
  - **1st hang (build):** Swaps `in-progress` → `needs-decompose` and hands the ticket to `planner` (`/decompose-bead`, pure `bd` text operation, no repo clone) to split into 2–3 smaller 1-file tasks tagged `decomposed-once`.
  - **2nd hang (build) or review timeout:** Escalates to `needs-hitl` for human intervention.
- **Defense-in-depth:** `pi-agent/` rules and personas are mounted **read-only (`:ro`)** into containers; `reviewer` has no `edit`/`write` tools and refuses any bead missing `needs-review`; `base` branch protection in Forgejo prevents `builder` from ever pushing directly to `base`.

## Workflow

```mermaid
flowchart TD
    subgraph Intake["1. Intake & Planning"]
        FI["Forgejo Issues (New Tickets)"] -->|forgejo-sync pull| NP["Bead: needs-plan"]
        NP -->|/plan-loop| PL["Planner: Decompose Epic + Atomic Tasks"]
        PL --> DB[("beads-db (Dolt SQL)")]
        DB <-->|forgejo-sync push| FUI["Forgejo Issues Tab (Status & Review Findings)"]
    end

    subgraph Orchestrator["2. Headless Orchestrator (run-loop.sh)"]
        LOOP(["Cycle Start"]) --> SYNC["forgejo-sync sync"]
        SYNC --> ORPHAN{"Orphaned in-progress?"}
        ORPHAN -- "Yes (TTY prompt)" --> RES["Reset / Decompose / View / Quit"]
        RES --> DECOMP_Q
        ORPHAN -- No --> DECOMP_Q{"Any needs-decompose?"}

        DECOMP_Q -- Yes --> PLANNER["/decompose-bead (planner, bash-only, no clone)"]
        PLANNER -->|"2-3 atomic tasks (decomposed-once) blocking parent"| LOOP

        DECOMP_Q -- No --> PRIO{"Priority Gate (bd ready)"}
        PRIO -->|"1. Ready P0 Bug"| BUILD_TASK["Dispatch Builder (BEAD_ID)"]
        PRIO -->|"2. Ready needs-review"| REV_TASK["Dispatch Reviewer (BEAD_ID)"]
        PRIO -->|"3. Ready Task"| BUILD_TASK
        PRIO -->|"Queue empty"| DONE(["Queue Drained + HITL Report"])
    end

    subgraph Container["3. Fresh Ephemeral Container (--rm)"]
        BUILD_TASK --> CLONE1["entrypoint.sh: Pre-clone Repo"]
        CLONE1 --> BUILDER["builder: Branch bead/id, Implement, Verify (exit 0), Commit & Push"]
        BUILDER -->|"Success"| NR["Swap label: in-progress -> needs-review"]
        BUILDER -->|"2-strike BLOCKED"| HITL_Q["Tag: needs-hitl"]
        BUILDER -.->|"Idle > 15m (Watchdog)"| WD{"Already decomposed-once?"}
        WD -- No --> TAG_DEC["Swap label: in-progress -> needs-decompose"]
        WD -- Yes --> HITL_Q

        REV_TASK --> CLONE2["entrypoint.sh: Pre-clone Repo"]
        CLONE2 --> REVIEWER["reviewer (read-only): Run Verify FIRST, then diff review"]
    end

    subgraph Outcomes["4. Review Outcomes & HITL"]
        REVIEWER --> VERDICT{"Review Verdict"}
        VERDICT -- PASS --> MERGE["Merge to parent, push, delete bead/id, bd comment findings, bd close"]
        VERDICT -- FAIL --> BUG["bd comment findings + File P0 bug under Epic blocking bead"]
        VERDICT -- HITL --> HITL_Q

        HITL_Q --> HUMAN["Human manual test: /hitl id pass or fail"]
        HUMAN -- pass --> MERGE
        HUMAN -- fail --> BUG
    end

    DB --> LOOP
    NR --> LOOP
    TAG_DEC --> LOOP
    MERGE --> LOOP
    BUG --> LOOP
```

## Failure States & Recovery

```mermaid
flowchart TD
    subgraph BuildFail["1. Build Failure Modes"]
        B_RUN["Builder Cycle (in-progress)"] --> B_2S["2-Strike Failure / Missing Tooling"]
        B_2S --> B_BLK["Log BLOCKED comment -> Circuit-breaker (exit 4)"]

        B_RUN --> B_TO["Watchdog Timeout (Idle 15m or Cap 30m)"]
        B_TO --> B_DIAG["Attach Diagnostics (turn, peak_ctx, last 3 actions, log) + forgejo-sync push"]
        B_DIAG --> B_DEC{"Has decomposed-once?"}
        B_DEC -- No --> TO_PLAN["Swap in-progress -> needs-decompose"]
        TO_PLAN --> PLAN["Next Cycle: planner (/decompose-bead)"]
        PLAN -- Success --> SPLIT["2-3 atomic tasks (decomposed-once) -> Re-enter Queue"]
        PLAN -- Timeout --> HITL["Escalate to needs-hitl (non-blocking)"]
        B_DEC -- Yes --> HITL

        B_RUN --> ORPH["Container Killed / Interrupted (Orphaned in-progress)"]
        ORPH --> ORPH_RES{"Interactive TTY?"}
        ORPH_RES -- Yes --> ORPH_MENU["Prompt: Reset / Decompose / Mark Review / Quit"]
        ORPH_RES -- No --> EXIT2["Stop for manual reset (exit 2)"]
    end

    subgraph ReviewFail["2. Review Failure Modes"]
        R_RUN["Reviewer Cycle (needs-review)"] --> R_VER["bead-verify Fails or Diff Defect Found"]
        R_VER --> R_BUG["File P0 bug(s) blocking bead + bead-review fail (commit SHA) -> Auto-hide until P0s close"]

        R_RUN --> R_MISS["Missing CLI / Runtime (command not found)"]
        R_MISS --> HITL

        R_RUN --> R_TO["Watchdog Timeout during Review"]
        R_TO --> R_TERM{"Already closed or needs-hitl?"}
        R_TERM -- Yes --> CONT["Log completion & continue next cycle"]
        R_TERM -- No --> R_DIAG["Attach Diagnostics + Swap needs-review -> needs-hitl + forgejo-sync push"]
        R_DIAG --> HITL
    end

    subgraph Guardrails["3. Protocol & Loop Circuit-Breakers"]
        PROTO["Builder or Reviewer skips bd mutation"] --> PV["PROTOCOL VIOLATION -> Stop loop (exit 4)"]
        STALL["Same queue signature 3 cycles in a row"] --> CB3["Queue Stagnation Circuit-Breaker (exit 3)"]
    end

    subgraph Human["4. Human Recovery (HITL)"]
        HITL --> H_CMD["/hitl id pass or fail"]
        H_CMD -- pass --> H_MERGE["Merge bead/id -> parent (commit SHA), close bead"]
        H_CMD -- fail --> R_BUG
    end
```

## Layout
- `docker-compose.yml` — Persistent `forgejo` (with Actions enabled, named volume `forgejo-data`) + persistent `beads-db` (`dolthub/dolt-sql-server`, named volume `beads-dolt-data`) + persistent `mise` toolchain cache volumes (`mise-data`, `mise-cache`) + ephemeral `agent` profile.
- `docker/Dockerfile.agent` & `docker/entrypoint.sh` — Non-root `agent` image with `pi`, `@beads/bd`, `mise`, `@mjakl/pi-subagent`, `pi-lsp-extension`, `pi-ast-grep`, `ast-grep`, `rg`, `fd`, `jq`, `shellcheck`, default proving-ground Lua 5.1 tooling, and helper CLIs (`forgejo-sync`, `bead-build`, `bead-review`, `bead-verify`).
- `pi-agent/AGENTS.md` — Global stack-agnostic Pi guardrails, repo contract, & tool preferences.
- `pi-agent/agents/` — Subagent personas: `planner`, `builder`, `reviewer`, `hygiene`, `auditor`, `explore`.
- `pi-agent/prompts/` — Slash commands: `/plan-loop`, `/plan-beads`, `/decompose-bead`, `/run-cycle`, `/run-loop`, `/work-bead`, `/review-bead`, `/reset-retry`, `/hitl`, `/hygiene-epic`, `/run-score`, `/score`, `/audit-loop`.
- `tools/forgejo_sync.py` — Temporary Forgejo ↔ `bd` bidirectional issue sync & epic PR helper (`forgejo-sync pull|push|sync|pr`). Designed as a single thin adapter to be replaced by native `bd gitea sync` once [gastownhall/beads#8632](https://github.com/gastownhall/beads/pull/8632) merges.
- `config/` — Reference configs: `models.example.json`, `models.container.json`, `settings.example.json`, `.pi-lsp.lua.json`, `.pi-harness.example.json`.
- `setup.sh` — Guided fresh-install script (prereqs, `.env`, Forgejo auto-detection & interactive `GIT_USER`/`GIT_TOKEN` prompt, container build).
- `sync-forgejo.sh` — Programmatically creates Forgejo repos via API, adds a `forgejo` remote, and pushes `base` + `bead/*` branches.
- `run-agent.sh` — Launches an interactive ephemeral Pi container (or one-off command) connected to `beads-db`.
- `run-loop.sh` — Headless autonomous queue drainer (1 fresh container per cycle, live JSON event stream + 15s heartbeat, persistent `logs/run-loop-latest.log`, interactive orphan resolver, idle watchdog, circuit-breakers).
- `install.sh` — Copies or symlinks (`--link`) `pi-agent/` into `~/.pi/agent/` for host-side Pi usage.

## Fresh Install Walkthrough (Infrastructure)

### 1. Host prerequisites
- **Required:**
  - [Docker Engine / Docker Desktop](https://docs.docker.com/get-docker/) with **Docker Compose v2** (`docker compose`)
  - `git`
- **LLM backend (bring your own):**
  - Local via **Docker Model Runner** (`docker model`), Ollama, llama.cpp, vLLM, or any OpenAI/Anthropic-compatible API endpoint.
  - Point `config/models.container.json` at your default endpoint (`http://host.docker.internal:12434/engines/llama.cpp/v1` is pre-filled for Docker Model Runner on the host).
  - **Per-project cloud model overrides:** Add your provider API key(s) (e.g. `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY`) to `.env`, and add a `.pi-harness.json` file at the root of any target repo that should override the default local model (see `config/.pi-harness.example.json`). Explicit `--model` CLI flags still take precedence.
- **Optional host CLIs** *(already baked into the agent container)*:
  - `bd` (Beads CLI), `bt` (Beads TUI), `pi` (`@earendil-works/pi-coding-agent`).

### 2. Run the bootstrap script
```bash
git clone <this-repo> pi-beads-harness
cd pi-beads-harness
./setup.sh
```
`setup.sh` will:
1. Verify `docker`, `docker compose`, and `git` are installed.
2. Create `.env` from `.env.example` (defaults on `127.0.0.1`: Forgejo HTTP `3030`, SSH `2223`, Dolt `3308`).
3. Start persistent `forgejo` + `beads-db` via `docker compose up -d`.
4. Detect whether Forgejo is already installed and configured; if not, guide you through `http://127.0.0.1:3030` and prompt directly for `GIT_USER` and `GIT_TOKEN` (saved to `.env`).
5. Build the ephemeral `agent` container image (`docker compose --profile agent build`).

### 3. Push repos to Forgejo
```bash
./sync-forgejo.sh /path/to/repo1 /path/to/repo2
```
Enable branch protection on `base` in Forgejo so `builder` can only push `bead/*` branches.

### 4. Run interactive or headless
Set `BEADS_DB` and `BEADS_PREFIX` in `.env` to avoid repeating `--db` and `--prefix` on every command (explicit CLI flags still override `.env` defaults):
```bash
# Interactive Pi session (uses BEADS_DB / BEADS_PREFIX from .env, or override via --db / --prefix):
./run-agent.sh --db gm --prefix gm

# Headless autonomous drain (1 fresh ephemeral container per cycle, 0% context carry-over):
./run-loop.sh --db gm --prefix gm --max 10 --idle-timeout 900 --cycle-timeout 1800

# Watch live progress from another terminal/tmux pane:
tail -f logs/run-loop-latest.log

# Manual Forgejo <-> bd issue sync:
./run-agent.sh --db gm --prefix gm -- forgejo-sync push
./run-agent.sh --db gm --prefix gm -- forgejo-sync pull --repo <owner>/<repo>
```
Inside interactive Pi: `/plan-loop [goal | owner/repo]` → `/run-cycle` or `/run-loop [max=10]` → `/hitl <id> pass|fail|retry|review|decompose` → `/audit-loop` (or `/analysis-point <observation & bead-id>` anytime to log a targeted harness finding directly to `pi-beads-harness`). Additional utility commands:
- `/reset-retry [bead-id]` — reset a stuck `in-progress` bead (discard dirty tree, delete `bead/<id>`, clear `in-progress`) and immediately retry a fresh `builder` → `reviewer` cycle.
- `/run-score <owner/repo>` — run deterministic codebase quality grading via `repo-score run` and persist the scorecard.
- `/score <owner/repo>` — display the latest saved scorecard and category breakdown via `repo-score show`.

While `run-loop.sh` is running, you can also resolve `needs-hitl` tickets directly from the Forgejo issue UI by posting a comment starting with `/hitl pass [notes]`, `/hitl fail <what failed>`, `/hitl retry [guidance]`, `/hitl review [notes]`, or `/hitl decompose [notes]`. `forgejo-sync sync` processes the command deterministically via `bead-hitl` at the start of the next cycle (if the queue already drained, restart `./run-loop.sh` after commenting).

> **Note on agent & model tuning:** Selecting a model, sizing `contextWindow` / `maxTokens`, choosing `thinking` levels per persona (`pi-agent/agents/*.md`), and tuning sampling flags (e.g., `--repeat-penalty`) depend heavily on your hardware and model family—tuning the agent is intentionally left as an exercise for the user. Use `/audit-loop` after a few runs to inspect token usage, tool errors, and thinking loops.

## Host-Only Install (Without Containers)
If you prefer running Pi directly on your host:
1. Install Pi extensions:
   ```bash
   pi install npm:@mjakl/pi-subagent
   pi install npm:pi-lsp-extension
   pi install npm:pi-ast-grep
   ```
2. Install harness files into `~/.pi/agent/`:
   ```bash
   ./install.sh          # copy files
   # or:
   ./install.sh --link   # symlink directly to this repo
   ```
3. Initialize `bd` in your workspace and launch Pi:
   ```bash
   bd init --prefix <prefix> --skip-agents --skip-hooks --non-interactive
   pi --tools +grep,+find,+ls
   ```

## License
[MIT](LICENSE)
