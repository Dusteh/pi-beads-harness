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

sync_forgejo() {
  if command -v forgejo-sync >/dev/null 2>&1; then
    forgejo-sync push || true
  fi
}

parse_bead_meta() {
  local id="$1"
  local show_json deps_up_json
  show_json="$(bd show "$id" --json 2>/dev/null || echo '[]')"
  deps_up_json="$(bd dep list "$id" --direction=up --json 2>/dev/null || echo '[]')"
  SHOW_JSON="$show_json" DEPS_UP_JSON="$deps_up_json" python3 -c '
import json, os, re, sys
def load_arr(raw):
    i = raw.find("[")
    if i == -1:
        return []
    try:
        data = json.loads(raw[i:])
        return data if isinstance(data, list) else []
    except Exception:
        return []

items = load_arr(os.environ.get("SHOW_JSON", ""))
if not items:
    sys.exit(1)
item = items[0]
bid = str(item.get("id") or "")
desc = item.get("description") or ""
repo = ""
m = re.search(r"^Repo:\s*([A-Za-z0-9_.:/@-]+)", desc, re.MULTILINE)
if m:
    repo = m.group(1).rstrip("/")

parent = ""
mb = re.search(r"^Base branch:\s*([A-Za-z0-9_./-]+)", desc, re.MULTILINE)
if mb:
    parent = mb.group(1).strip()

if not parent and (item.get("issue_type") or "").lower() == "bug":
    deps_up = load_arr(os.environ.get("DEPS_UP_JSON", ""))
    for dep in deps_up:
        dep_type = (dep.get("dependency_type") or "").lower()
        if dep_type and dep_type != "blocks":
            continue
        if (dep.get("issue_type") or "").lower() == "epic":
            continue
        dep_labels = set(dep.get("labels") or [])
        if (dep.get("status") or "").lower() != "closed" and dep.get("id") and "decomposed-parent" not in dep_labels:
            parent = "bead/" + str(dep["id"])
            break

if not parent:
    epic_id = str(item.get("parent") or "").strip()
    if not epic_id and "." in bid:
        epic_id = bid.split(".", 1)[0]
    if epic_id:
        parent = "epic/" + epic_id

print(repo)
print(parent)
'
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
      echo "BLOCKED: merge conflict syncing ${root_ref} into ${epic_branch} in ${repo_dir}." >&2
      return 1
    fi
  fi
}

ensure_repo() {
  local repo_spec="$1"
  local clone_url=""
  if [[ "$repo_spec" == http://* || "$repo_spec" == https://* || "$repo_spec" == git@* ]]; then
    clone_url="$repo_spec"
  elif [[ "$repo_spec" == */* ]]; then
    clone_url="${GIT_REMOTE_BASE:-http://forgejo:3000}/${repo_spec%.git}.git"
  elif [[ -n "${GIT_USER:-}" ]]; then
    clone_url="${GIT_REMOTE_BASE:-http://forgejo:3000}/${GIT_USER}/${repo_spec%.git}.git"
  fi
  local repo_dir
  repo_dir="$(basename "${repo_spec%.git}")"

  # Guard against running from inside the target repo (cannot wipe/reclone cwd)
  local toplevel=""
  toplevel="$(git rev-parse --show-toplevel 2>/dev/null || true)"
  if [[ -n "$toplevel" && "$(basename "$toplevel")" == "$repo_dir" ]]; then
    echo "ERROR: bead-build start must run from the workspace root (not inside ${toplevel}) so it can wipe and reclone ./${repo_dir}." >&2
    exit 2
  fi

  if [[ -z "$repo_dir" || "$repo_dir" == "." || "$repo_dir" == ".." || "$repo_dir" == "/" ]]; then
    echo "ERROR: invalid repo directory '${repo_dir}' from '${repo_spec}'" >&2
    exit 1
  fi

  if [[ -n "$clone_url" ]]; then
    if [[ -e "./${repo_dir}" ]]; then
      rm -rf "./${repo_dir}"
    fi
    git clone -q "$clone_url" "./${repo_dir}"
    if command -v mise >/dev/null 2>&1 && { [[ -f "./${repo_dir}/mise.toml" ]] || [[ -f "./${repo_dir}/.mise.toml" ]] || [[ -f "./${repo_dir}/.tool-versions" ]]; }; then
      mise trust "./${repo_dir}" >/dev/null 2>&1 || true
    fi
  elif [[ -d "./${repo_dir}/.git" ]]; then
    git -C "./${repo_dir}" fetch origin --prune >/dev/null 2>&1 || true
  else
    echo "ERROR: cannot resolve repo '$repo_spec'" >&2
    exit 1
  fi
  echo "./${repo_dir}"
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
    start_cleanup() {
      local rc=$?
      trap - EXIT ERR
      if [[ "$start_ok" != 1 ]]; then
        bd label remove "$id" in-progress >/dev/null 2>&1 || true
        bd comment "$id" "BLOCKED: start failed: exit ${rc} at '${start_last_cmd}'" >/dev/null 2>&1 || true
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

    repo_dir="$(ensure_repo "$repo_spec")"
    if [[ -z "$parent" ]]; then
      parent="$(detect_root_branch "$repo_dir")"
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
    ;;

  *)
    echo "ERROR: unknown action '$action'" >&2
    usage >&2
    exit 2
    ;;
esac
