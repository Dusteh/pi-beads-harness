#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'EOF'
Usage:
  bead-hitl <pass|fail|retry|review|decompose> <bead-id> [--source-comment <fj-comment-id>] [--no-sync] [notes...]

Actions:
  pass       Merge bead/<id> into <parent-branch>, push, delete bead/<id>, and close <bead-id>
  fail       File a P0 bug bead blocking <bead-id> and move <bead-id> back to needs-review
  retry      Return <bead-id> to the ready build queue (preserves decomposed-once)
  review     Move <bead-id> from needs-hitl to needs-review
  decompose  Move <bead-id> from needs-hitl to needs-decompose
EOF
}

if [[ $# -lt 1 || "$1" == "-h" || "$1" == "--help" ]]; then
  usage
  exit 0
fi

action="$1"
shift

if [[ $# -lt 1 ]]; then
  echo "ERROR: bead-hitl ${action} requires <bead-id>" >&2
  usage >&2
  exit 2
fi

id="$1"
shift

source_comment=""
do_sync=true
note_parts=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --source-comment)
      if [[ $# -lt 2 ]]; then
        echo "ERROR: --source-comment requires an argument" >&2
        exit 2
      fi
      source_comment="$2"
      shift 2
      ;;
    --no-sync)
      do_sync=false
      shift
      ;;
    --)
      shift
      while [[ $# -gt 0 ]]; do
        note_parts+=("$1")
        shift
      done
      ;;
    *)
      note_parts+=("$1")
      shift
      ;;
  esac
done

notes="${note_parts[*]:-}"
marker=""
if [[ -n "$source_comment" ]]; then
  marker=$'\n\n'"<!-- fj-comment: ${source_comment} -->"
fi

sync_forgejo() {
  if [[ "$do_sync" == "true" ]] && command -v forgejo-sync >/dev/null 2>&1; then
    forgejo-sync push || true
  fi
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

labels="$(bd label list "$id" 2>/dev/null || true)"
if ! grep -qw "needs-hitl" <<< "$labels"; then
  echo "ERROR: $id is not labeled needs-hitl." >&2
  exit 2
fi

show_json="$(bd show "$id" --json 2>/dev/null || echo '[]')"
comments_json="$(bd comments "$id" --json 2>/dev/null || echo '[]')"
deps_up_json="$(bd dep list "$id" --direction=up --json 2>/dev/null || echo '[]')"
meta_json="$(SHOW_JSON="$show_json" COMMENTS_JSON="$comments_json" DEPS_UP_JSON="$deps_up_json" python3 -c '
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

parent_branch = ""
comments = load_arr(os.environ.get("COMMENTS_JSON", "")) or (item.get("comments") or [])
for c in reversed(comments):
    txt = c.get("text") or c.get("body") or ""
    mp = re.search(r"\bparent=([A-Za-z0-9_./-]+)", txt)
    if mp:
        parent_branch = mp.group(1)
        break
if not parent_branch:
    mb = re.search(r"^Base branch:\s*([A-Za-z0-9_./-]+)", desc, re.MULTILINE)
    if mb:
        parent_branch = mb.group(1).strip()
if not parent_branch and (item.get("issue_type") or "").lower() == "bug":
    deps_up = load_arr(os.environ.get("DEPS_UP_JSON", ""))
    for dep in deps_up:
        dep_type = (dep.get("dependency_type") or "").lower()
        if dep_type and dep_type != "blocks":
            continue
        if (dep.get("issue_type") or "").lower() == "epic":
            continue
        dep_labels = set(dep.get("labels") or [])
        if (dep.get("status") or "").lower() != "closed" and dep.get("id") and "decomposed-parent" not in dep_labels:
            parent_branch = "bead/" + str(dep["id"])
            break
if not parent_branch:
    epic_id = str(item.get("parent") or "").strip()
    if not epic_id and "." in bid:
        epic_id = bid.split(".", 1)[0]
    if epic_id:
        parent_branch = "epic/" + epic_id

parent_epic = str(item.get("parent") or "").strip()
if not parent_epic and "." in bid:
    parent_epic = bid.split(".", 1)[0]

target_files = ""
mt = re.search(r"^Target files:\s*(.+)$", desc, re.MULTILINE)
if mt:
    target_files = mt.group(1).strip()

verify_cmd = ""
mv = re.search(r"^Verify:\s*(.+)$", desc, re.MULTILINE)
if mv:
    verify_cmd = mv.group(1).strip()

print(json.dumps({
    "repo": repo,
    "parent_branch": parent_branch,
    "parent_epic": parent_epic,
    "target_files": target_files,
    "verify_cmd": verify_cmd,
    "title": item.get("title") or "",
}))
')"

read_meta() {
  python3 -c 'import json, sys; print(json.loads(sys.argv[1]).get(sys.argv[2], ""))' "$meta_json" "$1"
}

repo_spec="$(read_meta repo)"
parent_branch="$(read_meta parent_branch)"
parent_epic="$(read_meta parent_epic)"
target_files="$(read_meta target_files)"
verify_cmd="$(read_meta verify_cmd)"

TMP_CLONE_DIR=""
cleanup_tmp() {
  if [[ -n "$TMP_CLONE_DIR" && -d "$TMP_CLONE_DIR" ]]; then
    rm -rf "$TMP_CLONE_DIR"
  fi
}
trap cleanup_tmp EXIT

resolve_repo_dir() {
  local spec="$1"
  local repo_name
  repo_name="$(basename "${spec%.git}")"
  if [[ -n "$repo_name" && -d "./${repo_name}/.git" ]]; then
    git -C "./${repo_name}" fetch origin --prune >/dev/null 2>&1 || true
    echo "./${repo_name}"
    return 0
  fi

  local clone_url=""
  if [[ "$spec" == http://* || "$spec" == https://* || "$spec" == git@* ]]; then
    clone_url="$spec"
  elif [[ "$spec" == */* ]]; then
    clone_url="${GIT_REMOTE_BASE:-http://forgejo:3000}/${spec%.git}.git"
  elif [[ -n "${GIT_USER:-}" && -n "$spec" ]]; then
    clone_url="${GIT_REMOTE_BASE:-http://forgejo:3000}/${GIT_USER}/${spec%.git}.git"
  fi

  if [[ -z "$clone_url" ]]; then
    echo "ERROR: cannot resolve Repo: '${spec}' for bead ${id}" >&2
    return 1
  fi

  TMP_CLONE_DIR="$(mktemp -d)"
  git clone -q "$clone_url" "${TMP_CLONE_DIR}/${repo_name}"
  echo "${TMP_CLONE_DIR}/${repo_name}"
}

case "$action" in
  pass)
    repo_dir="$(resolve_repo_dir "$repo_spec")"
    if [[ -z "$parent_branch" ]]; then
      parent_branch="$(detect_root_branch "$repo_dir")"
    fi

    if git -C "$repo_dir" rev-parse --verify "$parent_branch" >/dev/null 2>&1; then
      git -C "$repo_dir" checkout "$parent_branch" >/dev/null
    elif git -C "$repo_dir" rev-parse --verify "origin/$parent_branch" >/dev/null 2>&1; then
      git -C "$repo_dir" checkout -B "$parent_branch" "origin/$parent_branch" >/dev/null
    else
      bd comment "$id" "HITL PASS BLOCKED: parent branch '${parent_branch}' does not exist in ${repo_spec}.${marker}"
      sync_forgejo
      echo "ERROR: parent branch '${parent_branch}' does not exist in ${repo_spec}." >&2
      exit 1
    fi

    if git -C "$repo_dir" remote get-url origin >/dev/null 2>&1; then
      git -C "$repo_dir" fetch origin "$parent_branch" >/dev/null 2>&1 || true
      git -C "$repo_dir" merge --ff-only "origin/$parent_branch" >/dev/null 2>&1 || true
    fi

    # Keep epic branch up-to-date with root branch before merging
    if [[ "$parent_branch" == epic/* ]]; then
      root_branch="$(detect_root_branch "$repo_dir")"
      root_ref=""
      if git -C "$repo_dir" rev-parse --verify "origin/${root_branch}" >/dev/null 2>&1; then
        root_ref="origin/${root_branch}"
      elif git -C "$repo_dir" rev-parse --verify "${root_branch}" >/dev/null 2>&1; then
        root_ref="${root_branch}"
      fi
      # Skip sync when bead/<id> already contains root: the bead merge brings it in.
      if [[ -n "$root_ref" ]] \
        && ! git -C "$repo_dir" merge-base --is-ancestor "$root_ref" "$parent_branch" >/dev/null 2>&1 \
        && ! git -C "$repo_dir" merge-base --is-ancestor "$root_ref" "bead/$id" >/dev/null 2>&1 \
        && ! git -C "$repo_dir" merge-base --is-ancestor "$root_ref" "origin/bead/$id" >/dev/null 2>&1; then
        if ! git -C "$repo_dir" merge --no-edit "$root_ref" >/dev/null 2>&1; then
          git -C "$repo_dir" merge --abort >/dev/null 2>&1 || true
          bd comment "$id" "HITL PASS BLOCKED (merge conflict syncing ${root_ref} into ${parent_branch}): resolve conflicts on ${parent_branch} before merging bead/$id.${marker}"
          sync_forgejo
          echo "ERROR: merge conflict syncing ${root_ref} into ${parent_branch}." >&2
          exit 1
        fi
      fi
    fi

    if grep -qw "decomposed-parent" <<< "$labels"; then
      sha="$(git -C "$repo_dir" rev-parse --short HEAD)"
      bd comment "$id" "HITL PASSED (decomposed parent verified on ${parent_branch}, commit=${sha}): ${notes:-Verified manually.}${marker}"
      bd label remove "$id" needs-hitl || true
      bd label remove "$id" decomposed-parent || true
      bd close "$id"
      sync_forgejo
      echo "HITL PASSED: decomposed parent $id verified on ${parent_branch} (commit=${sha}) and closed."
      exit 0
    fi

    merge_ref=""
    if git -C "$repo_dir" rev-parse --verify "origin/bead/$id" >/dev/null 2>&1; then
      merge_ref="origin/bead/$id"
    elif git -C "$repo_dir" rev-parse --verify "bead/$id" >/dev/null 2>&1; then
      merge_ref="bead/$id"
    else
      bd comment "$id" "HITL PASS BLOCKED: branch bead/$id does not exist in ${repo_spec}. Use /hitl retry or /hitl review instead.${marker}"
      sync_forgejo
      echo "ERROR: branch bead/$id does not exist in ${repo_spec}." >&2
      exit 1
    fi

    if ! git -C "$repo_dir" merge --no-ff "$merge_ref" -m "Merge bead/$id into $parent_branch" >/dev/null 2>&1; then
      git -C "$repo_dir" merge --abort >/dev/null 2>&1 || true
      bd comment "$id" "HITL PASS BLOCKED (merge conflict merging bead/$id into ${parent_branch}): resolve conflicts or post /hitl retry with guidance.${marker}"
      sync_forgejo
      echo "ERROR: merge conflict merging bead/$id into ${parent_branch}." >&2
      exit 1
    fi

    sha="$(git -C "$repo_dir" rev-parse --short HEAD)"
    if git -C "$repo_dir" remote get-url origin >/dev/null 2>&1; then
      git -C "$repo_dir" push origin "$parent_branch"
      git -C "$repo_dir" push origin --delete "bead/$id" >/dev/null 2>&1 || true
    fi
    git -C "$repo_dir" branch -d "bead/$id" >/dev/null 2>&1 || true

    bd comment "$id" "HITL PASSED: merged bead/$id into ${parent_branch} commit=${sha} | ${notes:-Verified manually.}${marker}"
    bd label remove "$id" needs-hitl || true
    bd close "$id"
    sync_forgejo
    echo "HITL PASSED: $id merged into ${parent_branch} (commit=${sha}) and closed."
    ;;

  fail)
    if ! python3 -c '
import re, sys
s = " ".join(sys.argv[1].split()).strip()
low = s.lower()
if not s or low in ("-", "--", "...", ".", "n/a", "na", "none", "tbd", "fail", "failed") or not re.search(r"[A-Za-z0-9]{2,}", s):
    sys.exit(1)
' "$notes"; then
      bd comment "$id" "HITL FAIL REJECTED (missing failure details): please comment again with \`/hitl fail <what failed and how to reproduce>\` so an actionable P0 bug bead can be filed.${marker}"
      sync_forgejo
      echo "ERROR: bead-hitl fail requires a non-empty failure reason (got '${notes}')." >&2
      exit 1
    fi
    fail_notes="$notes"
    short_summary="$(python3 -c 'import sys; s = " ".join(sys.argv[1].split()); print(s[:72] + ("..." if len(s) > 72 else ""))' "$fail_notes")"
    bug_title="Fix HITL failure on ${id}: ${short_summary}"

    bug_desc="Repo: ${repo_spec}
Base branch: bead/${id}
Target files: ${target_files:-See parent bead ${id}}
Goal: Fix manual HITL test failure reported on ${id}: ${fail_notes}
Out of scope: Unrelated refactors outside fixing the reported HITL failure.
Verify: ${verify_cmd:-Run the repository test suite}"

    create_args=(
      create
      --title "$bug_title"
      --type bug
      --priority 0
      --description "$bug_desc"
      --json
    )
    if [[ -n "$parent_epic" ]]; then
      create_args+=(--parent "$parent_epic")
    fi

    raw_created="$(bd "${create_args[@]}")"
    bug_id="$(python3 -c '
import json, sys
s = sys.stdin.read()
i = s.find("{")
if i == -1:
    sys.exit(1)
print(json.loads(s[i:])["id"])
' <<< "$raw_created")"

    bd dep add "$id" "$bug_id"
    bd label remove "$id" needs-hitl || true
    bd label add "$id" needs-review
    bd comment "$id" "HITL FAILED: filed P0 defect ${bug_id} | ${fail_notes}${marker}"
    sync_forgejo
    echo "HITL FAILED: filed P0 bug ${bug_id} blocking ${id}; moved ${id} to needs-review."
    ;;

  retry)
    bd label remove "$id" needs-hitl || true
    bd comment "$id" "HITL RETRY: returned to ready build queue | ${notes:-Retry requested by human.}${marker}"
    sync_forgejo
    echo "HITL RETRY: removed needs-hitl from ${id} (decomposed-once preserved if present)."
    ;;

  review)
    bd label remove "$id" needs-hitl || true
    bd label add "$id" needs-review
    bd comment "$id" "HITL REVIEW: returned to needs-review queue | ${notes:-Re-review requested by human.}${marker}"
    sync_forgejo
    echo "HITL REVIEW: moved ${id} to needs-review."
    ;;

  decompose)
    bd label remove "$id" needs-hitl || true
    bd label add "$id" needs-decompose
    bd comment "$id" "HITL DECOMPOSE: handed off to planner (needs-decompose) | ${notes:-Decomposition requested by human.}${marker}"
    sync_forgejo
    echo "HITL DECOMPOSE: moved ${id} to needs-decompose."
    ;;

  *)
    echo "ERROR: unknown action '$action'" >&2
    usage >&2
    exit 2
    ;;
esac
