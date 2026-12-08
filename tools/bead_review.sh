#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'EOF'
Usage:
  bead-review start <bead-id>
  bead-review pass <bead-id> <repo-dir> <parent-branch> "<findings>"
  bead-review hitl <bead-id> <repo-dir> <parent-branch> "<findings>" [--steps "<numbered manual test steps>"] [--attach <file> ...] [--force]
  bead-review fail <bead-id> <repo-dir> "<findings>" "<filed-bug-ids>"
EOF
}

if [[ $# -lt 1 || "$1" == "-h" || "$1" == "--help" ]]; then
  usage
  exit 0
fi

action="$1"
shift
_bead_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/bead_common.sh disable=SC1091
source "${_bead_dir}/lib/bead_common.sh"
# shellcheck source=lib/bead_review_cmds.sh disable=SC1091
source "${_bead_dir}/lib/bead_review_cmds.sh"

case "$action" in
  start)
    if [[ $# -lt 1 ]]; then
      echo "ERROR: bead-review start requires <bead-id>" >&2
      exit 2
    fi
    id="$1"
    labels="$(bd label list "$id" 2>/dev/null || true)"
    if ! grep -qw "needs-review" <<< "$labels"; then
      echo "PROTOCOL VIOLATION: $id is missing the needs-review label."
      exit 2
    fi

    comments_json="$(bd comments "$id" --json 2>/dev/null || echo '[]')"
    meta="$(parse_bead_meta "$id" "$comments_json")"
    repo_spec="$(sed -n '1p' <<< "$meta")"
    parent="$(sed -n '2p' <<< "$meta")"
    repo_name="$(basename "${repo_spec%.git}")"
    if [[ -z "$repo_name" || "$repo_name" == "." || "$repo_name" == ".." || "$repo_name" == "/" ]]; then
      echo "ERROR: invalid repo directory '${repo_name}' from '${repo_spec}'" >&2
      exit 1
    fi
    clone_url="$(bead_ws_resolve_clone_url "$repo_spec")"
    if [[ -z "$clone_url" ]]; then
      echo "ERROR: cannot resolve clone URL for '${repo_spec}'" >&2
      exit 1
    fi

    start_ok=0
    start_cleanup() {
      local rc=$?
      trap - EXIT
      if [[ "$start_ok" != 1 ]]; then
        bead_ws_cleanup review "$id" >/dev/null 2>&1 || true
      fi
      exit "$rc"
    }
    trap start_cleanup EXIT

    ws_dir="$(bead_ws_create review "$id")"
    repo_dir="${ws_dir}/${repo_name}"
    git clone -q "$clone_url" "$repo_dir"

    if [[ -z "$parent" ]]; then
      parent="$(detect_root_branch "$repo_dir")"
    fi

    epic_id=""
    if [[ "$parent" == epic/* ]]; then
      epic_id="${parent#epic/}"
    fi

    is_decomposed_parent=false
    if grep -qw "decomposed-parent" <<< "$labels"; then
      is_decomposed_parent=true
    fi

    if [[ "$is_decomposed_parent" == "true" ]]; then
      if git -C "$repo_dir" rev-parse --verify "origin/$parent" >/dev/null 2>&1; then
        git -C "$repo_dir" checkout -B "$parent" "origin/$parent" >/dev/null
      else
        git -C "$repo_dir" checkout "$parent" >/dev/null
      fi
      bead_ws_clone_siblings "$ws_dir" "$repo_dir" "$id" "$epic_id"
      start_ok=1
      echo "=== [bead-review] DECOMPOSED PARENT VALIDATION (children merged into $parent) ==="
      echo "bead=$id repo=$repo_dir branch=$parent parent=$parent decomposed_parent=true"
      echo ""
      bd show "$id"
      echo ""
      bd comments "$id"
      echo ""
      if bead-verify "$id" --repo-dir "$repo_dir"; then
        echo ""
        echo "=== [bead-review] VERIFY PASSED (exit=0) ==="
        echo "=== RECENT COMMITS ON $parent ==="
        git -C "$repo_dir" log --oneline -n 10
      else
        vrc=$?
        echo ""
        echo "=== [bead-review] VERIFY FAILED (exit=$vrc) — FILE P0 BUG(S) BLOCKING $id ==="
      fi
      exit 0
    fi

    if git -C "$repo_dir" rev-parse --verify "origin/bead/$id" >/dev/null 2>&1; then
      git -C "$repo_dir" checkout -B "bead/$id" "origin/bead/$id" >/dev/null
    elif git -C "$repo_dir" rev-parse --verify "bead/$id" >/dev/null 2>&1; then
      git -C "$repo_dir" checkout "bead/$id" >/dev/null
    else
      echo "PROTOCOL VIOLATION: branch bead/$id does not exist in $repo_dir."
      exit 2
    fi

    bead_ws_clone_siblings "$ws_dir" "$repo_dir" "$id" "$epic_id"
    start_ok=1

    echo "=== [bead-review] CONTEXT ==="
    echo "bead=$id repo=$repo_dir branch=bead/$id parent=$parent"
    echo ""
    bd show "$id"
    echo ""
    bd comments "$id"
    echo ""
    if bead-verify "$id" --repo-dir "$repo_dir"; then
      parent_ref="$parent"
      if git -C "$repo_dir" rev-parse --verify "origin/$parent" >/dev/null 2>&1; then
        parent_ref="origin/$parent"
      fi
      echo ""
      echo "=== [bead-review] VERIFY PASSED (exit=0) ==="
      echo "=== DIFF STAT ($parent_ref...HEAD) ==="
      git -C "$repo_dir" diff --stat "$parent_ref...HEAD"
      echo "=== DIFF ($parent_ref...HEAD) ==="
      git -C "$repo_dir" diff "$parent_ref...HEAD" | head -n 400
    else
      vrc=$?
      echo ""
      echo "=== [bead-review] VERIFY FAILED (exit=$vrc) — SKIP DIFF REVIEW AND FILE P0 BUG(S) ==="
    fi
    ;;

  pass)
    if [[ $# -lt 4 ]]; then
      echo "ERROR: bead-review pass requires <bead-id> <repo-dir> <parent-branch> <findings>" >&2
      usage >&2
      exit 2
    fi
    id="$1"
    repo="$2"
    parent="$3"
    shift 3
    findings="$*"

    if [[ ! -d "$repo/.git" ]]; then
      echo "ERROR: repo not found at '$repo'" >&2
      exit 1
    fi

    labels="$(bd label list "$id" 2>/dev/null || true)"
    if git -C "$repo" remote get-url origin >/dev/null 2>&1; then
      git -C "$repo" fetch origin --prune >/dev/null 2>&1 || true
    fi
    if git -C "$repo" rev-parse --verify "$parent" >/dev/null 2>&1; then
      git -C "$repo" checkout "$parent"
      if git -C "$repo" rev-parse --verify "origin/$parent" >/dev/null 2>&1; then
        git -C "$repo" merge --ff-only "origin/$parent" >/dev/null 2>&1 || true
      fi
    elif git -C "$repo" rev-parse --verify "origin/$parent" >/dev/null 2>&1; then
      git -C "$repo" checkout -B "$parent" "origin/$parent"
    else
      echo "ERROR: parent branch '$parent' not found in '$repo'" >&2
      exit 1
    fi

    # Keep epic branch up-to-date with root branch before merging
    if [[ "$parent" == epic/* ]]; then
      root_branch="$(detect_root_branch "$repo")"
      root_ref=""
      if git -C "$repo" rev-parse --verify "origin/${root_branch}" >/dev/null 2>&1; then
        root_ref="origin/${root_branch}"
      elif git -C "$repo" rev-parse --verify "${root_branch}" >/dev/null 2>&1; then
        root_ref="${root_branch}"
      fi
      # Skip sync when bead/<id> already contains root: the bead merge brings it in.
      if [[ -n "$root_ref" ]] \
        && ! git -C "$repo" merge-base --is-ancestor "$root_ref" "$parent" >/dev/null 2>&1 \
        && ! git -C "$repo" merge-base --is-ancestor "$root_ref" "bead/$id" >/dev/null 2>&1; then
        if ! git -C "$repo" merge --no-edit "$root_ref" >/dev/null 2>&1; then
          git -C "$repo" merge --abort >/dev/null 2>&1 || true
          echo "ERROR: merge conflict syncing ${root_ref} into ${parent}" >&2
          exit 1
        fi
      fi
    fi

    if grep -qw "decomposed-parent" <<< "$labels"; then
      sha="$(git -C "$repo" rev-parse --short HEAD)"
      bd comment "$id" "REVIEW PASSED (decomposed parent verified on $parent, commit=${sha}): $findings"
      bd label remove "$id" needs-review || true
      bd label remove "$id" decomposed-parent || true
      bd close "$id"
      sync_forgejo
      bead_ws_cleanup review "$id"
      echo "REVIEW PASSED: decomposed parent $id verified on $parent (commit=${sha}) and closed."
      exit 0
    fi

    git -C "$repo" merge --no-ff "bead/$id" -m "Merge bead/$id into $parent"
    sha="$(git -C "$repo" rev-parse --short HEAD)"

    if git -C "$repo" remote get-url origin >/dev/null 2>&1; then
      git -C "$repo" push origin "$parent"
      git -C "$repo" push origin --delete "bead/$id" || true
    fi
    git -C "$repo" branch -d "bead/$id" || true

    bd comment "$id" "REVIEW PASSED: merged bead/$id into $parent commit=${sha} | Findings: $findings"
    bd label remove "$id" needs-review || true
    bd close "$id"
    sync_forgejo
    bead_ws_cleanup review "$id"
    echo "REVIEW PASSED: $id merged into $parent (commit=${sha}) and closed."
    ;;

  hitl)
    cmd_hitl "$@"
    ;;

  fail)
    cmd_fail "$@"
    ;;

  *)
    echo "ERROR: unknown action '$action'" >&2
    usage >&2
    exit 2
    ;;
esac
