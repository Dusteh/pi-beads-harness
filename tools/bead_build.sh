#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'EOF'
Usage:
  bead-build start <bead-id>
  bead-build submit <bead-id> <repo-dir> <parent-branch> "<summary>" [-- <file1> <file2> ...]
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
  bd show "$id" --json 2>/dev/null | python3 -c '
import json, re, sys
s = sys.stdin.read()
i = s.find("[")
if i == -1:
    sys.exit(1)
items = json.loads(s[i:])
if not items:
    sys.exit(1)
item = items[0]
desc = item.get("description") or ""
repo = ""
m = re.search(r"^Repo:\s*([A-Za-z0-9_.:/@-]+)", desc, re.MULTILINE)
if m:
    repo = m.group(1).rstrip("/")
parent = ""
mb = re.search(r"^Base branch:\s*([A-Za-z0-9_./-]+)", desc, re.MULTILINE)
if mb:
    parent = mb.group(1).strip()
if not parent:
    for dep in item.get("dependents") or []:
        if (dep.get("status") or "").lower() != "closed" and dep.get("id"):
            parent = f"bead/{dep[\"id\"]}"
            break
if not parent:
    parent = "base"
print(repo)
print(parent)
'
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
  if [[ -d "./${repo_dir}/.git" ]]; then
    git -C "./${repo_dir}" fetch origin >/dev/null 2>&1 || true
  elif [[ -n "$clone_url" ]]; then
    git clone -q "$clone_url" "./${repo_dir}"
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
    bd label add "$id" in-progress >/dev/null
    sync_forgejo

    meta="$(parse_bead_meta "$id")"
    repo_spec="$(sed -n '1p' <<< "$meta")"
    parent="$(sed -n '2p' <<< "$meta")"

    repo_dir="$(ensure_repo "$repo_spec")"
    if git -C "$repo_dir" rev-parse --verify "bead/$id" >/dev/null 2>&1; then
      git -C "$repo_dir" checkout "bead/$id" >/dev/null
    elif git -C "$repo_dir" rev-parse --verify "origin/bead/$id" >/dev/null 2>&1; then
      git -C "$repo_dir" checkout -B "bead/$id" "origin/bead/$id" >/dev/null
    elif git -C "$repo_dir" rev-parse --verify "origin/$parent" >/dev/null 2>&1; then
      git -C "$repo_dir" checkout -B "bead/$id" "origin/$parent" >/dev/null
    else
      git -C "$repo_dir" checkout -B "bead/$id" "$parent" >/dev/null
    fi

    echo "=== [bead-build] CLAIMED & CHECKED OUT ==="
    echo "bead=$id repo=$repo_dir branch=bead/$id parent=$parent"
    echo ""
    bd show "$id"
    echo ""
    bd comments "$id"
    ;;

  submit)
    if [[ $# -lt 4 ]]; then
      echo "ERROR: bead-build submit requires <bead-id> <repo-dir> <parent-branch> <summary> [-- <files...>]" >&2
      usage >&2
      exit 2
    fi
    id="$1"
    repo="$2"
    parent="$3"
    summary="$4"
    shift 4

    files=()
    if [[ $# -gt 0 && "$1" == "--" ]]; then
      shift
      files=("$@")
    elif [[ $# -gt 0 ]]; then
      files=("$@")
    fi

    if [[ ! -d "$repo/.git" ]]; then
      echo "ERROR: repo not found at '$repo'" >&2
      exit 1
    fi

    if [[ ${#files[@]} -gt 0 ]]; then
      git -C "$repo" add "${files[@]}"
    else
      git -C "$repo" add -u
    fi

    if ! git -C "$repo" diff --cached --quiet; then
      git -C "$repo" commit -m "$id: $summary"
    fi

    sha="$(git -C "$repo" rev-parse --short HEAD)"
    if git -C "$repo" remote get-url origin >/dev/null 2>&1; then
      git -C "$repo" push -u origin "bead/$id"
    fi

    bd comment "$id" "READY FOR REVIEW: branch=bead/$id parent=$parent commit=${sha} | $summary"
    bd label remove "$id" in-progress || true
    bd label add "$id" needs-review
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
