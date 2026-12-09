"""bd JSON query, metadata parsing, worktree, and Forgejo sync helpers."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

REPO_RE = re.compile(r"^Repo:\s*([A-Za-z0-9_.:/@-]+)", re.MULTILINE)
BASE_BRANCH_RE = re.compile(r"^Base branch:\s*([A-Za-z0-9_./-]+)", re.MULTILINE)
MANUAL_TEST_RE = re.compile(
    r"^Manual test \(HITL\):\s*(.+)$", re.MULTILINE | re.IGNORECASE
)
READY_COMMENT_RE = re.compile(r"\bREADY FOR REVIEW:", re.IGNORECASE)
REVIEW_FAILED_RE = re.compile(r"\bREVIEW FAILED\b", re.IGNORECASE)
BLOCKED_COMMENT_RE = re.compile(r"^\s*BLOCKED:", re.IGNORECASE)

Runner = Callable[..., tuple[int, str, str]]


def default_run_cmd(cmd: list[str], cwd: str | None = None) -> tuple[int, str, str]:
    res = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=False)
    return res.returncode, res.stdout, res.stderr


def parse_json_list(raw: str) -> list[dict[str, Any]]:
    idx = raw.find("[")
    if idx == -1:
        idx = raw.find("{")
        if idx == -1:
            return []
    try:
        data = json.loads(raw[idx:])
    except ValueError:
        return []
    if isinstance(data, dict):
        return [data]
    return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []


def bd_json(
    args: list[str], *, run_cmd: Runner = default_run_cmd
) -> list[dict[str, Any]]:
    rc, out, err = run_cmd(["bd", *args, "--json"])
    if rc != 0:
        raise RuntimeError(f"bd {' '.join(args)} failed (rc={rc}): {err.strip()}")
    return parse_json_list(out)


def extract_repo(desc: str) -> str:
    m = REPO_RE.search(desc or "")
    return m.group(1).rstrip("/") if m else ""


def extract_base_branch(desc: str) -> str:
    m = BASE_BRANCH_RE.search(desc or "")
    return m.group(1).strip() if m else ""


def extract_manual_test(desc: str) -> str:
    m = MANUAL_TEST_RE.search(desc or "")
    return m.group(1).strip() if m else ""


def is_real_manual_test(text: str) -> bool:
    t = text.strip().lower().rstrip(".")
    return bool(t) and t not in ("none", "n/a", "na", "no", "-")


def repo_local_dir(repo_spec: str) -> str:
    cleaned = repo_spec.removesuffix(".git").rstrip("/")
    return cleaned.rsplit("/", 1)[-1] if cleaned else ""


def check_dirty_worktree(
    work_dir: str, local_dir: str, *, run_cmd: Runner = default_run_cmd
) -> list[str]:
    if not work_dir or not local_dir:
        return []
    repo_path = Path(work_dir) / local_dir
    if not (repo_path / ".git").exists():
        return []
    rc, out, _ = run_cmd(["git", "-C", str(repo_path), "status", "--short"])
    return [ln for ln in out.splitlines() if ln.strip()] if rc == 0 else []


def sort_by_priority(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    def key(item: dict[str, Any]) -> tuple[int, str]:
        try:
            pnum = int(item.get("priority", 99))
        except (TypeError, ValueError):
            pnum = 99
        return (pnum, str(item.get("id", "")))

    return sorted(items, key=key)


def get_issue(bead_id: str, *, run_cmd: Runner = default_run_cmd) -> dict[str, Any]:
    items = bd_json(["show", bead_id], run_cmd=run_cmd)
    if not items:
        raise RuntimeError(f"Bead not found: {bead_id}")
    return items[0]


def get_comments(
    bead_id: str, *, run_cmd: Runner = default_run_cmd
) -> list[dict[str, Any]]:
    rc, out, _ = run_cmd(["bd", "comments", bead_id, "--json"])
    return parse_json_list(out) if rc == 0 else []


def open_labeled(
    label: str, *, run_cmd: Runner = default_run_cmd
) -> list[dict[str, Any]]:
    return [
        it
        for it in bd_json(["list", "--label", label], run_cmd=run_cmd)
        if str(it.get("status") or "").lower() != "closed"
    ]


def open_blocking_bugs(
    bead_id: str, *, run_cmd: Runner = default_run_cmd
) -> list[str]:
    rc, out, _ = run_cmd(["bd", "dep", "list", bead_id, "--direction=down", "--json"])
    if rc != 0:
        return []
    return [
        str(dep["id"])
        for dep in parse_json_list(out)
        if dep.get("id")
        and str(dep.get("issue_type") or "").lower() == "bug"
        and str(dep.get("status") or "").lower() != "closed"
    ]


def comment_text(c: dict[str, Any]) -> str:
    return str(c.get("text") or c.get("body") or "")


def has_ready_or_prior_review(comments: list[dict[str, Any]]) -> bool:
    return any(
        READY_COMMENT_RE.search(t) or REVIEW_FAILED_RE.search(t)
        for t in (comment_text(c) for c in comments)
    )


def scoped_forgejo_push(
    repo_slug: str, no_sync: bool, *, run_cmd: Runner = default_run_cmd
) -> dict[str, Any]:
    if no_sync:
        return {"ran": False, "reason": "disabled"}
    if not shutil.which("forgejo-sync"):
        return {"ran": False, "reason": "not_installed"}
    cleaned = (repo_slug or "").strip().removesuffix(".git")
    scoped_slug = cleaned if (cleaned and "/" in cleaned) else ""
    cmd = (
        ["forgejo-sync", "sync", "--repo", scoped_slug]
        if scoped_slug
        else ["forgejo-sync", "sync"]
    )
    rc, out, err = run_cmd(cmd)
    ok = rc == 0
    output = (out.strip() or err.strip()) if ok else (err.strip() or out.strip())
    result: dict[str, Any] = {
        "ran": True,
        "repo": scoped_slug,
        "ok": ok,
        "output": output[:300],
    }
    if not ok:
        result["reason"] = "forgejo_unreachable"
    return result
