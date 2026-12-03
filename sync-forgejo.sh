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
GIT_TOKEN="$(read_env GIT_TOKEN)"

if [[ -z "$GIT_USER" || -z "$GIT_TOKEN" || "$GIT_TOKEN" == "replace-with-forgejo-token" ]]; then
  echo "GIT_USER and GIT_TOKEN must be configured in $ENV_FILE." >&2
  exit 1
fi

API_BASE="http://127.0.0.1:${FORGEJO_HTTP_PORT}/api/v1"

if [[ $# -lt 1 ]]; then
  echo "Usage: $0 <local-repo-path> [local-repo-path...]" >&2
  exit 1
fi

for repo_path in "$@"; do
  if [[ ! -d "$repo_path/.git" ]]; then
    echo "[SKIP] Not a git repo: $repo_path" >&2
    continue
  fi
  name="$(basename "$repo_path")"
  echo "=== $name ($repo_path) ==="

  # Create repo on Forgejo via API (409 = already exists)
  http_code="$(curl -sS -o /tmp/forgejo_resp.json -w '%{http_code}' \
    -X POST "${API_BASE}/user/repos" \
    -H "Authorization: token ${GIT_TOKEN}" \
    -H "Content-Type: application/json" \
    -d "{\"name\":\"${name}\",\"private\":true,\"auto_init\":false,\"default_branch\":\"base\"}")"

  if [[ "$http_code" == "201" ]]; then
    echo "  Created Forgejo repo: ${GIT_USER}/${name}"
  elif [[ "$http_code" == "409" ]]; then
    echo "  Forgejo repo already exists: ${GIT_USER}/${name}"
  else
    echo "  [ERR] Forgejo API returned HTTP $http_code: $(cat /tmp/forgejo_resp.json)" >&2
    exit 1
  fi

  remote_url="http://127.0.0.1:${FORGEJO_HTTP_PORT}/${GIT_USER}/${name}.git"
  push_url="http://${GIT_USER}:${GIT_TOKEN}@127.0.0.1:${FORGEJO_HTTP_PORT}/${GIT_USER}/${name}.git"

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
  echo "  Pushed: ${branches[*]}"
done

rm -f /tmp/forgejo_resp.json
