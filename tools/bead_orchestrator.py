#!/usr/bin/env python3
"""Deterministic orchestrator control plane for pi-beads-harness.

Replaces ad-hoc LLM bash polling with a single state-machine CLI:
  bead-orch next [--bead <id>] [--epic <id>] [--repo <owner/repo>]
                 [--work-dir <dir>] [--skip-hygiene] [--no-sync]
  bead-orch post-build <id> [--no-sync]
  bead-orch post-review <id> [--no-sync]
  bead-orch report [--repo <owner/repo>] [--no-sync]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

_LIB_DIR = str(Path(__file__).resolve().parent / "lib")
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)

import orch_bd  # noqa: E402
import orch_dispatch  # noqa: E402
import orch_scope  # noqa: E402
from orch_bd import (  # noqa: E402
    BASE_BRANCH_RE,
    BLOCKED_COMMENT_RE,
    MANUAL_TEST_RE,
    READY_COMMENT_RE,
    REPO_RE,
    REVIEW_FAILED_RE,
    comment_text,
    extract_base_branch,
    extract_manual_test,
    extract_repo,
    has_ready_or_prior_review,
    is_real_manual_test,
    parse_json_list,
    repo_local_dir,
    sort_by_priority,
)
from orch_dispatch import (  # noqa: E402
    EXCLUDE_CHORES,
    EXCLUDE_TASKS,
    EXCLUDE_UNBUILT,
    P0_RANK,
    make_dispatch_prompt,
)
from process_triage import triage_process_blocker  # noqa: E402

_resolve_epic_repo = orch_dispatch.resolve_epic_repo

__all__ = [
    "BASE_BRANCH_RE",
    "BLOCKED_COMMENT_RE",
    "EXCLUDE_CHORES",
    "EXCLUDE_TASKS",
    "EXCLUDE_UNBUILT",
    "MANUAL_TEST_RE",
    "P0_RANK",
    "READY_COMMENT_RE",
    "REPO_RE",
    "REVIEW_FAILED_RE",
    "bd_json",
    "check_dirty_worktree",
    "cmd_next",
    "cmd_post_build",
    "cmd_post_review",
    "cmd_report",
    "comment_text",
    "extract_base_branch",
    "extract_manual_test",
    "extract_repo",
    "find_hygiene_ready_epic",
    "get_comments",
    "get_issue",
    "has_ready_or_prior_review",
    "is_real_manual_test",
    "main",
    "make_dispatch_prompt",
    "open_blocking_bugs",
    "parse_json_list",
    "pick_next_bead",
    "repo_local_dir",
    "run_cmd",
    "scoped_forgejo_push",
    "sort_by_priority",
]


def run_cmd(cmd: list[str], cwd: str | None = None) -> tuple[int, str, str]:
    return orch_bd.default_run_cmd(cmd, cwd=cwd)


def bd_json(args: list[str]) -> list[dict[str, Any]]:
    return orch_bd.bd_json(args, run_cmd=run_cmd)


def check_dirty_worktree(work_dir: str, local_dir: str) -> list[str]:
    return orch_bd.check_dirty_worktree(work_dir, local_dir, run_cmd=run_cmd)


def get_issue(bead_id: str) -> dict[str, Any]:
    return orch_bd.get_issue(bead_id, run_cmd=run_cmd)


def get_comments(bead_id: str) -> list[dict[str, Any]]:
    return orch_bd.get_comments(bead_id, run_cmd=run_cmd)


def scoped_forgejo_push(repo_slug: str, no_sync: bool) -> dict[str, Any]:
    return orch_bd.scoped_forgejo_push(repo_slug, no_sync, run_cmd=run_cmd)


def _sync_failed(sync: dict[str, Any]) -> bool:
    return bool(sync.get("ran")) and not bool(sync.get("ok"))


def _forgejo_unreachable_payload(
    sync: dict[str, Any],
    *,
    bead_id: str | None = None,
    repo: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    error = str(sync.get("output") or "Forgejo sync failed")
    payload: dict[str, Any] = {
        "action": "stop",
        "status": "error",
        "next_action": "stop",
        "reason": "forgejo_unreachable",
        "error": error,
        "sync": sync,
    }
    if bead_id is not None:
        payload["bead_id"] = bead_id
    if repo is not None:
        payload["repo"] = repo
    if extra:
        payload.update(extra)
    return payload


def find_hygiene_ready_epic(
    epic_id: str | None = None, repo: str | None = None
) -> dict[str, Any] | None:
    return orch_dispatch.find_hygiene_ready_epic(epic_id, repo, bd_json=bd_json)


def _pick_p0_fix(
    epic_id: str | None = None, repo: str | None = None
) -> dict[str, Any] | None:
    return orch_dispatch.pick_p0_fix(epic_id, repo, bd_json=bd_json)


def pick_next_bead(
    explicit_bead: str | None, epic_id: str | None = None, repo: str | None = None
) -> tuple[str, str, dict[str, Any]] | None:
    return orch_dispatch.pick_next_bead(
        explicit_bead, epic_id, repo, bd_json=bd_json, run_cmd=run_cmd
    )


def _open_labeled(label: str) -> list[dict[str, Any]]:
    return orch_bd.open_labeled(label, run_cmd=run_cmd)


def _drained_action(
    skip_hygiene: bool,
    needs_hitl: list[dict[str, Any]],
    epic_id: str | None = None,
    repo: str | None = None,
) -> dict[str, Any]:
    return orch_dispatch.drained_action(
        skip_hygiene, needs_hitl, epic_id, repo, bd_json=bd_json
    )


def cmd_next(args: argparse.Namespace) -> dict[str, Any]:
    epic_id = getattr(args, "epic", None)
    repo_scope = getattr(args, "repo", None)
    no_sync = bool(getattr(args, "no_sync", False))
    sync = scoped_forgejo_push(repo_scope or "", no_sync)
    if _sync_failed(sync):
        return _forgejo_unreachable_payload(sync, repo=repo_scope or "")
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
) -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        res = triage_process_blocker(
            bead_id, repo, status, reason, no_sync=no_sync, runner=run_cmd
        )
        sync = res.get("sync") if isinstance(res.get("sync"), dict) else {"ran": False}
        return {k: res[k] for k in TRIAGE_KEYS}, sync
    except RuntimeError as exc:
        return (
            {
                **dict.fromkeys(TRIAGE_KEYS[:3], None),
                "auto_blocked_bead": False, "in_progress_cleared": False,
                "triage_error": str(exc),
            },
            {"ran": False},
        )


def cmd_post_build(args: argparse.Namespace) -> dict[str, Any]:
    issue = get_issue(args.bead_id)
    labels = set(issue.get("labels") or [])
    repo = extract_repo(str(issue.get("description") or ""))
    if "needs-review" in labels and "in-progress" not in labels:
        sync = scoped_forgejo_push(repo, args.no_sync)
        if _sync_failed(sync):
            return _forgejo_unreachable_payload(sync, bead_id=args.bead_id, repo=repo)
        return {
            "status": "ready_for_review", "next_action": "review",
            "bead_id": args.bead_id, "repo": repo,
            "sync": sync,
        }
    texts = (comment_text(c).strip() for c in reversed(get_comments(args.bead_id)))
    latest_blocked = next((t for t in texts if BLOCKED_COMMENT_RE.match(t)), "")
    status = "blocked" if latest_blocked else "protocol_violation"
    reason = latest_blocked or (
        "Builder did not swap in-progress -> needs-review "
        "(and filed no BLOCKED comment)."
    )
    triage, triage_sync = _triage_fields(
        args.bead_id, repo, status, reason, args.no_sync
    )
    out_labels = sorted(
        labels - {"in-progress"} if triage["in_progress_cleared"] else labels
    )
    if _sync_failed(triage_sync):
        return _forgejo_unreachable_payload(
            triage_sync,
            bead_id=args.bead_id,
            repo=repo,
            extra={"labels": out_labels, **triage},
        )
    payload: dict[str, Any] = {
        "status": status, "next_action": "stop",
        "bead_id": args.bead_id, "repo": repo, "labels": out_labels, **triage,
    }
    payload["blocked_reason" if latest_blocked else "reason"] = reason[:400]
    return payload


def open_blocking_bugs(bead_id: str) -> list[str]:
    return orch_bd.open_blocking_bugs(bead_id, run_cmd=run_cmd)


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
    if _sync_failed(sync):
        return _forgejo_unreachable_payload(
            sync,
            bead_id=args.bead_id,
            repo=repo,
            extra={
                "outcome": outcome,
                "labels": sorted(labels),
                "blocking_bugs": blockers,
            },
        )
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


def cmd_report(args: argparse.Namespace) -> dict[str, Any]:
    repo_scope = getattr(args, "repo", None) or ""
    no_sync = bool(getattr(args, "no_sync", False))
    sync = scoped_forgejo_push(repo_scope, no_sync)
    if _sync_failed(sync):
        return _forgejo_unreachable_payload(sync, repo=repo_scope)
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
        "open_count": len(open_issues), "sync": sync,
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
    p_next.add_argument(
        "--no-sync", action="store_true", help="Skip bidirectional Forgejo sync"
    )
    for name, msg in (
        ("post-build", "Validate builder handoff and sync bead repo"),
        ("post-review", "Validate reviewer outcome and sync bead repo"),
    ):
        p = sub.add_parser(name, help=msg)
        p.add_argument("bead_id")
        p.add_argument("--no-sync", action="store_true")
    p_report = sub.add_parser(
        "report", help="Emit deterministic final-report summary JSON"
    )
    p_report.add_argument(
        "--repo", default=None, help="Optional owner/repo scope filter"
    )
    p_report.add_argument(
        "--no-sync", action="store_true", help="Skip bidirectional Forgejo sync"
    )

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
