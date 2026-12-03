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
- `pi-agent/agents/` — `@mjakl/pi-subagent` personas (`builder`, `reviewer`, `auditor`, `explore`), each with scoped tool allowlists, thinking levels, and inactivity watchdogs.
- `pi-agent/prompts/` — Slash commands (`/run-cycle`, `/work-bead`, `/review-bead`, `/plan-beads`, `/hitl`, `/audit-loop`).
- `config/` — Reference configs for Docker Model Runner (`models.example.json`), Pi extensions (`settings.example.json`), and Lua LSP (`.pi-lsp.lua.json`).
- `install.sh` — Installs (copies or symlinks with `--link`) `pi-agent/` into `~/.pi/agent/`.

## Quickstart
1. **Install Pi extensions:**
   ```bash
   pi install npm:@mjakl/pi-subagent
   pi install npm:pi-lsp-extension
   pi install npm:pi-ast-grep
   ```
2. **Install harness files into `~/.pi/agent/`:**
   ```bash
   ./install.sh          # copy files
   # or:
   ./install.sh --link   # symlink directly to this repo
   ```
3. **Configure Docker Model Runner (Gemma 4 26B-A4B example):**
   ```bash
   docker model configure --context-size 65536 --keep-alive 30m \
     huggingface.co/google/gemma-4-26b-a4b-it-qat-q4_0-gguf -- \
     --n-gpu-layers 99 --flash-attn on --parallel 1 \
     --batch-size 1024 --ubatch-size 1024 --threads 8 \
     --repeat-penalty 1.05 --repeat-last-n 128
   ```
4. **Initialize `bd` in your workspace & run Pi:**
   ```bash
   bd init --prefix <prefix> --skip-agents --skip-hooks --non-interactive
   pi --tools +grep,+find,+ls
   ```
   Inside Pi: `/plan-beads <goal>` → `/run-cycle` → `/hitl <id> pass|fail` → `/audit-loop`.

## Containerized Setup (Forgejo + Dolt + Ephemeral Pi Agent)
Run a self-contained stack with zero host-repo bind mounts:
1. Copy `.env.example` → `.env` and adjust ports/credentials if needed (defaults: Forgejo `127.0.0.1:3030`, SSH `2223`, Dolt `3308`).
2. Start Forgejo (with Forgejo Actions enabled) and the shared Beads Dolt SQL server:
   ```bash
   docker compose up -d
   ```
3. Open `http://127.0.0.1:3030`, create your admin account, push your repos (with `base` protected so `builder` can only push `bead/*`), and generate an access token for `.env` (`GIT_USER` / `GIT_TOKEN`).
4. Build and launch an ephemeral coding container (mounts `pi-agent/` read-only, reaches host Docker Model Runner via `host.docker.internal:12434`, and wipes `/work` on exit):
   ```bash
   docker compose --profile agent build
   docker compose run --rm agent
   ```
