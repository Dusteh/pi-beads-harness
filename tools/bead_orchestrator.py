#!/usr/bin/env python3
"""Deterministic orchestrator control plane for pi-beads-harness.

Replaces ad-hoc LLM bash polling with a single state-machine CLI:
  bead-orch next [--bead <id>] [--epic <id>] [--repo <owner/repo>]
                 [--work-dir <dir>] [--skip-hygiene]
  bead-orch post-build <id> [--no-sync]
  bead-orch post-review <id> [--no-sync]
  bead-orch report
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

_LIB_DIR = str(Path(__file__).resolve().parent / "lib")
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)

import orch_scope  # noqa: E402
from process_triage import triage_process_blocker  # noqa: E402

REPO_RE = re.compile(r"^Repo:\s*([A-Za-z0-9_.:/@-]+)", re.MULTILINE)
BASE_BRANCH_RE = re.compile(r"^Base branch:\s*([A-Za-z0-9_./-]+)", re.MULTILINE)
MANUAL_TEST_RE = re.compile(
    r"^Manual test \(HITL\):\s*(.+)$", re.MULTILINE | re.IGNORECASE
)
READY_COMMENT_RE = re.compile(r"\bREADY FOR REVIEW:", re.IGNORECASE)
REVIEW_FAILED_RE = re.compile(r"\bREVIEW FAILED\b", re.IGNORECASE)
BLOCKED_COMMENT_RE = re.compile(r"^\s*BLOCKED:", re.IGNORECASE)

EXCLUDE_UNBUILT = "in-progress,needs-review,needs-hitl,needs-plan,needs-decompose"
EXCLUDE_TASKS = f"{EXCLUDE_UNBUILT},external,chore"
EXCLUDE_CHORES = f"{EXCLUDE_UNBUILT},external"


def run_cmd(cmd: list[str], cwd: str | None = None) -> tuple[int, str, str]:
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


def bd_json(args: list[str]) -> list[dict[str, Any]]:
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


def check_dirty_worktree(work_dir: str, local_dir: str) -> list[str]:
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


def get_issue(bead_id: str) -> dict[str, Any]:
    items = bd_json(["show", bead_id])
    if not items:
        raise RuntimeError(f"Bead not found: {bead_id}")
    return items[0]


def get_comments(bead_id: str) -> list[dict[str, Any]]:
    rc, out, _ = run_cmd(["bd", "comments", bead_id, "--json"])
    return parse_json_list(out) if rc == 0 else []


def comment_text(c: dict[str, Any]) -> str:
    return str(c.get("text") or c.get("body") or "")


def has_ready_or_prior_review(comments: list[dict[str, Any]]) -> bool:
    return any(
        READY_COMMENT_RE.search(t) or REVIEW_FAILED_RE.search(t)
        for t in (comment_text(c) for c in comments)
    )


def scoped_forgejo_push(repo_slug: str, no_sync: bool) -> dict[str, Any]:
    if no_sync:
        return {"ran": False, "reason": "disabled"}
    if not shutil.which("forgejo-sync"):
        return {"ran": False, "reason": "not_installed"}
    if not repo_slug or "/" not in repo_slug:
        return {"ran": False, "reason": "no_owner_repo_slug"}
    slug = repo_slug.removesuffix(".git")
    rc, out, err = run_cmd(["forgejo-sync", "push", "--repo", slug])
    return {
        "ran": True, "repo": slug, "ok": rc == 0,
        "output": (out.strip() or err.strip())[:300],
    }


def _resolve_epic_repo(epic: dict[str, Any], children: list[dict[str, Any]]) -> str:
    for item in (epic, *children):
        repo = extract_repo(str(item.get("description") or ""))
        if repo:
            return repo
    return ""


def find_hygiene_ready_epic(
    epic_id: str | None = None, repo: str | None = None
) -> dict[str, Any] | None:
    epics = sort_by_priority(bd_json(["list", "--type", "epic", "--status", "open"]))
    if not epics:
        return None
    all_issues = bd_json(["list", "--all"])
    for epic in epics:
        eid = str(epic.get("id") or "")
        if not eid:
            continue
        children = [it for it in all_issues if orch_scope.matches_epic(it, eid)]
        if children and all(
            str(ch.get("status") or "").lower() == "closed" for ch in children
        ):
            epic_repo = _resolve_epic_repo(epic, children)
            entry = {
                "epic_id": eid, "title": str(epic.get("title") or ""),
                "repo": epic_repo, "local_dir": repo_local_dir(epic_repo),
                "closed_children": len(children),
            }
            if orch_scope.epic_matches_scope(entry, epic_id=epic_id, repo=repo):
                return entry
    return None


def make_dispatch_prompt(action: str, bead_id: str, repo: str, local_dir: str) -> str:
    if action == "build":
        ctx = f" (Repo: {repo})" if repo else ""
        return (
            f"Implement bead {bead_id}{ctx} following the strict TDD builder workflow "
            "(bead-build start -> Red -> Green -> bead-verify -> bead-build submit), "
            "working strictly inside the ephemeral repo= path emitted by "
            "bead-build start. Do not self-close."
        )
    if action == "review":
        ctx = f" (Repo: {repo})" if repo else ""
        return (
            f"Review bead {bead_id}{ctx} following the reviewer merge-gate workflow "
            "(bead-review start -> evaluate 4 criteria -> bead-review pass|hitl|fail), "
            "working strictly inside the ephemeral repo= path emitted by "
            "bead-review start."
        )
    ctx = f" (Repo: {repo}, local dir: {local_dir})" if repo else ""
    return (
        f"Run epic hygiene audit for epic {bead_id}{ctx}: sync root branch, run full "
        "verify/lint, file chore beads for any hygiene findings, "
        "or open the epic PR if clean."
    )


P0_RANK = {"bug": 0, "chore": 1, "task": 2}


def _pick_p0_fix(
    epic_id: str | None = None, repo: str | None = None,
) -> dict[str, Any] | None:
    cmd = ["ready", "--exclude-type=epic", f"--exclude-label={EXCLUDE_CHORES}"]
    candidates = orch_scope.filter_candidates(
        bd_json(cmd), epic_id, repo, extract_repo
    )
    p0 = [
        it for it in candidates
        if str(it.get("priority", "")) == "0"
        and str(it.get("issue_type") or "").lower() in P0_RANK
    ]
    if not p0:
        return None
    return min(p0, key=lambda x: (P0_RANK[str(x["issue_type"]).lower()], x["id"]))


def pick_next_bead(
    explicit_bead: str | None, epic_id: str | None = None, repo: str | None = None,
) -> tuple[str, str, dict[str, Any]] | None:
    if explicit_bead:
        issue = get_issue(explicit_bead)
        labels = set(issue.get("labels") or [])
        return ("review" if "needs-review" in labels else "build", "explicit", issue)

    def scoped(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return sort_by_priority(
            orch_scope.filter_candidates(items, epic_id, repo, extract_repo)
        )

    p0_fix = _pick_p0_fix(epic_id=epic_id, repo=repo)
    if p0_fix:
        return ("build", "p0_process_fix", p0_fix)

    bugs = scoped(
        bd_json(["ready", "--type", "bug", f"--exclude-label={EXCLUDE_UNBUILT}"])
    )
    if bugs:
        return ("build", "bug", bugs[0])

    reviews = scoped(bd_json(["ready", "--label", "needs-review"]))
    if reviews:
        cand = reviews[0]
        cid = str(cand.get("id") or "")
        ctype = str(cand.get("issue_type") or "").lower()
        if ctype == "bug" and not has_ready_or_prior_review(get_comments(cid)):
            run_cmd(["bd", "label", "remove", cid, "needs-review"])
            return ("build", "bug_stale_review_stripped", cand)
        return ("review", "needs-review", cand)

    tasks = scoped(
        bd_json(["ready", "--type", "task", f"--exclude-label={EXCLUDE_TASKS}"])
    )
    if tasks:
        return ("build", "task", tasks[0])

    excl_chores = f"--exclude-label={EXCLUDE_CHORES}"
    chores_by_type = bd_json(["ready", "--type", "chore", excl_chores])
    chores_by_label = bd_json(
        ["ready", "--label", "chore", "--exclude-type=epic", excl_chores]
    )
    merged = {
        str(it["id"]): it for it in (*chores_by_type, *chores_by_label) if it.get("id")
    }
    chores = scoped(list(merged.values()))
    if chores:
        return ("build", "chore", chores[0])
    return None


def _open_labeled(label: str) -> list[dict[str, Any]]:
    return [
        it for it in bd_json(["list", "--label", label])
        if str(it.get("status") or "").lower() != "closed"
    ]


def _drained_action(
    skip_hygiene: bool, needs_hitl: list[dict[str, Any]],
    epic_id: str | None = None, repo: str | None = None,
) -> dict[str, Any]:
    epic = None if skip_hygiene else find_hygiene_ready_epic(epic_id, repo)
    if not epic:
        return {"action": "stop", "reason": "queue_drained", "needs_hitl": needs_hitl}
    return {
        "action": "hygiene", "agent": "hygiene", "queue": "epic-hygiene",
        "bead_id": epic["epic_id"], "title": epic["title"],
        "repo": epic["repo"], "local_dir": epic["local_dir"],
        "needs_hitl": needs_hitl,
        "prompt": make_dispatch_prompt(
            "hygiene", epic["epic_id"], epic["repo"], epic["local_dir"]
        ),
    }


def cmd_next(args: argparse.Namespace) -> dict[str, Any]:
    epic_id = getattr(args, "epic", None)
    repo_scope = getattr(args, "repo", None)
    in_progress = orch_scope.filter_candidates(
        _open_labeled("in-progress"), epic_id, repo_scope, extract_repo
    )
    needs_hitl = [
        {"id": it.get("id"), "title": it.get("title")}
        for it in _open_labeled("needs-hitl")
    ]
    if in_progress:
        orphans = [{"id": x.get("id"), "title": x.get("title")} for x in in_progress]
        return {
            "action": "stop", "reason": "orphaned_in_progress",
            "bead_id": in_progress[0].get("id"), "orphans": orphans,
            "needs_hitl": needs_hitl,
            "hint": "Stop and ask user how to recover (e.g. bead-reset-retry <id>).",
        }

    picked = pick_next_bead(args.bead, epic_id=epic_id, repo=repo_scope)
    if picked is None:
        return _drained_action(args.skip_hygiene, needs_hitl, epic_id, repo_scope)

    action, queue, issue = picked
    bead_id = str(issue.get("id") or "")
    full = get_issue(bead_id)
    desc = str(full.get("description") or "")
    repo = extract_repo(desc)
    local_dir = repo_local_dir(repo)

    if action == "build":
        dirty = check_dirty_worktree(args.work_dir, local_dir)
        if dirty:
            return {
                "action": "stop", "reason": "dirty_worktree",
                "bead_id": bead_id, "repo": repo, "local_dir": local_dir,
                "dirty_files": dirty[:20], "needs_hitl": needs_hitl,
            }

    return {
        "action": action, "agent": "builder" if action == "build" else "reviewer",
        "queue": queue, "bead_id": bead_id, "title": str(full.get("title") or ""),
        "repo": repo, "local_dir": local_dir,
        "base_branch": extract_base_branch(desc), "needs_hitl": needs_hitl,
        "prompt": make_dispatch_prompt(action, bead_id, repo, local_dir),
    }


TRIAGE_KEYS = (
    "filed_ticket_id", "filed_ticket_priority", "filed_ticket_repo",
    "auto_blocked_bead", "in_progress_cleared",
)


def _triage_fields(
    bead_id: str, repo: str, status: str, reason: str, no_sync: bool
) -> dict[str, Any]:
    try:
        res = triage_process_blocker(
            bead_id, repo, status, reason, no_sync=no_sync, runner=run_cmd
        )
        return {k: res[k] for k in TRIAGE_KEYS}
    except RuntimeError as exc:
        return {
            **dict.fromkeys(TRIAGE_KEYS[:3], None),
            "auto_blocked_bead": False, "in_progress_cleared": False,
            "triage_error": str(exc),
        }


def cmd_post_build(args: argparse.Namespace) -> dict[str, Any]:
    issue = get_issue(args.bead_id)
    labels = set(issue.get("labels") or [])
    repo = extract_repo(str(issue.get("description") or ""))
    if "needs-review" in labels and "in-progress" not in labels:
        return {
            "status": "ready_for_review", "next_action": "review",
            "bead_id": args.bead_id, "repo": repo,
            "sync": scoped_forgejo_push(repo, args.no_sync),
        }
    texts = (comment_text(c).strip() for c in reversed(get_comments(args.bead_id)))
    latest_blocked = next((t for t in texts if BLOCKED_COMMENT_RE.match(t)), "")
    status = "blocked" if latest_blocked else "protocol_violation"
    reason = latest_blocked or (
        "Builder did not swap in-progress -> needs-review "
        "(and filed no BLOCKED comment)."
    )
    triage = _triage_fields(args.bead_id, repo, status, reason, args.no_sync)
    out_labels = sorted(
        labels - {"in-progress"} if triage["in_progress_cleared"] else labels
    )
    payload: dict[str, Any] = {
        "status": status, "next_action": "stop",
        "bead_id": args.bead_id, "repo": repo, "labels": out_labels, **triage,
    }
    payload["blocked_reason" if latest_blocked else "reason"] = reason[:400]
    return payload


def open_blocking_bugs(bead_id: str) -> list[str]:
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


def cmd_post_review(args: argparse.Namespace) -> dict[str, Any]:
    issue = get_issue(args.bead_id)
    status = str(issue.get("status") or "").lower()
    labels = set(issue.get("labels") or [])
    repo = extract_repo(str(issue.get("description") or ""))

    if status == "closed":
        outcome, next_action, blockers = "passed", "next", []
    elif "needs-hitl" in labels:
        outcome, next_action, blockers = "needs_hitl", "next", []
    elif "needs-review" in labels:
        blockers = open_blocking_bugs(args.bead_id)
        if blockers:
            outcome, next_action = "failed_with_defect", "next"
        else:
            outcome, next_action = "protocol_violation", "stop"
    else:
        outcome, next_action, blockers = "protocol_violation", "stop", []

    if outcome == "protocol_violation":
        sync: dict[str, Any] = {"ran": False}
    else:
        sync = scoped_forgejo_push(repo, args.no_sync)
    result: dict[str, Any] = {
        "outcome": outcome, "next_action": next_action,
        "bead_id": args.bead_id, "repo": repo, "status": status,
        "labels": sorted(labels), "blocking_bugs": blockers, "sync": sync,
    }
    if outcome == "protocol_violation":
        result["reason"] = (
            "Reviewer did not close bead, add needs-hitl, or file a blocking open bug."
        )
    return result


def cmd_report(_args: argparse.Namespace) -> dict[str, Any]:
    open_issues = bd_json(["list", "--status", "open"])
    needs_hitl = []
    upcoming_hitl = []
    for it in open_issues:
        labels = set(it.get("labels") or [])
        manual = extract_manual_test(str(it.get("description") or ""))
        entry = {
            "id": it.get("id"),
            "title": it.get("title"),
            "repo": extract_repo(str(it.get("description") or "")),
            "manual_test": manual,
        }
        if "needs-hitl" in labels:
            needs_hitl.append(entry)
        elif "hitl-required" in labels or is_real_manual_test(manual):
            upcoming_hitl.append(entry)

    return {
        "needs_hitl": needs_hitl, "upcoming_hitl": upcoming_hitl,
        "open_count": len(open_issues),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Deterministic orchestrator CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_next = sub.add_parser("next", help="Pick the next deterministic action")
    p_next.add_argument("--bead", default=None, help="Optional explicit bead ID")
    p_next.add_argument("--epic", default=None, help="Optional epic ID scope filter")
    p_next.add_argument("--repo", default=None, help="Optional owner/repo scope filter")
    p_next.add_argument("--work-dir", default=os.getcwd(), help="Workspace root")
    p_next.add_argument(
        "--skip-hygiene", action="store_true", help="Skip epic hygiene when drained"
    )
    for name, msg in (
        ("post-build", "Validate builder handoff and sync bead repo"),
        ("post-review", "Validate reviewer outcome and sync bead repo"),
    ):
        p = sub.add_parser(name, help=msg)
        p.add_argument("bead_id")
        p.add_argument("--no-sync", action="store_true")
    sub.add_parser("report", help="Emit deterministic final-report summary JSON")

    args = parser.parse_args(argv)
    handlers = {
        "next": cmd_next, "post-build": cmd_post_build,
        "post-review": cmd_post_review, "report": cmd_report,
    }
    try:
        out = handlers[args.cmd](args)
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"action": "stop", "reason": "error", "error": str(exc)}))
        return 1
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
