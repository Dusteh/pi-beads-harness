#!/usr/bin/env bash
set -euo pipefail

# Configure git identity for commits made inside the ephemeral container
git config --global user.name "${GIT_AUTHOR_NAME:-Pi Agent}"
git config --global user.email "${GIT_AUTHOR_EMAIL:-pi-agent@local}"
git config --global init.defaultBranch base

# Configure non-interactive HTTP credentials for Forgejo if provided
if [[ -n "${GIT_USER:-}" && -n "${GIT_TOKEN:-}" && -n "${GIT_REMOTE_BASE:-}" ]]; then
  host_part="${GIT_REMOTE_BASE#http://}"
  host_part="${host_part#https://}"
  proto="${GIT_REMOTE_BASE%%://*}"
  printf '%s://%s:%s@%s\n' "$proto" "$GIT_USER" "$GIT_TOKEN" "$host_part" > "$HOME/.git-credentials"
  chmod 600 "$HOME/.git-credentials"
  git config --global credential.helper store
fi

# Clone target repository into /work when REPO_URL or REPO is provided
target_url="${REPO_URL:-}"
if [[ -z "$target_url" && -n "${REPO:-}" ]]; then
  if [[ "$REPO" == http://* || "$REPO" == https://* || "$REPO" == git@* ]]; then
    target_url="$REPO"
  else
    base_url="${GIT_REMOTE_BASE:-http://forgejo:3000}"
    base_url="${base_url%/}"
    repo_slug="${REPO%.git}"
    target_url="${base_url}/${repo_slug}.git"
  fi
fi

if [[ -n "$target_url" ]]; then
  repo_name="$(basename "${target_url%.git}")"
  clone_dir="/work/${repo_name}"
  if [[ ! -d "$clone_dir/.git" ]]; then
    echo "[entrypoint] Cloning ${target_url} -> ${clone_dir}..."
    git clone "$target_url" "$clone_dir"
  fi
  cd "$clone_dir"

  # Ensure .pi-lsp.json is available in the cloned repo root if not present
  if [[ ! -f "$clone_dir/.pi-lsp.json" && -f /work/.pi-lsp.json ]]; then
    cp /work/.pi-lsp.json "$clone_dir/.pi-lsp.json"
  fi

  # Connect bd to the shared beads-db Dolt server if not already initialized in the workspace
  if [[ ! -d "$clone_dir/.beads" && -n "${BEADS_DOLT_SERVER_HOST:-}" ]]; then
    db_name="${BEADS_DB:-${repo_name//-/_}}"
    prefix="${BEADS_PREFIX:-${repo_name:0:3}}"
    bd init --server \
      --server-host "${BEADS_DOLT_SERVER_HOST}" \
      --server-port "${BEADS_DOLT_SERVER_PORT:-3306}" \
      --server-user "${BEADS_DOLT_SERVER_USER:-root}" \
      --database "$db_name" \
      --prefix "$prefix" \
      --skip-agents --skip-hooks --non-interactive >/dev/null 2>&1 || true
  fi
fi

exec "$@"
