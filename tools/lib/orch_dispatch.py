"""Queue selection, epic hygiene detection, and dispatch prompt builders."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import orch_bd
import orch_scope

EXCLUDE_UNBUILT = "in-progress,needs-review,needs-hitl,needs-plan,needs-decompose"
EXCLUDE_TASKS = f"{EXCLUDE_UNBUILT},external,chore"
EXCLUDE_CHORES = f"{EXCLUDE_UNBUILT},external"

P0_RANK = {"bug": 0, "chore": 1, "task": 2}

BdJsonFn = Callable[[list[str]], list[dict[str, Any]]]


def resolve_epic_repo(epic: dict[str, Any], children: list[dict[str, Any]]) -> str:
    for item in (epic, *children):
        repo = orch_bd.extract_repo(str(item.get("description") or ""))
        if repo:
            return repo
    return ""


def find_hygiene_ready_epic(
    epic_id: str | None = None,
    repo: str | None = None,
    *,
    bd_json: BdJsonFn = orch_bd.bd_json,
) -> dict[str, Any] | None:
    epics = orch_bd.sort_by_priority(
        bd_json(["list", "--type", "epic", "--status", "open"])
    )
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
            epic_repo = resolve_epic_repo(epic, children)
            entry = {
                "epic_id": eid,
                "title": str(epic.get("title") or ""),
                "repo": epic_repo,
                "local_dir": orch_bd.repo_local_dir(epic_repo),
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


def pick_p0_fix(
    epic_id: str | None = None,
    repo: str | None = None,
    *,
    bd_json: BdJsonFn = orch_bd.bd_json,
) -> dict[str, Any] | None:
    cmd = ["ready", "--exclude-type=epic", f"--exclude-label={EXCLUDE_CHORES}"]
    candidates = orch_scope.filter_candidates(
        bd_json(cmd), epic_id, repo, orch_bd.extract_repo
    )
    p0 = [
        it
        for it in candidates
        if str(it.get("priority", "")) == "0"
        and str(it.get("issue_type") or "").lower() in P0_RANK
    ]
    if not p0:
        return None
    return min(p0, key=lambda x: (P0_RANK[str(x["issue_type"]).lower()], x["id"]))


def _pick_review_candidate(
    cand: dict[str, Any], run_cmd: orch_bd.Runner
) -> tuple[str, str, dict[str, Any]]:
    cid = str(cand.get("id") or "")
    ctype = str(cand.get("issue_type") or "").lower()
    if ctype == "bug" and not orch_bd.has_ready_or_prior_review(
        orch_bd.get_comments(cid, run_cmd=run_cmd)
    ):
        run_cmd(["bd", "label", "remove", cid, "needs-review"])
        return ("build", "bug_stale_review_stripped", cand)
    return ("review", "needs-review", cand)


def pick_next_bead(
    explicit_bead: str | None,
    epic_id: str | None = None,
    repo: str | None = None,
    *,
    bd_json: BdJsonFn | None = None,
    run_cmd: orch_bd.Runner = orch_bd.default_run_cmd,
) -> tuple[str, str, dict[str, Any]] | None:
    bd_fn: BdJsonFn = bd_json or (lambda args: orch_bd.bd_json(args, run_cmd=run_cmd))
    if explicit_bead:
        items = bd_fn(["show", explicit_bead])
        if not items:
            raise RuntimeError(f"Bead not found: {explicit_bead}")
        issue = items[0]
        labels = set(issue.get("labels") or [])
        return ("review" if "needs-review" in labels else "build", "explicit", issue)

    def scoped(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return orch_bd.sort_by_priority(
            orch_scope.filter_candidates(items, epic_id, repo, orch_bd.extract_repo)
        )

    p0_fix = pick_p0_fix(epic_id=epic_id, repo=repo, bd_json=bd_fn)
    if p0_fix:
        return ("build", "p0_process_fix", p0_fix)

    bugs = scoped(
        bd_fn(["ready", "--type", "bug", f"--exclude-label={EXCLUDE_UNBUILT}"])
    )
    if bugs:
        return ("build", "bug", bugs[0])

    reviews = scoped(bd_fn(["ready", "--label", "needs-review"]))
    if reviews:
        return _pick_review_candidate(reviews[0], run_cmd)

    tasks = scoped(
        bd_fn(["ready", "--type", "task", f"--exclude-label={EXCLUDE_TASKS}"])
    )
    if tasks:
        return ("build", "task", tasks[0])

    excl_chores = f"--exclude-label={EXCLUDE_CHORES}"
    chores_by_type = bd_fn(["ready", "--type", "chore", excl_chores])
    chores_by_label = bd_fn(
        ["ready", "--label", "chore", "--exclude-type=epic", excl_chores]
    )
    merged = {
        str(it["id"]): it for it in (*chores_by_type, *chores_by_label) if it.get("id")
    }
    chores = scoped(list(merged.values()))
    if chores:
        return ("build", "chore", chores[0])
    return None


def drained_action(
    skip_hygiene: bool,
    needs_hitl: list[dict[str, Any]],
    epic_id: str | None = None,
    repo: str | None = None,
    *,
    bd_json: BdJsonFn = orch_bd.bd_json,
) -> dict[str, Any]:
    epic = (
        None
        if skip_hygiene
        else find_hygiene_ready_epic(epic_id, repo, bd_json=bd_json)
    )
    if not epic:
        return {"action": "stop", "reason": "queue_drained", "needs_hitl": needs_hitl}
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
