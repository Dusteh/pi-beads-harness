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

set_env_var() {
  local key="$1"
  local val="$2"
  local file="$3"
  python3 - "$key" "$val" "$file" <<'PY'
import sys
key, val, path = sys.argv[1], sys.argv[2], sys.argv[3]
with open(path, "r") as f:
    lines = f.readlines()
out = []
found = False
for line in lines:
    if line.startswith(key + "="):
        out.append(f"{key}={val}\n")
        found = True
    else:
        out.append(line)
if not found:
    if out and not out[-1].endswith("\n"):
        out[-1] += "\n"
    out.append(f"{key}={val}\n")
with open(path, "w") as f:
    f.writelines(out)
PY
}

prompt_git_creds() {
  if [[ "$NON_INTERACTIVE" == "true" ]]; then
    return 0
  fi
  local cur_user input_user input_token
  cur_user="$(grep -E '^GIT_USER=' .env | tail -n 1 | cut -d= -f2- || true)"
  cur_user="${cur_user:-pi-builder}"
  echo ""
  read -r -p "  Forgejo GIT_USER [${cur_user}]: " input_user
  input_user="${input_user:-$cur_user}"
  read -r -s -p "  Forgejo GIT_TOKEN (leave blank to skip for now): " input_token
  echo ""
  set_env_var "GIT_USER" "$input_user" ".env"
  if [[ -n "$input_token" ]]; then
    set_env_var "GIT_TOKEN" "$input_token" ".env"
    echo "  [OK] Saved GIT_USER and GIT_TOKEN to .env"
  else
    echo "  [INFO] Skipped GIT_TOKEN (you can add it to .env later)."
  fi
}

echo ""
echo "4. Checking Forgejo configuration..."
GIT_TOKEN_VAL="$(grep -E '^GIT_TOKEN=' .env | tail -n 1 | cut -d= -f2- || true)"
forgejo_installed=false
if curl -fsS "http://127.0.0.1:${FORGEJO_HTTP_PORT}/api/v1/version" 2>/dev/null | grep -q '"version"'; then
  forgejo_installed=true
fi

if [[ "$forgejo_installed" == "true" && -n "$GIT_TOKEN_VAL" && "$GIT_TOKEN_VAL" != "replace-with-forgejo-token" ]]; then
  echo "  [OK] Forgejo is already installed and GIT_TOKEN is configured in .env (skipping manual setup)."
elif [[ "$forgejo_installed" == "true" ]]; then
  echo "  [OK] Forgejo is already installed at http://127.0.0.1:${FORGEJO_HTTP_PORT}."
  echo "  Generate a token in Forgejo (Settings -> Applications -> Generate Token) with repository read/write scope:"
  prompt_git_creds
else
  echo "  Forgejo needs one-time web setup (in your browser):"
  echo "   a) Open http://127.0.0.1:${FORGEJO_HTTP_PORT} and finish the initial install (SQLite is pre-selected)."
  echo "   b) Create your admin account (and optionally a dedicated 'pi-builder' account)."
  echo "   c) Generate an access token (Settings -> Applications -> Generate Token) with repository read/write scope."
  echo "   d) Create/push your project repo(s) and add branch protection on 'base' so builder can only push 'bead/*'."
  pause_step "Finish Forgejo web setup, then press Enter to paste GIT_USER and GIT_TOKEN."
  prompt_git_creds
fi

# Refresh token check after interactive prompt, ensure Forgejo org + labels, and register pi-beads-harness
GIT_TOKEN_VAL="$(grep -E '^GIT_TOKEN=' .env | tail -n 1 | cut -d= -f2- || true)"
GIT_ORG_VAL="$(grep -E '^GIT_ORG=' .env | tail -n 1 | cut -d= -f2- || true)"
if [[ -z "$GIT_ORG_VAL" ]]; then
  set_env_var "GIT_ORG" "llm_org" ".env"
  GIT_ORG_VAL="llm_org"
fi
if [[ "$forgejo_installed" == "true" && -n "$GIT_TOKEN_VAL" && "$GIT_TOKEN_VAL" != "replace-with-forgejo-token" ]]; then
  echo ""
  echo "4b. Ensuring Forgejo organization '${GIT_ORG_VAL}', org-level labels, and pi-beads-harness repo..."
  if [[ -d "$SCRIPT_DIR/.git" ]]; then
    "$SCRIPT_DIR/sync-forgejo.sh" "$SCRIPT_DIR" || echo "  [WARN] Could not sync pi-beads-harness to Forgejo (run ./sync-forgejo.sh . later)." >&2
  else
    "$SCRIPT_DIR/sync-forgejo.sh" --init-org || echo "  [WARN] Could not initialize Forgejo org '${GIT_ORG_VAL}' (run ./sync-forgejo.sh --init-org later)." >&2
  fi
fi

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
