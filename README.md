# pi-beads-harness

A small-context, guardrail-first workflow harness for running **Pi** (`pi-coding-agent`) with local LLMs (e.g., **Gemma 4 26B-A4B** via Docker Model Runner) and **`bd` (Beads)** as external working memory.

## Design Goals
- **One atomic bead per fresh subagent session** — keeps prompt sizes small and eliminates context truncation.
- **Label-driven state machine** — `bd` status stays `open` until `bd close`:
  | Label | Phase | Query |
  |---|---|---|
  | `(none)`       | Ready to build                            | `bd ready --exclude-type=epic --exclude-label=in-progress,needs-review,needs-hitl` |
  | `in-progress`  | Actively building (or orphaned if idle)   | `bd list --label in-progress` |
  | `needs-review` | Waiting for review / re-review            | `bd ready --label needs-review` (auto-hides while blocked by P0 bugs)              |
  | `needs-hitl`   | Waiting for human manual test             | `bd list --label needs-hitl` |
- **Branch-per-bead git isolation:**
  - Regular tasks branch `bead/<id>` off `base`.
  - Blocking sub-tasks / P0 `bug` beads branch `bead/<bug-id>` off `bead/<blocked-id>`.
  - `builder` commits verified changes (strict exit code `0`) before submitting; `reviewer` verifies first (fail-fast), reviews `git diff <parent>...HEAD`, and only merges on `PASS` (or `/hitl pass`).
- **Single-defect P0 bug filing:** On review failure, each distinct defect becomes its own P0 `bug` bead blocking the parent bead—no sprawling reopened tickets.
- **Defense-in-depth:** Coordinator checks `bd label list` + clean working tree before calling `reviewer`, and `reviewer` refuses any bead missing `needs-review`.

## Layout
- `pi-agent/AGENTS.md` — Global Pi guardrails & tool preferences.
- `pi-agent/agents/` — `@mjakl/pi-subagent` personas (`planner`, `builder`, `reviewer`, `auditor`, `explore`), each with scoped tool allowlists, thinking levels, and inactivity watchdogs.
- `pi-agent/prompts/` — Slash commands (`/plan-loop`, `/plan-beads`, `/run-cycle`, `/run-loop`, `/work-bead`, `/review-bead`, `/hitl`, `/audit-loop`).
- `config/` — Reference configs for Docker Model Runner (`models.example.json`, `models.container.json`), Pi extensions (`settings.example.json`), and Lua LSP (`.pi-lsp.lua.json`).
- `setup.sh` — Guided fresh-install script for host prerequisites, Forgejo, Beads Dolt DB, and the ephemeral agent image.
- `install.sh` — Installs (copies or symlinks with `--link`) `pi-agent/` into `~/.pi/agent/` for host-side Pi usage.

## Fresh Install Walkthrough (Infrastructure)

The quickest way to bootstrap a new machine is `./setup.sh` (or `--non-interactive`). Below is what it sets up step by step:

### 1. Host prerequisites
- **Required:**
  - [Docker Engine / Docker Desktop](https://docs.docker.com/get-docker/) with **Docker Compose v2** (`docker compose`)
  - `git`
- **LLM backend (bring your own):**
  - Local via **Docker Model Runner** (`docker model`), Ollama, llama.cpp, vLLM, or any OpenAI/Anthropic-compatible API endpoint.
  - Point `config/models.container.json` at your endpoint (`http://host.docker.internal:12434/engines/llama.cpp/v1` is pre-filled for Docker Model Runner on the host).
- **Optional host CLIs** *(already baked into the agent container, only needed if you want to inspect from the host)*:
  - `bd` (Beads CLI), `bt` (Beads TUI), `pi` (`@earendil-works/pi-coding-agent`).

### 2. Run the bootstrap script
```bash
git clone <this-repo> pi-beads-harness
cd pi-beads-harness
./setup.sh
```
`setup.sh` will:
1. Verify `docker`, `docker compose`, and `git` are installed.
2. Create `.env` from `.env.example` (default host ports on `127.0.0.1`: Forgejo `3030`, SSH `2223`, Dolt `3308`).
3. Start the persistent services (`forgejo` + `beads-db`) via `docker compose up -d`.
4. Pause while you finish Forgejo's one-time web setup at `http://127.0.0.1:3030`:
   - Create your admin account (and optionally a `pi-builder` account).
   - Generate an access token (`Settings → Applications → Generate Token`) and put `GIT_USER` / `GIT_TOKEN` in `.env`.
   - Push your repo(s) and enable branch protection on `base` so `builder` can only push `bead/*` branches.
5. Build the ephemeral Pi coding container (`docker compose --profile agent build`).

### 3. Launch an agent session (interactive or headless)
```bash
# Interactive Pi session:
./run-agent.sh --db gm --prefix gm

# Headless autonomous drain (1 fresh ephemeral container per cycle, 0% context carry-over):
./run-loop.sh --db gm --prefix gm --max 10
```
Inside interactive Pi: `/plan-loop <goal>` (clarify → recon → approve → create `bd` epic/beads) → `/run-cycle` (1 bead) or `/run-loop [max=10]` (drain queue) → `/hitl <id> pass|fail` → `/audit-loop`.

> **Note on agent & model tuning:** Selecting a model, sizing `contextWindow` / `maxTokens`, choosing `thinking` levels per persona (`pi-agent/agents/*.md`), and tuning sampling flags (e.g., `--repeat-penalty`) depend heavily on your hardware and model family—tuning the agent is intentionally left as an exercise for the user. Use `/audit-loop` after a few runs to inspect token usage, tool errors, and thinking loops.

## Host-Only Install (Without Containers)
If you prefer running Pi directly on your host instead of inside the Docker container:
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
