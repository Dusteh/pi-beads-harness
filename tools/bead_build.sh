#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'EOF'
Usage:
  bead-build start <bead-id>
  bead-build submit <bead-id> <repo-dir> <parent-branch> "<summary>" [--tests "<tests & pass/fail criteria>"] [--expected <fixture> --actual-cmd "<cmd>"] [-- <file1> <file2> ...]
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

sync_epic_branch() {
  local repo_dir="$1"
  local epic_branch="$2"
  local root_branch
  root_branch="$(detect_root_branch "$repo_dir")"
  local root_ref=""

  if git -C "$repo_dir" rev-parse --verify "origin/${root_branch}" >/dev/null 2>&1; then
    root_ref="origin/${root_branch}"
  elif git -C "$repo_dir" rev-parse --verify "${root_branch}" >/dev/null 2>&1; then
    root_ref="${root_branch}"
  else
    echo "ERROR: root branch '${root_branch}' not found in ${repo_dir}" >&2
    return 1
  fi

  if git -C "$repo_dir" rev-parse --verify "origin/${epic_branch}" >/dev/null 2>&1; then
    git -C "$repo_dir" checkout -B "$epic_branch" "origin/${epic_branch}" >/dev/null
  elif git -C "$repo_dir" rev-parse --verify "${epic_branch}" >/dev/null 2>&1; then
    git -C "$repo_dir" checkout "$epic_branch" >/dev/null
  else
    git -C "$repo_dir" checkout -B "$epic_branch" "$root_ref" >/dev/null
    if git -C "$repo_dir" remote get-url origin >/dev/null 2>&1; then
      git -C "$repo_dir" push -u origin "$epic_branch" >/dev/null
    fi
    echo "[bead-build] Created epic branch ${epic_branch} from ${root_ref}."
    return 0
  fi

  # Keep epic branch up-to-date with root branch
  if ! git -C "$repo_dir" merge-base --is-ancestor "$root_ref" "$epic_branch" >/dev/null 2>&1; then
    if git -C "$repo_dir" merge --no-edit "$root_ref" >/dev/null 2>&1; then
      if git -C "$repo_dir" remote get-url origin >/dev/null 2>&1; then
        git -C "$repo_dir" push origin "$epic_branch" >/dev/null
      fi
      echo "[bead-build] Merged ${root_ref} into ${epic_branch} to keep epic branch up to date."
    else
      git -C "$repo_dir" merge --abort >/dev/null 2>&1 || true
      start_block_reason="merge conflict syncing ${root_ref} into ${epic_branch} in ${repo_dir}."
      echo "BLOCKED: ${start_block_reason}" >&2
      return 1
    fi
  fi
}

resolve_blocked_epic() {
  local blocked_id="$1"
  local meta_json
  meta_json="$(PARSE_BEAD_META_JSON=1 parse_bead_meta "$blocked_id" 2>/dev/null || true)"
  if [[ -z "$meta_json" ]]; then
    return 0
  fi
  python3 -c 'import json, sys; print((json.loads(sys.stdin.read()).get("parent_epic") or "").strip())' <<< "$meta_json" 2>/dev/null || true
}

has_mise_config() {
  local d="$1" f
  for f in mise.toml .mise.toml .tool-versions; do
    [[ -f "${d}/${f}" ]] && return 0
  done
  return 1
}

clone_repo_into_ws() {
  local repo_spec="$1" clone_url="$2" repo_name="$3" target_dir="$4"
  if [[ -n "$clone_url" ]]; then
    git clone -q "$clone_url" "$target_dir"
  elif [[ -d "./${repo_name}/.git" ]]; then
    git clone -q "./${repo_name}" "$target_dir"
  else
    echo "ERROR: cannot resolve repo '$repo_spec'" >&2
    exit 1
  fi
  if command -v mise >/dev/null 2>&1 && has_mise_config "$target_dir"; then
    mise trust "$target_dir" >/dev/null 2>&1 || true
  fi
}

ensure_repo() {
  local ws_dir="$1" repo_spec="$2"
  local clone_url repo_name target_dir
  clone_url="$(bead_ws_resolve_clone_url "$repo_spec")"
  repo_name="$(basename "${repo_spec%.git}")"

  if [[ -z "$repo_name" || "$repo_name" == "." || "$repo_name" == ".." || "$repo_name" == "/" ]]; then
    echo "ERROR: invalid repo directory '${repo_name}' from '${repo_spec}'" >&2
    exit 1
  fi

  target_dir="${ws_dir}/${repo_name}"
  clone_repo_into_ws "$repo_spec" "$clone_url" "$repo_name" "$target_dir"
  echo "$target_dir"
}

case "$action" in
  start)
    if [[ $# -lt 1 ]]; then
      echo "ERROR: bead-build start requires <bead-id>" >&2
      exit 2
    fi
    id="$1"
    start_ok=0
    start_last_cmd=""
    start_block_reason=""
    start_cleanup() {
      local rc=$?
      trap - EXIT ERR
      if [[ "$start_ok" != 1 ]]; then
        bead_ws_cleanup build "$id" >/dev/null 2>&1 || true
        bd label remove "$id" in-progress >/dev/null 2>&1 || true
        if [[ -n "$start_block_reason" ]]; then
          bd comment "$id" "BLOCKED: ${start_block_reason}" >/dev/null 2>&1 || true
        else
          bd comment "$id" "BLOCKED: start failed: exit ${rc} at '${start_last_cmd}'" >/dev/null 2>&1 || true
        fi
        sync_forgejo
      fi
      exit "$rc"
    }
    trap 'start_last_cmd="$BASH_COMMAND"' ERR
    trap start_cleanup EXIT
    bd label add "$id" in-progress >/dev/null
    sync_forgejo

    meta="$(parse_bead_meta "$id")"
    repo_spec="$(sed -n '1p' <<< "$meta")"
    parent="$(sed -n '2p' <<< "$meta")"

    ws_dir="$(bead_ws_create build "$id")"
    repo_dir="$(ensure_repo "$ws_dir" "$repo_spec")"
    if [[ -z "$parent" ]]; then
      parent="$(detect_root_branch "$repo_dir")"
    fi
    if [[ "$parent" == bead/* ]] \
      && ! git -C "$repo_dir" rev-parse --verify "$parent" >/dev/null 2>&1 \
      && ! git -C "$repo_dir" rev-parse --verify "origin/$parent" >/dev/null 2>&1; then
      blocked_id="${parent#bead/}"
      blocked_epic="$(resolve_blocked_epic "$blocked_id")"
      if [[ -n "$blocked_epic" ]]; then
        parent="epic/${blocked_epic}"
      else
        parent="$(detect_root_branch "$repo_dir")"
      fi
    fi
    if [[ "$parent" == epic/* ]]; then
      sync_epic_branch "$repo_dir" "$parent"
    fi

    if git -C "$repo_dir" rev-parse --verify "bead/$id" >/dev/null 2>&1; then
      git -C "$repo_dir" checkout "bead/$id" >/dev/null
    elif git -C "$repo_dir" rev-parse --verify "origin/bead/$id" >/dev/null 2>&1; then
      git -C "$repo_dir" checkout -B "bead/$id" "origin/bead/$id" >/dev/null
    elif git -C "$repo_dir" rev-parse --verify "$parent" >/dev/null 2>&1; then
      git -C "$repo_dir" checkout -B "bead/$id" "$parent" >/dev/null
    elif git -C "$repo_dir" rev-parse --verify "origin/$parent" >/dev/null 2>&1; then
      git -C "$repo_dir" checkout -B "bead/$id" "origin/$parent" >/dev/null
    else
      echo "ERROR: parent branch '$parent' not found in $repo_dir" >&2
      exit 1
    fi

    epic_id=""
    if [[ "$parent" == epic/* ]]; then
      epic_id="${parent#epic/}"
    fi
    bead_ws_clone_siblings "$ws_dir" "$repo_dir" "$id" "$epic_id"

    start_ok=1
    echo "=== [bead-build] CLAIMED & CHECKED OUT ==="
    echo "bead=$id repo=$repo_dir branch=bead/$id parent=$parent"
    echo ""
    bd show "$id"
    echo ""
    bd comments "$id"
    ;;

  submit)
    if [[ $# -lt 4 ]]; then
      echo "ERROR: bead-build submit requires <bead-id> <repo-dir> <parent-branch> <summary> [--tests <criteria>] [-- <files...>]" >&2
      usage >&2
      exit 2
    fi
    id="$1"
    repo="$2"
    parent="$3"
    summary="$4"
    shift 4

    tests_note=""
    hitl_expected=""
    hitl_cmd=""
    files=()
    while [[ $# -gt 0 ]]; do
      case "$1" in
        --expected)
          if [[ $# -lt 2 ]]; then
            echo "ERROR: --expected requires an argument" >&2
            exit 2
          fi
          hitl_expected="$2"
          shift 2
          ;;
        --actual-cmd)
          if [[ $# -lt 2 ]]; then
            echo "ERROR: --actual-cmd requires an argument" >&2
            exit 2
          fi
          hitl_cmd="$2"
          shift 2
          ;;
        --tests)
          if [[ $# -lt 2 ]]; then
            echo "ERROR: --tests requires an argument" >&2
            exit 2
          fi
          tests_note="$2"
          shift 2
          ;;
        --)
          shift
          while [[ $# -gt 0 ]]; do
            files+=("$1")
            shift
          done
          ;;
        *)
          files+=("$1")
          shift
          ;;
      esac
    done

    if [[ ! -d "$repo/.git" ]]; then
      echo "ERROR: repo not found at '$repo'" >&2
      exit 1
    fi

    hitl_required=0
    if bd label list "$id" 2>/dev/null | grep -qw "hitl-required"; then
      hitl_required=1
      if [[ -z "$hitl_expected" || -z "$hitl_cmd" ]]; then
        echo "ERROR: $id is labeled hitl-required: bead-build submit requires --expected <fixture> and --actual-cmd \"<cmd>\"" >&2
        exit 2
      fi
      if command -v hitl-output-check >/dev/null 2>&1; then
        checker=(hitl-output-check)
      else
        checker=(python3 "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/hitl_output_check.py")
      fi
      rc=0
      "${checker[@]}" --expected "$hitl_expected" --actual-cmd "$hitl_cmd" --cwd "$repo" || rc=$?
      if [[ $rc -ne 0 ]]; then
        echo "ERROR: HITL output check failed (exit $rc); not committing or changing labels." >&2
        exit "$rc"
      fi
    fi

    if [[ ${#files[@]} -gt 0 ]]; then
      git -C "$repo" add "${files[@]}"
    else
      git -C "$repo" add -u
    fi

    if ! git -C "$repo" diff --cached --quiet; then
      commit_msg="$summary"
      if [[ "$summary" != "${id}:"* && "$summary" != "${id} "* ]]; then
        commit_msg="${id}: ${summary}"
      fi
      git -C "$repo" commit -m "$commit_msg"
    fi

    sha="$(git -C "$repo" rev-parse --short HEAD)"
    if git -C "$repo" remote get-url origin >/dev/null 2>&1; then
      git -C "$repo" push -u origin "bead/$id"
    fi

    comment_body="READY FOR REVIEW: branch=bead/$id parent=$parent commit=${sha}
Summary: $summary"
    if [[ -n "$tests_note" ]]; then
      comment_body="${comment_body}
Tests & Criteria: $tests_note"
    fi

    if [[ $hitl_required -eq 1 ]]; then
      comment_body="${comment_body}
HITL-EXPECTED: ${hitl_expected}
HITL-ACTUAL-CMD: ${hitl_cmd}"
    fi

    bd comment "$id" "$comment_body"
    # Add needs-review BEFORE removing in-progress so a failure never leaves the bead label-less
    if ! bd label add "$id" needs-review; then
      echo "ERROR: failed to add needs-review label to $id; keeping in-progress." >&2
      exit 1
    fi
    if ! bd label list "$id" 2>/dev/null | grep -qw "needs-review"; then
      echo "ERROR: post-condition failed: $id is missing needs-review label." >&2
      exit 1
    fi
    bd label remove "$id" in-progress || true
    sync_forgejo
    echo "READY FOR REVIEW: $id branch=bead/$id parent=$parent commit=${sha}"
    git -C "$repo" status --short
    bead_ws_cleanup build "$id"
    ;;

  *)
    echo "ERROR: unknown action '$action'" >&2
    usage >&2
    exit 2
    ;;
esac
