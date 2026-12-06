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

    show_json="$(bd show "$id" --json 2>/dev/null || echo '[]')"
    comments_json="$(bd comments "$id" --json 2>/dev/null || echo '[]')"
    deps_up_json="$(bd dep list "$id" --direction=up --json 2>/dev/null || echo '[]')"
    meta="$(SHOW_JSON="$show_json" COMMENTS_JSON="$comments_json" DEPS_UP_JSON="$deps_up_json" python3 -c '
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
desc = item.get("description") or ""
repo = ""
m = re.search(r"^Repo:\s*([A-Za-z0-9_.:/@-]+)", desc, re.MULTILINE)
if m:
    repo = m.group(1).rstrip("/")

parent = ""
comments = load_arr(os.environ.get("COMMENTS_JSON", "")) or (item.get("comments") or [])
for c in reversed(comments):
    txt = c.get("text") or c.get("body") or ""
    mp = re.search(r"\bparent=([A-Za-z0-9_./-]+)", txt)
    if mp:
        parent = mp.group(1)
        break
if not parent:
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
    bid = str(item.get("id") or "")
    epic_id = str(item.get("parent") or "").strip()
    if not epic_id and "." in bid:
        epic_id = bid.split(".", 1)[0]
    if epic_id:
        parent = "epic/" + epic_id
print(repo)
print(parent)
')"
    repo_spec="$(sed -n '1p' <<< "$meta")"
    parent="$(sed -n '2p' <<< "$meta")"
    repo_name="$(basename "${repo_spec%.git}")"
    toplevel="$(git rev-parse --show-toplevel 2>/dev/null || true)"
    if [[ -n "$toplevel" && "$(basename "$toplevel")" == "$repo_name" ]]; then
      repo_dir="$toplevel"
      git -C "$repo_dir" fetch origin --prune >/dev/null 2>&1 || true
    else
      repo_dir="./${repo_name}"
      if [[ -d "${repo_dir}/.git" ]]; then
        git -C "$repo_dir" fetch origin --prune >/dev/null 2>&1 || true
      else
        if [[ "$repo_spec" == http://* || "$repo_spec" == https://* || "$repo_spec" == git@* ]]; then
          clone_url="$repo_spec"
        else
          clone_url="${GIT_REMOTE_BASE:-http://forgejo:3000}/${repo_spec%.git}.git"
        fi
        git clone -q "$clone_url" "$repo_dir"
      fi
    fi

    if [[ -z "$parent" ]]; then
      parent="$(detect_root_branch "$repo_dir")"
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
