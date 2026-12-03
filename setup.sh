#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NON_INTERACTIVE=false

if [[ "${1:-}" == "--non-interactive" ]]; then
  NON_INTERACTIVE=true
elif [[ -n "${1:-}" ]]; then
  echo "Usage: $0 [--non-interactive]" >&2
  exit 1
fi

pause_step() {
  local msg="$1"
  if [[ "$NON_INTERACTIVE" == "false" ]]; then
    echo ""
    read -r -p "$msg [Press Enter to continue] " _
  fi
}

check_cmd() {
  local cmd="$1"
  local hint="$2"
  if command -v "$cmd" >/dev/null 2>&1; then
    printf "  [OK]   %s (%s)\n" "$cmd" "$(command -v "$cmd")"
    return 0
  else
    printf "  [MISS] %s — %s\n" "$cmd" "$hint"
    return 1
  fi
}

echo "=== pi-beads-harness: Fresh Infrastructure Setup ==="
echo ""
echo "1. Checking required host software..."

missing=0
check_cmd docker "Install Docker Engine / Docker Desktop: https://docs.docker.com/get-docker/" || missing=1
check_cmd git "Install Git (e.g. apt install git / brew install git)" || missing=1

if docker compose version >/dev/null 2>&1; then
  printf "  [OK]   docker compose (%s)\n" "$(docker compose version --short 2>/dev/null || echo 'available')"
else
  printf "  [MISS] docker compose — Install Docker Compose v2 plugin\n"
  missing=1
fi

if [[ "$missing" -ne 0 ]]; then
  echo ""
  echo "Install the missing required tools above and re-run ./setup.sh." >&2
  exit 1
fi

echo ""
echo "Optional host tools (only needed if running an LLM or bd/bt on the host):"
if docker model version >/dev/null 2>&1; then
  echo "  [OK]   docker model (Docker Model Runner available)"
else
  echo "  [INFO] docker model not detected — configure config/models.container.json for your LLM endpoint"
fi
for opt in bd pi bt; do
  if command -v "$opt" >/dev/null 2>&1; then
    printf "  [OK]   %s\n" "$opt"
  else
    printf "  [INFO] %s not installed on host (optional; bd and pi are baked into the agent container)\n" "$opt"
  fi
done

echo ""
echo "2. Preparing .env configuration..."
cd "$SCRIPT_DIR"
if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "  Created .env from .env.example"
else
  echo "  Keeping existing .env"
fi

# Read ports from .env (with safe defaults)
FORGEJO_HTTP_PORT="$(grep -E '^FORGEJO_HTTP_PORT=' .env | tail -n 1 | cut -d= -f2- || true)"
FORGEJO_HTTP_PORT="${FORGEJO_HTTP_PORT:-3030}"
DOLT_PORT="$(grep -E '^DOLT_PORT=' .env | tail -n 1 | cut -d= -f2- || true)"
DOLT_PORT="${DOLT_PORT:-3308}"

echo "  Forgejo HTTP: http://127.0.0.1:${FORGEJO_HTTP_PORT}"
echo "  Beads Dolt:   127.0.0.1:${DOLT_PORT}"

echo ""
echo "3. Starting persistent services (Forgejo + Beads Dolt DB)..."
docker compose up -d

echo "  Waiting for Forgejo to accept connections on http://127.0.0.1:${FORGEJO_HTTP_PORT}..."
for _ in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:${FORGEJO_HTTP_PORT}/" >/dev/null 2>&1; then
    echo "  [OK] Forgejo is up."
    break
  fi
  sleep 1
done

echo ""
echo "4. One-time Forgejo setup (in your browser):"
echo "   a) Open http://127.0.0.1:${FORGEJO_HTTP_PORT} and finish the initial install (SQLite is pre-selected)."
echo "   b) Create your admin account (and optionally a dedicated 'pi-builder' account)."
echo "   c) Generate an access token (Settings -> Applications -> Generate Token) with repository read/write scope."
echo "   d) Set GIT_USER and GIT_TOKEN in $SCRIPT_DIR/.env (and set FORGEJO_DISABLE_REGISTRATION=true if desired)."
echo "   e) Create/push your project repo(s) and add branch protection on 'base' so builder can only push 'bead/*'."
pause_step "Complete Forgejo setup and update .env when ready."

echo ""
echo "5. Building the ephemeral Pi agent container image..."
docker compose --profile agent build

echo ""
echo "=== Setup Complete ==="
echo ""
echo "Next steps:"
echo "  1. Configure your LLM provider/model in config/models.container.json"
echo "     (and tune context size, maxTokens, thinking level, and sampling for your hardware/model)."
echo "  2. Launch a fresh ephemeral agent session:"
echo "       docker compose run --rm agent"
echo "  3. Inside Pi, run /plan-beads <goal> and /run-cycle."
echo ""
echo "Tip: To also install the harness rules/personas into your host ~/.pi/agent/, run ./install.sh [--link]."
