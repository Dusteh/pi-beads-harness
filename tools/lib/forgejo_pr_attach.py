"""Forgejo epic PR creation/update and bead file attachment helpers."""

from __future__ import annotations

import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from forgejo_client import ForgejoClient
from forgejo_sync_ops import (
    BD_MARKER_RE,
    export_bd_issues,
    extract_repo,
    sync_push,
)


@dataclass(frozen=True)
class EpicPrOptions:
    """Parameters for opening or updating an epic pull request."""

    epic_id: str
    head_branch: str
    base_branch: str | None = None
    filter_repo: str | None = None
    extra_notes: str | None = None


def _resolve_base_branch(
    client: ForgejoClient, repo: str, base_branch: str | None
) -> str:
    resolved = base_branch
    if not resolved:
        repo_info = client.request("GET", f"/repos/{repo}")
        default_br = (
            repo_info.get("default_branch")
            if isinstance(repo_info, dict)
            else ""
        ) or ""
        resolved = default_br.strip() or "base"

    quoted = urllib.parse.quote(resolved, safe="")
    try:
        client.request("GET", f"/repos/{repo}/branches/{quoted}")
    except RuntimeError as e:
        raise SystemExit(
            f"ERROR: target base branch '{resolved}' does not exist on "
            f"Forgejo repo '{repo}'. Push '{resolved}' first or pass "
            f"--base <branch>.\n({e})"
        ) from e
    return resolved


def _map_bd_to_forgejo(client: ForgejoClient, repo: str) -> dict[str, int]:
    fj_by_bd: dict[str, int] = {}
    for fj in client.list_issues(repo, state="all"):
        m = BD_MARKER_RE.search(fj.get("body") or "")
        if m:
            fj_by_bd[m.group(1)] = fj["number"]
    return fj_by_bd


def _format_included_beads(
    children: list[dict], fj_by_bd: dict[str, int]
) -> list[str]:
    if not children:
        return []
    out = ["", "### Included Beads"]
    for ch in children:
        cid = ch["id"]
        ref = f" (#{fj_by_bd[cid]})" if cid in fj_by_bd else ""
        mark = "x" if (ch.get("status") or "open").lower() == "closed" else " "
        out.append(f"- [{mark}] `{cid}`{ref}: {ch.get('title', '')}")
    return out


def _latest_hygiene_note(epic: dict) -> str | None:
    notes = []
    for comment in epic.get("comments") or []:
        text = (comment.get("text") or comment.get("body") or "").strip()
        if "HYGIENE" in text:
            notes.append(text)
    return notes[-1] if notes else None


def _build_epic_pr_body(
    epic: dict,
    children: list[dict],
    fj_by_bd: dict[str, int],
    extra_notes: str | None,
) -> str:
    epic_id = epic["id"]
    lines: list[str] = []
    desc = (epic.get("description") or "").strip()
    if desc:
        lines.extend([desc, ""])
    if epic_id in fj_by_bd:
        lines.append(f"Closes #{fj_by_bd[epic_id]}")
    lines.extend(_format_included_beads(children, fj_by_bd))

    hygiene = _latest_hygiene_note(epic)
    if hygiene:
        lines.extend(["", "### Hygiene & Pre-Merge Verification", hygiene])
    if extra_notes and extra_notes.strip():
        lines.extend(["", "### Notes", extra_notes.strip()])

    lines.extend(["", f"<!-- bd-epic-pr: {epic_id} -->"])
    return "\n".join(lines).strip() + "\n"


def _upsert_epic_pr(
    client: ForgejoClient,
    repo: str,
    options: EpicPrOptions,
    base_branch: str,
    pr_title: str,
    pr_body: str,
) -> None:
    existing_pr = None
    for pr in client.list_pulls(repo, state="open"):
        head_ref = (pr.get("head") or {}).get("ref")
        base_ref = (pr.get("base") or {}).get("ref")
        if head_ref == options.head_branch and base_ref == base_branch:
            existing_pr = pr
            break

    if existing_pr:
        num = existing_pr["number"]
        updated = client.request(
            "PATCH",
            f"/repos/{repo}/pulls/{num}",
            {"title": pr_title, "body": pr_body},
        )
        assert isinstance(updated, dict)
        pr_url = updated.get("html_url") or f"{repo}!{num}"
        print(
            f"[pr] Updated existing PR #{num} "
            f"({options.head_branch} -> {base_branch}): {pr_url}"
        )
        return

    created = client.request(
        "POST",
        f"/repos/{repo}/pulls",
        {
            "title": pr_title,
            "body": pr_body,
            "head": options.head_branch,
            "base": base_branch,
        },
    )
    assert isinstance(created, dict)
    num = created["number"]
    pr_url = created.get("html_url") or f"{repo}!{num}"
    print(
        f"[pr] Opened PR #{num} "
        f"({options.head_branch} -> {base_branch}): {pr_url}"
    )


def open_epic_pr(
    client: ForgejoClient,
    bd_dir: str | None,
    options: EpicPrOptions,
    *,
    export_issues: Callable[[str | None], list[dict]] = export_bd_issues,
) -> None:
    issues = export_issues(bd_dir)
    by_id = {i["id"]: i for i in issues}
    epic = by_id.get(options.epic_id)
    if not epic:
        raise SystemExit(f"ERROR: epic '{options.epic_id}' not found in bd.")

    repo = options.filter_repo or extract_repo(epic, by_id)
    if not repo:
        raise SystemExit(
            f"ERROR: could not determine Forgejo repo for epic "
            f"'{options.epic_id}' (pass --repo owner/repo)."
        )

    base_branch = _resolve_base_branch(client, repo, options.base_branch)
    fj_by_bd = _map_bd_to_forgejo(client, repo)
    prefix = f"{options.epic_id}."
    children = sorted(
        (i for i in issues if i["id"].startswith(prefix)),
        key=lambda x: x["id"],
    )
    pr_title = f"[{options.epic_id}] {epic['title']}"
    pr_body = _build_epic_pr_body(epic, children, fj_by_bd, options.extra_notes)
    _upsert_epic_pr(client, repo, options, base_branch, pr_title, pr_body)


def _find_forgejo_issue_number(
    client: ForgejoClient, repo: str, bead_id: str
) -> int | None:
    for fj in client.list_issues(repo, state="all"):
        m = BD_MARKER_RE.search(fj.get("body") or "")
        if m and m.group(1) == bead_id:
            return int(fj["number"])
    return None


def attach_files_to_bead(
    client: ForgejoClient,
    bd_dir: str | None,
    bead_id: str,
    file_paths: list[str],
    filter_repo: str | None = None,
) -> None:
    issues = export_bd_issues(bd_dir)
    by_id = {i["id"]: i for i in issues}
    issue = by_id.get(bead_id)
    if not issue:
        raise SystemExit(f"ERROR: bead '{bead_id}' not found in bd.")

    repo = filter_repo or extract_repo(issue, by_id)
    if not repo:
        raise SystemExit(
            f"ERROR: could not determine Forgejo repo for bead '{bead_id}' "
            f"(pass --repo owner/repo)."
        )

    num = _find_forgejo_issue_number(client, repo, bead_id)
    if num is None:
        sync_push(client, bd_dir, repo, export_issues=export_bd_issues)
        num = _find_forgejo_issue_number(client, repo, bead_id)
    if num is None:
        raise SystemExit(
            f"ERROR: could not find or create Forgejo issue for bead "
            f"'{bead_id}' in '{repo}'."
        )

    existing_assets = {
        a.get("name"): a.get("id") for a in client.list_issue_assets(repo, num)
    }
    for raw_path in file_paths:
        p = Path(raw_path)
        if not p.is_file():
            raise SystemExit(f"ERROR: attachment file not found: {raw_path}")
        if p.name in existing_assets and existing_assets[p.name] is not None:
            client.delete_issue_asset(repo, num, int(existing_assets[p.name]))
        uploaded = client.upload_issue_asset(repo, num, p)
        dl_url = uploaded.get("browser_download_url") or p.name
        print(
            f"[attach] {repo}#{num} ({bead_id}): attached {p.name} ({dl_url})"
        )
