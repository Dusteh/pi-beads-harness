"""Parse bead metadata from `bd` JSON (env vars) for bead_common.sh."""
import json
import os
import re
import sys

_LIB_DIR = os.path.dirname(os.path.abspath(__file__))
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)

import verify_preflight  # noqa: E402


def load_arr(raw):
    i = raw.find("[")
    if i == -1:
        return []
    try:
        data = json.loads(raw[i:])
        return data if isinstance(data, list) else []
    except ValueError:
        return []


def field(desc, label, pattern=r"(.+)"):
    m = re.search(r"^" + label + r":\s*" + pattern + "$", desc, re.MULTILINE)
    return m.group(1).strip() if m else ""


def comment_parent(item):
    if os.environ.get("HAS_COMMENTS") != "1":
        return ""
    comments = load_arr(os.environ.get("COMMENTS_JSON", ""))
    comments = comments or (item.get("comments") or [])
    for c in reversed(comments):
        txt = c.get("text") or c.get("body") or ""
        mp = re.search(r"\bparent=([A-Za-z0-9_./-]+)", txt)
        if mp:
            return mp.group(1)
    return ""


def _is_active_blocker_dep(dep):
    dep_type = (dep.get("dependency_type") or "").lower()
    if dep_type and dep_type != "blocks":
        return False
    if (dep.get("issue_type") or "").lower() == "epic":
        return False
    if (dep.get("status") or "").lower() == "closed":
        return False
    return bool(dep.get("id")) and "decomposed-parent" not in (
        dep.get("labels") or []
    )


def blocker_parent(item):
    if (item.get("issue_type") or "").lower() != "bug":
        return ""
    if "harness" in (item.get("labels") or []):
        return ""
    for dep in load_arr(os.environ.get("DEPS_UP_JSON", "")):
        if _is_active_blocker_dep(dep):
            return "bead/" + str(dep["id"])
    return ""


def epic_of(item):
    bid = str(item.get("id") or "")
    epic = str(item.get("parent") or "").strip()
    if not epic and "." in bid:
        epic = bid.split(".", 1)[0]
    return epic


def main():
    items = load_arr(os.environ.get("SHOW_JSON", ""))
    if not items:
        return 1
    item = items[0]
    desc = item.get("description") or ""
    repo = field(desc, "Repo", r"([A-Za-z0-9_.:/@-]+)").rstrip("/")
    epic = epic_of(item)
    parent = (
        comment_parent(item)
        or field(desc, "Base branch", r"([A-Za-z0-9_./-]+)")
        or blocker_parent(item)
        or ("epic/" + epic if epic else "")
    )
    if os.environ.get("PARSE_BEAD_META_JSON") == "1":
        print(json.dumps({
            "repo": repo,
            "parent_branch": parent,
            "parent_epic": epic,
            "target_files": field(desc, "Target files"),
            "verify_cmd": verify_preflight.extract_verify_cmd(desc),
            "title": item.get("title") or "",
        }))
    else:
        print(repo)
        print(parent)
    return 0


if __name__ == "__main__":
    sys.exit(main())
