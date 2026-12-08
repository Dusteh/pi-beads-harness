#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'EOF'
Usage:
  bead-reset-retry [bead-id]

Resets a stuck/orphaned in-progress bead back to ready state:
  - If <bead-id> is omitted, auto-selects the sole in-progress bead (fails if 0 or >1).
  - Refuses to act on a bead not labeled in-progress or on protected branches (base, main, epic/*).
  - Discards uncommitted edits (git checkout -- . && git clean -fd), switches to <parent-branch>,
    deletes local bead/<id> (if present), and removes the in-progress label.
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

if [[ $# -gt 1 ]]; then
  echo "ERROR: expected at most 1 argument (<bead-id>)" >&2
  usage >&2
  exit 2
fi

_bead_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/bead_common.sh disable=SC1091
source "${_bead_dir}/lib/bead_common.sh"
# shellcheck source=lib/bead_workspace.sh disable=SC1091
source "${_bead_dir}/lib/bead_workspace.sh"

is_protected_branch() {
  local b="$1"
  case "$b" in
    base|main|master|epic/*) return 0 ;;
    *) return 1 ;;
  esac
}

list_in_progress_ids() {
  local raw
  raw="$(bd list --label in-progress --json 2>/dev/null || echo '[]')"
  RAW_JSON="$raw" python3 - <<'PY'
import json, os
raw = os.environ.get("RAW_JSON", "")
i = raw.find("[")
data = []
if i != -1:
    try:
        parsed = json.loads(raw[i:])
        if isinstance(parsed, list):
            data = parsed
    except ValueError:
        pass
for item in data:
    bid = str(item.get("id") or "").strip()
    if bid:
        print(bid)
PY
}

has_in_progress_label() {
  local id="$1"
  local raw
  raw="$(bd show "$id" --json 2>/dev/null || echo '[]')"
  RAW_JSON="$raw" TARGET_ID="$id" python3 - <<'PY'
import json, os, sys
raw = os.environ.get("RAW_JSON", "")
target = os.environ.get("TARGET_ID", "")
i = raw.find("[")
data = []
if i != -1:
    try:
        parsed = json.loads(raw[i:])
        if isinstance(parsed, list):
            data = parsed
    except ValueError:
        pass
for item in data:
    if str(item.get("id") or "") == target:
        labels = item.get("labels") or []
        sys.exit(0 if "in-progress" in labels else 1)
sys.exit(2)
PY
}

resolve_local_repo() {
  local repo_spec="$1"
  if [[ -z "$repo_spec" ]]; then
    return 1
  fi
  if [[ -d "${repo_spec}/.git" ]]; then
    echo "$repo_spec"
    return 0
  fi
  local repo_name
  repo_name="$(basename "${repo_spec%.git}")"
  if [[ -z "$repo_name" || "$repo_name" == "." || "$repo_name" == ".." || "$repo_name" == "/" ]]; then
    return 1
  fi
  if [[ -d "./${repo_name}/.git" ]]; then
    echo "./${repo_name}"
    return 0
  fi
  local toplevel=""
  toplevel="$(git rev-parse --show-toplevel 2>/dev/null || true)"
  if [[ -n "$toplevel" && "$(basename "$toplevel")" == "$repo_name" ]]; then
    echo "$toplevel"
    return 0
  fi
  return 1
}

id="${1:-}"
if [[ -z "$id" ]]; then
  mapfile -t in_progress_ids < <(list_in_progress_ids)
  if [[ ${#in_progress_ids[@]} -eq 0 ]]; then
    echo "ERROR: no in-progress beads found; nothing to reset." >&2
    exit 1
  fi
  if [[ ${#in_progress_ids[@]} -gt 1 ]]; then
    echo "ERROR: multiple in-progress beads found (${in_progress_ids[*]}); pass an explicit <bead-id>." >&2
    exit 1
  fi
  id="${in_progress_ids[0]}"
fi

if is_protected_branch "$id"; then
  echo "ERROR: refusing to delete or reset protected branch name '${id}'." >&2
  exit 1
fi

rc=0
has_in_progress_label "$id" || rc=$?
if [[ "$rc" -eq 2 ]]; then
  echo "ERROR: bead '${id}' not found." >&2
  exit 1
elif [[ "$rc" -ne 0 ]]; then
  echo "ERROR: bead '${id}' is not labeled in-progress; refusing to reset." >&2
  exit 1
fi

meta="$(parse_bead_meta "$id")"
repo_spec="$(sed -n '1p' <<< "$meta")"
parent="$(sed -n '2p' <<< "$meta")"

# Discard any orphaned ephemeral build workspace for this bead first.
cleaned_ws="$(bead_ws_lookup build "$id" || true)"
bead_ws_cleanup build "$id"
cleaned_ws="${cleaned_ws:-none}"

repo_dir="$(resolve_local_repo "$repo_spec" || true)"
deleted_branch="none"

if [[ -n "$repo_dir" ]]; then
  if [[ -z "$parent" ]]; then
    parent="$(detect_root_branch "$repo_dir")"
  fi

  bead_branch="bead/${id}"
  if is_protected_branch "$bead_branch" || [[ "$bead_branch" != bead/* ]] || [[ "$bead_branch" == "$parent" ]]; then
    echo "ERROR: refusing to delete protected or parent branch '${bead_branch}'." >&2
    exit 1
  fi

  git -C "$repo_dir" reset --quiet HEAD -- . >/dev/null 2>&1 || true
  git -C "$repo_dir" checkout -- .
  git -C "$repo_dir" clean -fd

  if git -C "$repo_dir" rev-parse --verify "$parent" >/dev/null 2>&1; then
    git -C "$repo_dir" checkout "$parent" >/dev/null
  elif git -C "$repo_dir" rev-parse --verify "origin/${parent}" >/dev/null 2>&1; then
    git -C "$repo_dir" checkout -B "$parent" "origin/${parent}" >/dev/null
  elif [[ "$parent" == epic/* ]]; then
    fallback_root="$(detect_root_branch "$repo_dir")"
    if git -C "$repo_dir" rev-parse --verify "$fallback_root" >/dev/null 2>&1; then
      parent="$fallback_root"
      git -C "$repo_dir" checkout "$parent" >/dev/null
    else
      echo "ERROR: parent branch '${parent}' (and fallback '${fallback_root}') not found in ${repo_dir}." >&2
      exit 1
    fi
  else
    echo "ERROR: parent branch '${parent}' not found in ${repo_dir}." >&2
    exit 1
  fi

  if git -C "$repo_dir" show-ref --verify --quiet "refs/heads/${bead_branch}"; then
    git -C "$repo_dir" branch -D "$bead_branch" >/dev/null
    deleted_branch="$bead_branch"
  fi
else
  repo_dir="none"
  parent="${parent:-none}"
fi

bd label remove "$id" in-progress >/dev/null
sync_forgejo

echo "=== [bead-reset-retry] RESET COMPLETE ==="
echo "bead=${id} repo=${repo_dir} parent=${parent} deleted_branch=${deleted_branch} cleaned_workspace=${cleaned_ws}"
