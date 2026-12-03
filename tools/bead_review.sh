#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'EOF'
Usage:
  bead-review start <bead-id>
  bead-review pass <bead-id> <repo-dir> <parent-branch> "<findings>"
  bead-review hitl <bead-id> <repo-dir> <parent-branch> "<findings | Manual steps>"
  bead-review fail <bead-id> <repo-dir> "<findings>" "<filed-bug-ids>"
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

    meta="$(bd show "$id" --json 2>/dev/null | python3 -c '
import json, re, sys
s = sys.stdin.read()
i = s.find("[")
if i == -1: sys.exit(1)
items = json.loads(s[i:])
if not items: sys.exit(1)
item = items[0]
desc = item.get("description") or ""
repo = ""
m = re.search(r"^Repo:\s*([A-Za-z0-9_.:/@-]+)", desc, re.MULTILINE)
if m: repo = m.group(1).rstrip("/")
parent = ""
for c in reversed(item.get("comments") or []):
    txt = c.get("text") or c.get("body") or ""
    mp = re.search(r"\bparent=([A-Za-z0-9_./-]+)", txt)
    if mp:
        parent = mp.group(1)
        break
if not parent:
    mb = re.search(r"^Base branch:\s*([A-Za-z0-9_./-]+)", desc, re.MULTILINE)
    if mb: parent = mb.group(1).strip()
if not parent:
    parent = "base"
print(repo)
print(parent)
')"
    repo_spec="$(sed -n '1p' <<< "$meta")"
    parent="$(sed -n '2p' <<< "$meta")"
    repo_dir="./$(basename "${repo_spec%.git}")"

    if [[ -d "${repo_dir}/.git" ]]; then
      git -C "$repo_dir" fetch origin >/dev/null 2>&1 || true
    else
      if [[ "$repo_spec" == http://* || "$repo_spec" == https://* || "$repo_spec" == git@* ]]; then
        clone_url="$repo_spec"
      else
        clone_url="${GIT_REMOTE_BASE:-http://forgejo:3000}/${repo_spec%.git}.git"
      fi
      git clone -q "$clone_url" "$repo_dir"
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
    if bead-verify "$id"; then
      echo ""
      echo "=== [bead-review] VERIFY PASSED (exit=0) ==="
      echo "=== DIFF STAT ($parent...HEAD) ==="
      git -C "$repo_dir" diff --stat "$parent...HEAD"
      echo "=== DIFF ($parent...HEAD) ==="
      git -C "$repo_dir" diff "$parent...HEAD" | head -n 400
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

    git -C "$repo" checkout "$parent"
    if git -C "$repo" remote get-url origin >/dev/null 2>&1; then
      git -C "$repo" fetch origin "$parent" >/dev/null 2>&1 || true
      git -C "$repo" merge --ff-only "origin/$parent" >/dev/null 2>&1 || true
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
    if [[ $# -lt 4 ]]; then
      echo "ERROR: bead-review hitl requires <bead-id> <repo-dir> <parent-branch> <findings_and_steps>" >&2
      usage >&2
      exit 2
    fi
    id="$1"
    repo="$2"
    parent="$3"
    shift 3
    details="$*"

    sha="unknown"
    if [[ -d "$repo/.git" ]]; then
      sha="$(git -C "$repo" rev-parse --short HEAD 2>/dev/null || echo unknown)"
    fi

    bd comment "$id" "READY FOR MANUAL TEST (HITL): branch=bead/$id parent=$parent commit=${sha} | $details"
    bd label remove "$id" needs-review || true
    bd label add "$id" needs-hitl
    sync_forgejo
    echo "READY FOR MANUAL TEST (HITL): $id (commit=${sha})."
    ;;

  fail)
    if [[ $# -lt 4 ]]; then
      echo "ERROR: bead-review fail requires <bead-id> <repo-dir> <findings> <filed-bug-ids>" >&2
      usage >&2
      exit 2
    fi
    id="$1"
    repo="$2"
    findings="$3"
    bug_ids="$4"

    sha="unknown"
    if [[ -d "$repo/.git" ]]; then
      sha="$(git -C "$repo" rev-parse --short HEAD 2>/dev/null || echo unknown)"
    fi

    bd comment "$id" "REVIEW FAILED (base branch: bead/$id, commit=${sha}): $findings | Filed P0 defects: $bug_ids"
    sync_forgejo
    echo "REVIEW FAILED: $id (commit=${sha}) | Filed P0 defects: $bug_ids"
    ;;

  *)
    echo "ERROR: unknown action '$action'" >&2
    usage >&2
    exit 2
    ;;
esac
