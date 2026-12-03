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

# Connect /work to the shared Beads Dolt SQL server (repos are cloned on-demand per bead)
if [[ ! -d /work/.beads && -n "${BEADS_DOLT_SERVER_HOST:-}" ]]; then
  db_name="${BEADS_DB:-beads}"
  prefix="${BEADS_PREFIX:-bd}"
  bd init --server \
    --server-host "${BEADS_DOLT_SERVER_HOST}" \
    --server-port "${BEADS_DOLT_SERVER_PORT:-3306}" \
    --server-user "${BEADS_DOLT_SERVER_USER:-root}" \
    --database "$db_name" \
    --prefix "$prefix" \
    --skip-agents --skip-hooks --non-interactive >/dev/null 2>&1 || true
fi

exec "$@"
