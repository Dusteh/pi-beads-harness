#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="$SCRIPT_DIR/.env"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "Missing $ENV_FILE — run ./setup.sh first." >&2
  exit 1
fi

read_env() {
  grep -E "^$1=" "$ENV_FILE" | tail -n 1 | cut -d= -f2- || true
}

FORGEJO_HTTP_PORT="$(read_env FORGEJO_HTTP_PORT)"
FORGEJO_HTTP_PORT="${FORGEJO_HTTP_PORT:-3030}"
GIT_USER="$(read_env GIT_USER)"
GIT_ORG="$(read_env GIT_ORG)"
GIT_ORG="${GIT_ORG:-llm_org}"
GIT_TOKEN="$(read_env GIT_TOKEN)"

if [[ -z "$GIT_USER" || -z "$GIT_TOKEN" || "$GIT_TOKEN" == "replace-with-forgejo-token" ]]; then
  echo "GIT_USER and GIT_TOKEN must be configured in $ENV_FILE." >&2
  exit 1
fi

API_BASE="http://127.0.0.1:${FORGEJO_HTTP_PORT}/api/v1"

INIT_ORG_ONLY=false
if [[ "${1:-}" == "--init-org" ]]; then
  INIT_ORG_ONLY=true
  shift
fi

if [[ "$INIT_ORG_ONLY" == "false" && $# -lt 1 ]]; then
  echo "Usage: $0 [--init-org] <local-repo-path> [local-repo-path...]" >&2
  exit 1
fi

# Always ensure the target organization and its default labels exist before creating/syncing repos
python3 "$SCRIPT_DIR/tools/forgejo_sync.py" init-org \
  --org "$GIT_ORG" \
  --url "http://127.0.0.1:${FORGEJO_HTTP_PORT}" \
  --token "$GIT_TOKEN"

if [[ "$INIT_ORG_ONLY" == "true" && $# -eq 0 ]]; then
  exit 0
fi

for repo_path in "$@"; do
  if [[ ! -d "$repo_path/.git" ]]; then
    echo "[SKIP] Not a git repo: $repo_path" >&2
    continue
  fi
  name="$(basename "$(cd "$repo_path" && pwd)")"
  echo "=== ${GIT_ORG}/${name} ($repo_path) ==="

  # Create repo under the Forgejo organization via API (409 = already exists)
  http_code="$(curl -sS -o /tmp/forgejo_resp.json -w '%{http_code}' \
    -X POST "${API_BASE}/orgs/${GIT_ORG}/repos" \
    -H "Authorization: token ${GIT_TOKEN}" \
    -H "Content-Type: application/json" \
    -d "{\"name\":\"${name}\",\"private\":true,\"auto_init\":false,\"default_branch\":\"base\"}")"

  if [[ "$http_code" == "201" ]]; then
    echo "  Created Forgejo repo: ${GIT_ORG}/${name}"
  elif [[ "$http_code" == "409" ]]; then
    echo "  Forgejo repo already exists: ${GIT_ORG}/${name}"
  else
    echo "  [ERR] Forgejo API returned HTTP $http_code: $(cat /tmp/forgejo_resp.json)" >&2
    exit 1
  fi

  remote_url="http://127.0.0.1:${FORGEJO_HTTP_PORT}/${GIT_ORG}/${name}.git"
  push_url="http://${GIT_USER}:${GIT_TOKEN}@127.0.0.1:${FORGEJO_HTTP_PORT}/${GIT_ORG}/${name}.git"

  if git -C "$repo_path" remote get-url forgejo >/dev/null 2>&1; then
    git -C "$repo_path" remote set-url forgejo "$remote_url"
  else
    git -C "$repo_path" remote add forgejo "$remote_url"
  fi
  echo "  Remote 'forgejo' -> $remote_url"

  # Push base (and any bead/* branches if present) using token without persisting token in .git/config
  branches=(base)
  while IFS= read -r b; do
    [[ -n "$b" ]] && branches+=("$b")
  done < <(git -C "$repo_path" branch --list 'bead/*' --format='%(refname:short)')

  git -C "$repo_path" push "$push_url" "${branches[@]}"
  # Update forgejo/base tracking ref and default base upstream to forgejo/base (preserves any existing origin remote)
  git -C "$repo_path" fetch -q "$push_url" "refs/heads/base:refs/remotes/forgejo/base" || true
  if git -C "$repo_path" show-ref --verify --quiet refs/heads/base && git -C "$repo_path" show-ref --verify --quiet refs/remotes/forgejo/base; then
    git -C "$repo_path" branch --set-upstream-to=forgejo/base base >/dev/null 2>&1 || true
  fi
  echo "  Pushed: ${branches[*]}"
done

rm -f /tmp/forgejo_resp.json
