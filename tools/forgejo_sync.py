#!/usr/bin/env python3
"""Temporary Forgejo <-> bd (Beads) issue sync bridge.

DEPRECATION NOTE:
  This script is a thin stopgap until upstream Beads PR #8632 (`bd gitea`)
  merges into a released `bd` version. Prompts and workflows invoke only
  `forgejo-sync <pull|push|sync>` so this script can be replaced in one place
  by `bd gitea sync` with zero workflow changes.

Usage:
  forgejo-sync init-org [--org <org-name>]
  forgejo-sync sync [--repo owner/repo] [--org <org-name>] [--bd-dir path]
  forgejo-sync push [--repo owner/repo] [--bd-dir path]
  forgejo-sync pull [--repo owner/repo] [--org <org-name>] [--bd-dir path]
  forgejo-sync pr --epic <epic-id> --head <branch> [--base <root>] [--repo owner/repo] [--notes <text> | --notes-file <path>]
  forgejo-sync attach --bead <bead-id> [--repo owner/repo] <file1> [file2 ...]
"""

from __future__ import annotations

import argparse
import sys
import urllib.parse
from pathlib import Path

_LIB_DIR = str(Path(__file__).resolve().parent / "lib")
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)

from forgejo_client import (  # noqa: E402
    LABEL_COLORS,
    ForgejoClient,
    ForgejoError,
    load_dotenv,
    resolve_config as _resolve_config,
    resolve_org as _resolve_org,
)
from forgejo_sync_ops import (  # noqa: E402
    BD_COMMENT_MARKER_RE,
    BD_MARKER_RE,
    FJ_COMMENT_MARKER_RE,
    FJ_ORIGIN_MARKER_RE,
    HITL_CMD_RE,
    REPO_LINE_RE,
    discover_repos as _discover_repos,
    export_bd_issues,
    extract_repo,
    parse_hitl_command,
    process_forgejo_comments as _process_forgejo_comments,
    run_bd,
    sync_pull as _sync_pull,
    sync_push as _sync_push,
)


def resolve_config(args: argparse.Namespace) -> tuple[str, str]:
    return _resolve_config(args, dotenv_loader=load_dotenv)


def resolve_org(args: argparse.Namespace) -> str:
    return _resolve_org(args, dotenv_loader=load_dotenv)


def discover_repos(client: ForgejoClient, bd_dir: str | None, org: str) -> list[str]:
    return _discover_repos(client, bd_dir, org, export_issues=export_bd_issues)


def sync_push(client: ForgejoClient, bd_dir: str | None, filter_repo: str | None) -> None:
    _sync_push(client, bd_dir, filter_repo, export_issues=export_bd_issues)


def process_forgejo_comments(
    client: ForgejoClient, bd_dir: str | None, repo: str, open_issues: list[dict]
) -> tuple[int, int]:
    return _process_forgejo_comments(
        client,
        bd_dir,
        repo,
        open_issues,
        export_issues=export_bd_issues,
        bd_runner=run_bd,
    )


def sync_pull(client: ForgejoClient, bd_dir: str | None, repo: str) -> None:
    _sync_pull(
        client,
        bd_dir,
        repo,
        export_issues=export_bd_issues,
        bd_runner=run_bd,
    )


def open_epic_pr(
    client: ForgejoClient,
    bd_dir: str | None,
    epic_id: str,
    head_branch: str,
    base_branch: str | None,
    filter_repo: str | None,
    extra_notes: str | None = None,
) -> None:
    issues = export_bd_issues(bd_dir)
    by_id = {i["id"]: i for i in issues}
    epic = by_id.get(epic_id)
    if not epic:
        raise SystemExit(f"ERROR: epic '{epic_id}' not found in bd.")

    repo = filter_repo or extract_repo(epic, by_id)
    if not repo:
        raise SystemExit(f"ERROR: could not determine Forgejo repo for epic '{epic_id}' (pass --repo owner/repo).")

    if not base_branch:
        repo_info = client.request("GET", f"/repos/{repo}")
        default_br = (repo_info.get("default_branch") if isinstance(repo_info, dict) else "") or ""
        base_branch = default_br.strip() or "base"

    # Ensure target base branch exists on Forgejo before opening the PR
    try:
        client.request("GET", f"/repos/{repo}/branches/{urllib.parse.quote(base_branch, safe='')}")
    except RuntimeError as e:
        raise SystemExit(
            f"ERROR: target base branch '{base_branch}' does not exist on Forgejo repo '{repo}'. "
            f"Push '{base_branch}' first or pass --base <branch>.\n({e})"
        ) from e

    # Map bd IDs -> Forgejo issue numbers so the PR links epic & all child issues
    fj_by_bd: dict[str, int] = {}
    for fj in client.list_issues(repo, state="all"):
        m = BD_MARKER_RE.search(fj.get("body") or "")
        if m:
            fj_by_bd[m.group(1)] = fj["number"]

    prefix = f"{epic_id}."
    children = sorted(
        (i for i in issues if i["id"].startswith(prefix)),
        key=lambda x: x["id"],
    )

    pr_title = f"[{epic_id}] {epic['title']}"
    lines: list[str] = []
    if epic.get("description"):
        lines.append((epic["description"] or "").strip())
        lines.append("")

    if epic_id in fj_by_bd:
        lines.append(f"Closes #{fj_by_bd[epic_id]}")
    if children:
        lines.append("")
        lines.append("### Included Beads")
        for ch in children:
            cid = ch["id"]
            ref = f" (#{fj_by_bd[cid]})" if cid in fj_by_bd else ""
            status = (ch.get("status") or "open").lower()
            mark = "x" if status == "closed" else " "
            lines.append(f"- [{mark}] `{cid}`{ref}: {ch.get('title', '')}")

    hygiene_notes = [
        (c.get("text") or c.get("body") or "").strip()
        for c in (epic.get("comments") or [])
        if "HYGIENE" in (c.get("text") or c.get("body") or "")
    ]
    if hygiene_notes:
        lines.append("")
        lines.append("### Hygiene & Pre-Merge Verification")
        lines.append(hygiene_notes[-1])

    if extra_notes and extra_notes.strip():
        lines.append("")
        lines.append("### Notes")
        lines.append(extra_notes.strip())

    lines.append("")
    lines.append(f"<!-- bd-epic-pr: {epic_id} -->")
    pr_body = "\n".join(lines).strip() + "\n"

    # Idempotent: update existing open PR for head -> base, otherwise create one
    existing_pr = None
    for pr in client.list_pulls(repo, state="open"):
        head_ref = (pr.get("head") or {}).get("ref")
        base_ref = (pr.get("base") or {}).get("ref")
        if head_ref == head_branch and base_ref == base_branch:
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
        print(f"[pr] Updated existing PR #{num} ({head_branch} -> {base_branch}): {pr_url}")
    else:
        created = client.request(
            "POST",
            f"/repos/{repo}/pulls",
            {"title": pr_title, "body": pr_body, "head": head_branch, "base": base_branch},
        )
        assert isinstance(created, dict)
        num = created["number"]
        pr_url = created.get("html_url") or f"{repo}!{num}"
        print(f"[pr] Opened PR #{num} ({head_branch} -> {base_branch}): {pr_url}")


def attach_files_to_bead(
    client: ForgejoClient,
    bd_dir: str | None,
    bead_id: str,
    file_paths: list[str],
    filter_repo: str | None,
) -> None:
    issues = export_bd_issues(bd_dir)
    by_id = {i["id"]: i for i in issues}
    issue = by_id.get(bead_id)
    if not issue:
        raise SystemExit(f"ERROR: bead '{bead_id}' not found in bd.")

    repo = filter_repo or extract_repo(issue, by_id)
    if not repo:
        raise SystemExit(
            f"ERROR: could not determine Forgejo repo for bead '{bead_id}' (pass --repo owner/repo)."
        )

    def find_issue_number() -> int | None:
        for fj in client.list_issues(repo, state="all"):
            m = BD_MARKER_RE.search(fj.get("body") or "")
            if m and m.group(1) == bead_id:
                return int(fj["number"])
        return None

    num = find_issue_number()
    if num is None:
        sync_push(client, bd_dir, repo)
        num = find_issue_number()
    if num is None:
        raise SystemExit(f"ERROR: could not find or create Forgejo issue for bead '{bead_id}' in '{repo}'.")

    existing_assets = {a.get("name"): a.get("id") for a in client.list_issue_assets(repo, num)}
    for raw_path in file_paths:
        p = Path(raw_path)
        if not p.is_file():
            raise SystemExit(f"ERROR: attachment file not found: {raw_path}")
        if p.name in existing_assets and existing_assets[p.name] is not None:
            client.delete_issue_asset(repo, num, int(existing_assets[p.name]))
        uploaded = client.upload_issue_asset(repo, num, p)
        dl_url = uploaded.get("browser_download_url") or p.name
        print(f"[attach] {repo}#{num} ({bead_id}): attached {p.name} ({dl_url})")


def main() -> int:
    parser = argparse.ArgumentParser(description="Temporary Forgejo <-> bd issue sync bridge")
    parser.add_argument("action", choices=["init-org", "push", "pull", "sync", "pr", "attach"])
    parser.add_argument("files", nargs="*", help="Attachment file paths (for action=attach)")
    parser.add_argument("--org", help="Forgejo organization name (default: GIT_ORG or llm_org)")
    parser.add_argument("--repo", help="Forgejo owner/repo slug (optional; discovers org + bd repos when omitted)")
    parser.add_argument("--bd-dir", help="Optional directory containing .beads (passed to bd -C)")
    parser.add_argument("--bead", help="Bead ID (required for attach)")
    parser.add_argument("--epic", help="Epic bead ID (required for pr)")
    parser.add_argument("--head", help="Source branch for PR (required for pr)")
    parser.add_argument("--base", default=None, help="Target root branch for PR (default: auto-detected from Forgejo repo default_branch)")
    parser.add_argument("--notes", help="Additional markdown notes to append to the PR description (for action=pr)")
    parser.add_argument("--notes-file", help="Path to a markdown file whose contents are appended to the PR description (for action=pr)")
    parser.add_argument("--url", help="Forgejo base URL (default: GIT_REMOTE_BASE or 127.0.0.1:3030)")
    parser.add_argument("--token", help="Forgejo API token (default: GIT_TOKEN or .env)")
    args = parser.parse_intermixed_args()

    url, token = resolve_config(args)
    client = ForgejoClient(url, token)

    try:
        if args.action == "init-org":
            org_name = resolve_org(args)
            org_created = client.ensure_org(org_name)
            labels_created, labels_existing = client.ensure_org_labels(org_name)
            status = "created" if org_created else "exists"
            print(
                f"[init-org] org={org_name} status={status} "
                f"labels_created={labels_created} labels_existing={labels_existing}"
            )
            return 0

        if args.action == "attach":
            if not args.bead or not args.files:
                raise SystemExit("ERROR: --bead <bead-id> and at least one file path are required for 'attach'.")
            attach_files_to_bead(client, args.bd_dir, args.bead, args.files, args.repo)
            return 0

        if args.action == "pr":
            if not args.epic or not args.head:
                raise SystemExit("ERROR: --epic and --head are required for 'pr'.")
            extra_notes = args.notes or ""
            if args.notes_file:
                nf = Path(args.notes_file)
                if not nf.is_file():
                    raise SystemExit(f"ERROR: --notes-file not found: {args.notes_file}")
                file_notes = nf.read_text(encoding="utf-8").strip()
                extra_notes = f"{extra_notes}\n\n{file_notes}".strip() if extra_notes.strip() else file_notes
            open_epic_pr(client, args.bd_dir, args.epic, args.head, args.base, args.repo, extra_notes or None)
            return 0

        if args.action in ("pull", "sync"):
            if args.repo:
                sync_pull(client, args.bd_dir, client.canonical_repo_name(args.repo))
            else:
                repos = discover_repos(client, args.bd_dir, resolve_org(args))
                if not repos and args.action == "pull":
                    raise SystemExit("ERROR: --repo owner/repo is required when no repos exist in org or bd yet.")
                for repo in repos:
                    sync_pull(client, args.bd_dir, repo)
        if args.action in ("push", "sync"):
            sync_push(client, args.bd_dir, args.repo)
    except ForgejoError as e:
        print(f"ERROR: Forgejo unreachable ({url}): {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
