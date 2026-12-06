#!/usr/bin/env bash
# Shared helpers for bead-* tools (sourced, not executed).

sync_forgejo() {
  if [[ "${do_sync:-true}" == "true" ]] && command -v forgejo-sync >/dev/null 2>&1; then
    forgejo-sync push || true
  fi
}

parse_bead_meta() {
  local id="$1"
  # Optional $2: comments JSON; a "parent=<branch>" in the latest comment wins.
  local has_comments=0 comments_json=""
  if [[ $# -ge 2 ]]; then
    has_comments=1
    comments_json="$2"
  fi
  local show_json deps_up_json
  show_json="$(bd show "$id" --json 2>/dev/null || echo '[]')"
  deps_up_json="$(bd dep list "$id" --direction=up --json 2>/dev/null || echo '[]')"
  SHOW_JSON="$show_json" DEPS_UP_JSON="$deps_up_json" \
    HAS_COMMENTS="$has_comments" COMMENTS_JSON="$comments_json" python3 -c '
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
if os.environ.get("HAS_COMMENTS") == "1":
    comments = load_arr(os.environ.get("COMMENTS_JSON", "")) or (item.get("comments") or [])
    for c in reversed(comments):
        txt = c.get("text") or c.get("body") or ""
        mp = re.search(r"\bparent=([A-Za-z0-9_./-]+)", txt)
        if mp:
            parent = mp.group(1)
            break
mb = re.search(r"^Base branch:\s*([A-Za-z0-9_./-]+)", desc, re.MULTILINE)
if not parent and mb:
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
