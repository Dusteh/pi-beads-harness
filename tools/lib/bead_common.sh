#!/usr/bin/env bash
# Shared helpers for bead-* tools (sourced, not executed).

_bead_lib_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

sync_forgejo() {
  if [[ "${do_sync:-true}" == "true" ]] && command -v forgejo-sync >/dev/null 2>&1; then
    local rc=0
    forgejo-sync sync || rc=$?
    if [[ "$rc" -ne 0 ]]; then
      echo "ERROR: Forgejo unreachable — forgejo-sync sync failed (exit ${rc})." >&2
      return "$rc"
    fi
  fi
}

parse_bead_meta() {
  local id="$1"
  # Optional $2: comments JSON; a "parent=<branch>" in the latest comment wins.
  # PARSE_BEAD_META_JSON=1 emits one JSON object instead of repo/parent lines.
  local has_comments=0 comments_json=""
  if [[ $# -ge 2 ]]; then
    has_comments=1
    comments_json="$2"
  fi
  local show_json deps_up_json
  show_json="$(bd show "$id" --json 2>/dev/null || echo '[]')"
  deps_up_json="$(bd dep list "$id" --direction=up --json 2>/dev/null || echo '[]')"
  SHOW_JSON="$show_json" DEPS_UP_JSON="$deps_up_json" \
    HAS_COMMENTS="$has_comments" COMMENTS_JSON="$comments_json" python3 "$_bead_lib_dir/bead_meta.py"
}

detect_root_branch() {
  local repo_dir="$1"
  if [[ -n "${ROOT_BRANCH:-}" ]]; then
    echo "$ROOT_BRANCH"
    return 0
  fi
  local ref=""
  ref="$(git -C "$repo_dir" symbolic-ref --quiet --short refs/remotes/origin/HEAD 2>/dev/null || true)"
  if [[ -z "$ref" ]] && git -C "$repo_dir" remote get-url origin >/dev/null 2>&1; then
    git -C "$repo_dir" remote set-head origin --auto >/dev/null 2>&1 || true
    ref="$(git -C "$repo_dir" symbolic-ref --quiet --short refs/remotes/origin/HEAD 2>/dev/null || true)"
  fi
  if [[ -n "$ref" ]]; then
    echo "${ref#origin/}"
    return 0
  fi
  local cand
  for cand in main base master trunk core; do
    if git -C "$repo_dir" rev-parse --verify "origin/${cand}" >/dev/null 2>&1 || git -C "$repo_dir" rev-parse --verify "${cand}" >/dev/null 2>&1; then
      echo "$cand"
      return 0
    fi
  done
  echo "base"
}

# shellcheck source=bead_workspace.sh disable=SC1091
source "${_bead_lib_dir}/bead_workspace.sh"
