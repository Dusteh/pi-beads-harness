#!/usr/bin/env python3
"""Deterministic orchestrator control plane for pi-beads-harness.

Replaces ad-hoc LLM bash polling with a single state-machine CLI:
  bead-orch next [--bead <id>] [--work-dir <dir>] [--skip-hygiene]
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

REPO_RE = re.compile(r"^Repo:\s*([A-Za-z0-9_.:/@-]+)", re.MULTILINE)
BASE_BRANCH_RE = re.compile(r"^Base branch:\s*([A-Za-z0-9_./-]+)", re.MULTILINE)
MANUAL_TEST_RE = re.compile(r"^Manual test \(HITL\):\s*(.+)$", re.MULTILINE | re.IGNORECASE)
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
        idx_obj = raw.find("{")
        if idx_obj == -1:
            return []
        try:
            obj = json.loads(raw[idx_obj:])
            return [obj] if isinstance(obj, dict) else []
        except ValueError:
            return []
    try:
        data = json.loads(raw[idx:])
        return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []
    except ValueError:
        return []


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
    if not repo_spec:
        return ""
    cleaned = repo_spec.removesuffix(".git").rstrip("/")
    return cleaned.rsplit("/", 1)[-1] if "/" in cleaned else cleaned


def check_dirty_worktree(work_dir: str, local_dir: str) -> list[str]:
    if not work_dir or not local_dir:
        return []
    work_path = Path(work_dir)
    if not work_path.is_dir():
        return []
    repo_path = work_path / local_dir
    if not (repo_path / ".git").exists():
        return []
    rc, out, _ = run_cmd(["git", "-C", str(repo_path), "status", "--short"])
    if rc != 0:
        return []
    return [ln for ln in out.splitlines() if ln.strip()]


def sort_by_priority(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    def key(item: dict[str, Any]) -> tuple[int, str]:
        prio = item.get("priority", 99)
        try:
            pnum = int(prio)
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
    if rc != 0:
        return []
    return parse_json_list(out)


def comment_text(c: dict[str, Any]) -> str:
    return str(c.get("text") or c.get("body") or "")


def has_ready_or_prior_review(comments: list[dict[str, Any]]) -> bool:
    for c in comments:
        txt = comment_text(c)
        if READY_COMMENT_RE.search(txt) or REVIEW_FAILED_RE.search(txt):
            return True
    return False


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
        "ran": True,
        "repo": slug,
        "ok": rc == 0,
        "output": (out.strip() or err.strip())[:300],
    }


def find_hygiene_ready_epic() -> dict[str, Any] | None:
    epics = sort_by_priority(bd_json(["list", "--type", "epic", "--status", "open"]))
    if not epics:
        return None
    all_issues = bd_json(["list", "--all"])
    for epic in epics:
        eid = str(epic.get("id") or "")
        if not eid:
            continue
        children = [
            it for it in all_issues
            if str(it.get("id") or "") != eid
            and (
                str(it.get("parent") or "") == eid
                or str(it.get("id") or "").startswith(f"{eid}.")
            )
            and str(it.get("issue_type") or "").lower() != "epic"
        ]
        if not children:
            continue
        if all(str(ch.get("status") or "").lower() == "closed" for ch in children):
            repo = extract_repo(str(epic.get("description") or ""))
            if not repo:
                for ch in children:
                    repo = extract_repo(str(ch.get("description") or ""))
                    if repo:
                        break
            return {
                "epic_id": eid,
                "title": str(epic.get("title") or ""),
                "repo": repo,
                "local_dir": repo_local_dir(repo),
                "closed_children": len(children),
            }
    return None


def make_dispatch_prompt(action: str, bead_id: str, repo: str, local_dir: str) -> str:
    if action == "build":
        ctx = f" (Repo: {repo})" if repo else ""
        return (
            f"Implement bead {bead_id}{ctx} following the strict TDD builder workflow "
            "(bead-build start -> Red -> Green -> bead-verify -> bead-build submit), "
            "working strictly inside the ephemeral repo= path emitted by bead-build start. "
            "Do not self-close."
        )
    if action == "review":
        ctx = f" (Repo: {repo})" if repo else ""
        return (
            f"Review bead {bead_id}{ctx} following the reviewer merge-gate workflow "
            "(bead-review start -> evaluate 4 criteria -> bead-review pass|hitl|fail), "
            "working strictly inside the ephemeral repo= path emitted by bead-review start."
        )
    ctx = f" (Repo: {repo}, local dir: {local_dir})" if repo else ""
    return (
        f"Run epic hygiene audit for epic {bead_id}{ctx}: sync root branch, run full "
        "verify/lint, file chore beads for any hygiene findings, or open the epic PR if clean."
    )


def pick_next_bead(explicit_bead: str | None) -> tuple[str, str, dict[str, Any]] | None:
    if explicit_bead:
        issue = get_issue(explicit_bead)
        labels = set(issue.get("labels") or [])
        if "needs-review" in labels:
            return ("review", "explicit", issue)
        return ("build", "explicit", issue)

    bugs = sort_by_priority(
        bd_json(["ready", "--type", "bug", f"--exclude-label={EXCLUDE_UNBUILT}"])
    )
    if bugs:
        return ("build", "bug", bugs[0])

    reviews = sort_by_priority(bd_json(["ready", "--label", "needs-review"]))
    if reviews:
        cand = reviews[0]
        cid = str(cand.get("id") or "")
        ctype = str(cand.get("issue_type") or "").lower()
        if ctype == "bug" and not has_ready_or_prior_review(get_comments(cid)):
            run_cmd(["bd", "label", "remove", cid, "needs-review"])
            return ("build", "bug_stale_review_stripped", cand)
        return ("review", "needs-review", cand)

    tasks = sort_by_priority(
        bd_json(["ready", "--type", "task", f"--exclude-label={EXCLUDE_TASKS}"])
    )
    if tasks:
        return ("build", "task", tasks[0])

    chores_by_type = bd_json(["ready", "--type", "chore", f"--exclude-label={EXCLUDE_CHORES}"])
    chores_by_label = bd_json([
        "ready", "--label", "chore", "--exclude-type=epic", f"--exclude-label={EXCLUDE_CHORES}",
    ])
    merged = {str(it.get("id")): it for it in (*chores_by_type, *chores_by_label) if it.get("id")}
    if merged:
        return ("build", "chore", sort_by_priority(list(merged.values()))[0])
    return None


def cmd_next(args: argparse.Namespace) -> dict[str, Any]:
    in_progress = [
        it for it in bd_json(["list", "--label", "in-progress"])
        if str(it.get("status") or "").lower() != "closed"
    ]
    needs_hitl = [
        {"id": it.get("id"), "title": it.get("title")}
        for it in bd_json(["list", "--label", "needs-hitl"])
        if str(it.get("status") or "").lower() != "closed"
    ]
    if in_progress:
        first = in_progress[0]
        return {
            "action": "stop",
            "reason": "orphaned_in_progress",
            "bead_id": first.get("id"),
            "orphans": [{"id": x.get("id"), "title": x.get("title")} for x in in_progress],
            "needs_hitl": needs_hitl,
            "hint": "Stop and ask user how to recover (e.g. bead-reset-retry <id>).",
        }

    picked = pick_next_bead(args.bead)
    if picked is None:
        if not args.skip_hygiene:
            epic = find_hygiene_ready_epic()
            if epic:
                return {
                    "action": "hygiene",
                    "agent": "hygiene",
                    "queue": "epic-hygiene",
                    "bead_id": epic["epic_id"],
                    "title": epic["title"],
                    "repo": epic["repo"],
                    "local_dir": epic["local_dir"],
                    "needs_hitl": needs_hitl,
                    "prompt": make_dispatch_prompt(
                        "hygiene", epic["epic_id"], epic["repo"], epic["local_dir"]
                    ),
                }
        return {
            "action": "stop",
            "reason": "queue_drained",
            "needs_hitl": needs_hitl,
        }

    action, queue, issue = picked
    bead_id = str(issue.get("id") or "")
    full = get_issue(bead_id)
    desc = str(full.get("description") or "")
    repo = extract_repo(desc)
    local_dir = repo_local_dir(repo)

    if action == "build":
        # Ephemeral workspaces do not require a persistent checkout in work_dir;
        # only stop if a legacy local checkout exists there with uncommitted changes.
        dirty = check_dirty_worktree(args.work_dir, local_dir)
        if dirty:
            return {
                "action": "stop",
                "reason": "dirty_worktree",
                "bead_id": bead_id,
                "repo": repo,
                "local_dir": local_dir,
                "dirty_files": dirty[:20],
                "needs_hitl": needs_hitl,
            }

    agent = "builder" if action == "build" else "reviewer"
    return {
        "action": action,
        "agent": agent,
        "queue": queue,
        "bead_id": bead_id,
        "title": str(full.get("title") or ""),
        "repo": repo,
        "local_dir": local_dir,
        "base_branch": extract_base_branch(desc),
        "needs_hitl": needs_hitl,
        "prompt": make_dispatch_prompt(action, bead_id, repo, local_dir),
    }


def cmd_post_build(args: argparse.Namespace) -> dict[str, Any]:
    issue = get_issue(args.bead_id)
    labels = set(issue.get("labels") or [])
    desc = str(issue.get("description") or "")
    repo = extract_repo(desc)
    comments = get_comments(args.bead_id)

    if "needs-review" in labels and "in-progress" not in labels:
        sync = scoped_forgejo_push(repo, args.no_sync)
        return {
            "status": "ready_for_review",
            "next_action": "review",
            "bead_id": args.bead_id,
            "repo": repo,
            "sync": sync,
        }

    latest_blocked = ""
    for c in reversed(comments):
        txt = comment_text(c).strip()
        if BLOCKED_COMMENT_RE.match(txt):
            latest_blocked = txt
            break

    if latest_blocked:
        return {
            "status": "blocked",
            "next_action": "stop",
            "bead_id": args.bead_id,
            "repo": repo,
            "blocked_reason": latest_blocked[:400],
            "labels": sorted(labels),
        }

    return {
        "status": "protocol_violation",
        "next_action": "stop",
        "bead_id": args.bead_id,
        "repo": repo,
        "reason": "Builder did not swap in-progress -> needs-review (and filed no BLOCKED comment).",
        "labels": sorted(labels),
    }


def open_blocking_bugs(bead_id: str) -> list[str]:
    rc, out, _ = run_cmd(["bd", "dep", "list", bead_id, "--direction=down", "--json"])
    if rc != 0:
        return []
    bugs = []
    for dep in parse_json_list(out):
        if (
            str(dep.get("issue_type") or "").lower() == "bug"
            and str(dep.get("status") or "").lower() != "closed"
            and dep.get("id")
        ):
            bugs.append(str(dep["id"]))
    return bugs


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

    sync = scoped_forgejo_push(repo, args.no_sync) if outcome != "protocol_violation" else {"ran": False}
    result: dict[str, Any] = {
        "outcome": outcome,
        "next_action": next_action,
        "bead_id": args.bead_id,
        "repo": repo,
        "status": status,
        "labels": sorted(labels),
        "blocking_bugs": blockers,
        "sync": sync,
    }
    if outcome == "protocol_violation":
        result["reason"] = "Reviewer did not close bead, add needs-hitl, or file a blocking open bug."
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
        "needs_hitl": needs_hitl,
        "upcoming_hitl": upcoming_hitl,
        "open_count": len(open_issues),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Deterministic orchestrator control plane")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_next = sub.add_parser("next", help="Run pre-flight checks and pick the next deterministic action")
    p_next.add_argument("--bead", default=None, help="Optional explicit bead ID")
    p_next.add_argument(
        "--work-dir",
        default=os.getcwd(),
        help="Optional workspace root (no persistent clones required; only checks legacy checkouts if present)",
    )
    p_next.add_argument("--skip-hygiene", action="store_true", help="Do not suggest epic hygiene when queues drain")

    p_pb = sub.add_parser("post-build", help="Validate builder handoff and sync bead repo")
    p_pb.add_argument("bead_id")
    p_pb.add_argument("--no-sync", action="store_true")

    p_pr = sub.add_parser("post-review", help="Validate reviewer outcome and sync bead repo")
    p_pr.add_argument("bead_id")
    p_pr.add_argument("--no-sync", action="store_true")

    sub.add_parser("report", help="Emit deterministic final-report summary JSON")

    args = parser.parse_args(argv)
    handlers = {
        "next": cmd_next,
        "post-build": cmd_post_build,
        "post-review": cmd_post_review,
        "report": cmd_report,
    }
    try:
        out = handlers[args.cmd](args)
    except Exception as exc:
        print(json.dumps({"action": "stop", "reason": "error", "error": str(exc)}), file=sys.stdout)
        return 1
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
