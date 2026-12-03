#!/usr/bin/env bash
set -euo pipefail

# Configure git identity for commits made inside the ephemeral container
git config --global user.name "${GIT_AUTHOR_NAME:-Pi Agent}"
git config --global user.email "${GIT_AUTHOR_EMAIL:-pi-agent@local}"
git config --global init.defaultBranch base
git config --global beads.role "${BEADS_ROLE:-maintainer}"

# Configure non-interactive HTTP credentials for Forgejo if provided
if [[ -n "${GIT_USER:-}" && -n "${GIT_TOKEN:-}" && -n "${GIT_REMOTE_BASE:-}" ]]; then
  host_part="${GIT_REMOTE_BASE#http://}"
  host_part="${host_part#https://}"
  proto="${GIT_REMOTE_BASE%%://*}"
  printf '%s://%s:%s@%s\n' "$proto" "$GIT_USER" "$GIT_TOKEN" "$host_part" > "$HOME/.git-credentials"
  chmod 600 "$HOME/.git-credentials"
  git config --global credential.helper store
fi

# Connect workspace to the shared Beads Dolt SQL server (repos are cloned on-demand per bead)
if [[ ! -d .beads && -n "${BEADS_DOLT_SERVER_HOST:-}" ]]; then
  db_name="${BEADS_DB:-gm}"
  prefix="${BEADS_PREFIX:-gm}"
  mkdir -p .beads
  chmod 700 .beads
  cat > .beads/metadata.json <<EOF
{
  "database": "dolt",
  "backend": "dolt",
  "dolt_mode": "server",
  "dolt_server_host": "${BEADS_DOLT_SERVER_HOST}",
  "dolt_server_port": ${BEADS_DOLT_SERVER_PORT:-3306},
  "dolt_server_user": "${BEADS_DOLT_SERVER_USER:-root}",
  "dolt_database": "${db_name}"
}
EOF
  printf '%s\n' "${BEADS_DOLT_SERVER_PORT:-3306}" > .beads/dolt-server.port
  # If this database doesn't exist on beads-db yet, initialize it cleanly
  if ! bd status >/dev/null 2>&1; then
    rm -rf .beads
    bd init --server \
      --server-host "${BEADS_DOLT_SERVER_HOST}" \
      --server-port "${BEADS_DOLT_SERVER_PORT:-3306}" \
      --server-user "${BEADS_DOLT_SERVER_USER:-root}" \
      --database "$db_name" \
      --prefix "$prefix" \
      --skip-agents --skip-hooks --non-interactive
  fi
fi

# Bead-driven auto-clone: if BEAD_ID is set, read Repo: from the bead and clone it before Pi starts
if [[ -n "${BEAD_ID:-}" && -d .beads ]]; then
  repo_spec="$(bd show "$BEAD_ID" --json 2>/dev/null | python3 -c '
import json, re, sys
s = sys.stdin.read()
i = s.find("[")
if i == -1: sys.exit(0)
items = json.loads(s[i:])
desc = (items[0].get("description") or "") if items else ""
m = re.search(r"^Repo:\s*([A-Za-z0-9_.:/@-]+)", desc, re.MULTILINE)
if m: print(m.group(1).rstrip("/"))
' || true)"
  if [[ -n "$repo_spec" ]]; then
    if [[ "$repo_spec" == http://* || "$repo_spec" == https://* || "$repo_spec" == git@* ]]; then
      clone_url="$repo_spec"
    elif [[ "$repo_spec" == */* ]]; then
      clone_url="${GIT_REMOTE_BASE:-http://forgejo:3000}/${repo_spec%.git}.git"
    elif [[ -n "${GIT_USER:-}" ]]; then
      clone_url="${GIT_REMOTE_BASE:-http://forgejo:3000}/${GIT_USER}/${repo_spec%.git}.git"
    else
      clone_url=""
    fi
    if [[ -n "$clone_url" ]]; then
      repo_dir="$(basename "${clone_url%.git}")"
      if [[ ! -d "./${repo_dir}/.git" ]]; then
        echo "[entrypoint] Pre-cloning ${clone_url} -> ./${repo_dir} (from bead ${BEAD_ID})..."
        git clone "$clone_url" "./${repo_dir}" || true
      fi
      # Deterministic per-repo toolchain acquisition via mise (user-space, cached in named volume)
      if command -v mise >/dev/null 2>&1 && { [[ -f "./${repo_dir}/mise.toml" ]] || [[ -f "./${repo_dir}/.mise.toml" ]] || [[ -f "./${repo_dir}/.tool-versions" ]]; }; then
        echo "[entrypoint] Installing repo toolchain via mise for ./${repo_dir}..."
        mise trust "./${repo_dir}" >/dev/null 2>&1 || true
        (cd "./${repo_dir}" && mise install --yes && mise reshim) || echo "[entrypoint] WARNING: mise install failed for ./${repo_dir}" >&2
      fi
    fi
  fi
fi

exec "$@"
