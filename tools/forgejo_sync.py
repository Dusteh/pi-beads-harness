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
import hashlib
import json
import re
import shutil
import subprocess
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

BD_MARKER_RE = re.compile(r"<!--\s*bd-id:\s*([A-Za-z0-9._-]+)\s*-->")
BD_COMMENT_MARKER_RE = re.compile(r"<!--\s*bd-comment:\s*([A-Za-z0-9._-]+)\s*-->")
FJ_COMMENT_MARKER_RE = re.compile(r"<!--\s*fj-comment:\s*(\d+)\s*-->")
FJ_ORIGIN_MARKER_RE = re.compile(r"<!--\s*fj-origin:\s*(\d+)\s*-->")
HITL_CMD_RE = re.compile(r"^/hitl\s+(pass|fail|retry|review|decompose)(?:\s+(.*))?$", re.IGNORECASE)
REPO_LINE_RE = re.compile(r"^Repo:\s*([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)", re.MULTILINE)


def resolve_config(args: argparse.Namespace) -> tuple[str, str]:
    return _resolve_config(args, dotenv_loader=load_dotenv)


def resolve_org(args: argparse.Namespace) -> str:
    return _resolve_org(args, dotenv_loader=load_dotenv)


def run_bd(bd_args: list[str], bd_dir: str | None) -> str:
    cmd = ["bd"]
    if bd_dir:
        cmd.extend(["-C", bd_dir])
    cmd.extend(bd_args)
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"Command failed ({res.returncode}): {' '.join(cmd)}\n{res.stderr}")
    return res.stdout


def export_bd_issues(bd_dir: str | None) -> list[dict]:
    out = run_bd(["export"], bd_dir)
    issues: list[dict] = []
    for line in out.splitlines():
        line = line.strip()
        if line:
            issues.append(json.loads(line))
    return issues


def extract_repo(issue: dict, all_issues: dict[str, dict]) -> str | None:
    desc = issue.get("description") or ""
    m = REPO_LINE_RE.search(desc)
    if m and "/" in m.group(1):
        return m.group(1).removesuffix(".git")
    # Epics often omit Repo:; infer from first child bead with a Repo: owner/name
    iid = issue.get("id", "")
    prefix = f"{iid}."
    for cid, child in all_issues.items():
        if cid.startswith(prefix):
            cm = REPO_LINE_RE.search(child.get("description") or "")
            if cm and "/" in cm.group(1):
                return cm.group(1).removesuffix(".git")
    return None


def discover_repos(client: ForgejoClient, bd_dir: str | None, org: str) -> list[str]:
    org_repos = client.list_org_repos(org)
    canonical: set[str] = set()
    for r in org_repos:
        full_name = str(r.get("full_name") or "").strip()
        if full_name:
            canonical.add(full_name)

    issues = export_bd_issues(bd_dir)
    by_id = {i["id"]: i for i in issues}
    bd_repos = sorted({r for i in issues if (r := extract_repo(i, by_id))})
    for raw_repo in bd_repos:
        canonical.add(client.canonical_repo_name(raw_repo))
    return sorted(canonical)


def sync_push(client: ForgejoClient, bd_dir: str | None, filter_repo: str | None) -> None:
    issues = export_bd_issues(bd_dir)
    by_id = {i["id"]: i for i in issues}
    canonical_filter = client.canonical_repo_name(filter_repo) if filter_repo else None
    by_repo: dict[str, list[dict]] = {}
    skipped_no_repo: list[str] = []
    for issue in issues:
        raw_repo = extract_repo(issue, by_id)
        if not raw_repo:
            if (issue.get("status") or "").lower() != "closed":
                skipped_no_repo.append(issue["id"])
            continue
        repo = client.canonical_repo_name(raw_repo)
        if canonical_filter and repo != canonical_filter:
            continue
        by_repo.setdefault(repo, []).append(issue)

    if skipped_no_repo and not filter_repo:
        print(
            f"[push] skipped {len(skipped_no_repo)} open bead(s) without a Forgejo 'Repo: owner/repo' slug: "
            f"{', '.join(skipped_no_repo)}"
        )

    for repo, repo_issues in by_repo.items():
        existing = client.list_issues(repo, state="all")
        fj_by_bd: dict[str, dict] = {}
        for fj in existing:
            m = BD_MARKER_RE.search(fj.get("body") or "")
            if m:
                fj_by_bd[m.group(1)] = fj

        created_n = updated_n = 0
        for issue in repo_issues:
            bid = issue["id"]
            title = f"[{bid}] {issue['title']}"
            state = "closed" if issue.get("status") == "closed" else "open"
            desc_body = (issue.get("description") or "").rstrip()
            body = f"{desc_body}\n\n<!-- bd-id: {bid} -->\n"

            label_names: list[str] = []
            if issue.get("issue_type"):
                label_names.append(str(issue["issue_type"]))
            if issue.get("priority") is not None:
                label_names.append(f"P{issue['priority']}")
            for lb in issue.get("labels") or []:
                if lb not in label_names:
                    label_names.append(lb)
            label_ids = client.ensure_labels(repo, label_names)

            issue_changed = False
            if bid not in fj_by_bd:
                created = client.request(
                    "POST",
                    f"/repos/{repo}/issues",
                    {"title": title, "body": body, "labels": label_ids},
                )
                assert isinstance(created, dict)
                num = created["number"]
                if state == "closed":
                    client.request("PATCH", f"/repos/{repo}/issues/{num}", {"state": "closed"})
                created_n += 1
            else:
                fj = fj_by_bd[bid]
                num = fj["number"]
                cur_label_ids = sorted(lb["id"] for lb in (fj.get("labels") or []))
                needs_patch = (
                    fj.get("title") != title
                    or fj.get("state") != state
                    or (fj.get("body") or "").strip() != body.strip()
                )
                if needs_patch:
                    client.request(
                        "PATCH",
                        f"/repos/{repo}/issues/{num}",
                        {"title": title, "body": body, "state": state},
                    )
                if cur_label_ids != sorted(label_ids):
                    client.request(
                        "PUT",
                        f"/repos/{repo}/issues/{num}/labels",
                        {"labels": label_ids},
                    )
                if needs_patch or cur_label_ids != sorted(label_ids):
                    issue_changed = True

            # Sync bd comments as real Forgejo issue comments (idempotent via hidden marker)
            comments = issue.get("comments") or []
            if comments:
                existing_markers: set[str] = set()
                for fc in client.list_issue_comments(repo, num):
                    m = BD_COMMENT_MARKER_RE.search(fc.get("body") or "")
                    if m:
                        existing_markers.add(m.group(1))
                for c in comments:
                    txt = (c.get("text") or c.get("body") or "").strip()
                    if not txt:
                        continue
                    # Never echo comments that originated from Forgejo back onto Forgejo
                    if FJ_ORIGIN_MARKER_RE.search(txt):
                        continue
                    ts = (c.get("created_at") or "")[:19].replace("T", " ")
                    cid = c.get("id")
                    if cid is not None and str(cid).strip():
                        marker = str(cid).strip()
                    else:
                        marker = hashlib.sha1(f"{ts}|{txt}".encode("utf-8")).hexdigest()[:12]
                    if marker in existing_markers:
                        continue
                    author = (c.get("author") or "Pi Agent").strip()
                    prefix = f"**{author}** ({ts}):\n" if ts else f"**{author}**:\n"
                    client.add_issue_comment(repo, num, f"{prefix}{txt}\n\n<!-- bd-comment: {marker} -->")
                    existing_markers.add(marker)
                    issue_changed = True

            if bid in fj_by_bd and issue_changed:
                updated_n += 1
        print(f"[push] {repo}: {created_n} created, {updated_n} updated ({len(repo_issues)} total)")


def parse_hitl_command(body: str) -> tuple[str, str] | None:
    lines = body.splitlines()
    first_idx = next((i for i, ln in enumerate(lines) if ln.strip()), None)
    if first_idx is None:
        return None
    m = HITL_CMD_RE.match(lines[first_idx].strip())
    if not m:
        return None
    action = m.group(1).lower()
    inline_notes = (m.group(2) or "").strip()
    rest_notes = "\n".join(lines[first_idx + 1 :]).strip()
    if inline_notes and rest_notes:
        notes = f"{inline_notes}\n{rest_notes}"
    else:
        notes = inline_notes or rest_notes
    return action, notes


def process_forgejo_comments(
    client: ForgejoClient, bd_dir: str | None, repo: str, open_issues: list[dict]
) -> tuple[int, int]:
    bd_issues = export_bd_issues(bd_dir)
    by_id = {i["id"]: i for i in bd_issues}
    bead_hitl = shutil.which("bead-hitl") or str(Path(__file__).resolve().parent / "bead_hitl.sh")
    comments_pulled = 0
    hitl_resolved = 0

    for fj in open_issues:
        body = fj.get("body") or ""
        m = BD_MARKER_RE.search(body)
        if not m:
            continue
        bid = m.group(1)
        issue = by_id.get(bid)
        if not issue:
            continue
        if (issue.get("status") or "").lower() == "closed":
            continue
        if fj.get("comments") == 0:
            continue

        processed_ids: set[str] = set()
        for c in issue.get("comments") or []:
            txt = c.get("text") or c.get("body") or ""
            for pm in FJ_COMMENT_MARKER_RE.finditer(txt):
                processed_ids.add(pm.group(1))
            for om in FJ_ORIGIN_MARKER_RE.finditer(txt):
                processed_ids.add(om.group(1))

        is_hitl = "needs-hitl" in set(issue.get("labels") or [])
        hitl_handled = False
        num = fj["number"]

        for fc in client.list_issue_comments(repo, num):
            fc_body = (fc.get("body") or "").strip()
            if not fc_body or BD_COMMENT_MARKER_RE.search(fc_body):
                continue
            fc_id = str(fc.get("id") or "").strip()
            if not fc_id or fc_id in processed_ids:
                continue

            if is_hitl and not hitl_handled:
                parsed = parse_hitl_command(fc_body)
                if parsed:
                    action, notes = parsed
                    cmd = [bead_hitl, action, bid, "--source-comment", fc_id, "--no-sync"]
                    if notes:
                        cmd.extend(["--", notes])
                    res = subprocess.run(cmd, cwd=bd_dir or None, capture_output=True, text=True, check=False)
                    out = (res.stdout or "").strip()
                    err = (res.stderr or "").strip()
                    if res.returncode == 0:
                        print(f"[hitl] {repo}#{num} ({bid}) /hitl {action}: {out}")
                        hitl_resolved += 1
                    else:
                        print(
                            f"[hitl] {repo}#{num} ({bid}) /hitl {action} FAILED (rc={res.returncode}): {err or out}",
                            file=sys.stderr,
                        )
                    hitl_handled = True
                    processed_ids.add(fc_id)
                    continue

            user_obj = fc.get("user") or {}
            author = (user_obj.get("login") or user_obj.get("username") or "user").strip()
            formatted = f"[Forgejo @{author}]:\n{fc_body}\n\n<!-- fj-origin: {fc_id} -->"
            run_bd(["comment", bid, formatted], bd_dir)
            processed_ids.add(fc_id)
            comments_pulled += 1
            print(f"[pull-comment] {repo}#{num} ({bid}) <- @{author} (comment #{fc_id})")

    return comments_pulled, hitl_resolved


def sync_pull(client: ForgejoClient, bd_dir: str | None, repo: str) -> None:
    existing = client.list_issues(repo, state="open")
    pulled = 0
    for fj in existing:
        body = fj.get("body") or ""
        if BD_MARKER_RE.search(body):
            continue
        num = fj["number"]
        title = fj["title"]
        url = fj.get("html_url") or f"{repo}#{num}"
        desc = f"Repo: {repo}\nSource: {url}\n\n{body}".strip()
        raw = run_bd(
            [
                "create",
                "--title",
                title,
                "--type",
                "task",
                "--priority",
                "2",
                "--description",
                desc,
                "--json",
            ],
            bd_dir,
        )
        # bd --json may emit a NOTE line before JSON
        json_start = raw.find("{")
        created = json.loads(raw[json_start:])
        bid = created["id"]
        run_bd(["label", "add", bid, "needs-plan"], bd_dir)

        new_body = f"{body.rstrip()}\n\n<!-- bd-id: {bid} -->\n"
        label_ids = client.ensure_labels(repo, ["needs-plan"])
        cur_ids = [lb["id"] for lb in (fj.get("labels") or [])]
        merged_ids = sorted(set(cur_ids + label_ids))
        client.request("PATCH", f"/repos/{repo}/issues/{num}", {"body": new_body})
        client.request("PUT", f"/repos/{repo}/issues/{num}/labels", {"labels": merged_ids})
        fj["body"] = new_body
        print(f"[pull] {repo}#{num} -> {bid} (labeled needs-plan)")
        pulled += 1
    comments_pulled, hitl_resolved = process_forgejo_comments(client, bd_dir, repo, existing)
    print(
        f"[pull] {repo}: {pulled} new intake issue(s), "
        f"{comments_pulled} comment(s) pulled, {hitl_resolved} HITL command(s) resolved"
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
