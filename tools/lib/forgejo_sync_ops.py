"""Core bd <-> Forgejo sync operations (discovery, push, pull, comments, HITL)."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from forgejo_client import ForgejoClient

_TOOLS_DIR = Path(__file__).resolve().parent.parent

BD_MARKER_RE = re.compile(r"<!--\s*bd-id:\s*([A-Za-z0-9._-]+)\s*-->")
BD_COMMENT_MARKER_RE = re.compile(r"<!--\s*bd-comment:\s*([A-Za-z0-9._-]+)\s*-->")
FJ_COMMENT_MARKER_RE = re.compile(r"<!--\s*fj-comment:\s*(\d+)\s*-->")
FJ_ORIGIN_MARKER_RE = re.compile(r"<!--\s*fj-origin:\s*(\d+)\s*-->")
HITL_CMD_RE = re.compile(
    r"^/hitl\s+(pass|fail|retry|review|decompose)(?:\s+(.*))?$", re.IGNORECASE
)
REPO_LINE_RE = re.compile(r"^Repo:\s*([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)", re.MULTILINE)

ExportIssuesFn = Callable[[str | None], list[dict]]
BdRunnerFn = Callable[[list[str], str | None], str]


def run_bd(bd_args: list[str], bd_dir: str | None) -> str:
    cmd = ["bd", *(("-C", bd_dir) if bd_dir else ()), *bd_args]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        msg = f"Command failed ({res.returncode}): {' '.join(cmd)}\n{res.stderr}"
        raise RuntimeError(msg)
    return res.stdout


def export_bd_issues(bd_dir: str | None) -> list[dict]:
    out = run_bd(["export"], bd_dir)
    return [json.loads(ln) for raw in out.splitlines() if (ln := raw.strip())]


def extract_repo(issue: dict, all_issues: dict[str, dict]) -> str | None:
    m = REPO_LINE_RE.search(issue.get("description") or "")
    if m and "/" in m.group(1):
        return m.group(1).removesuffix(".git")
    # Epics often omit Repo:; infer from first child bead with a Repo: owner/name
    prefix = f"{issue.get('id', '')}."
    for cid, child in all_issues.items():
        if cid.startswith(prefix):
            cm = REPO_LINE_RE.search(child.get("description") or "")
            if cm and "/" in cm.group(1):
                return cm.group(1).removesuffix(".git")
    return None


def discover_repos(
    client: ForgejoClient, bd_dir: str | None, org: str,
    *, export_issues: ExportIssuesFn | None = None,
) -> list[str]:
    canonical = {
        name for r in client.list_org_repos(org)
        if (name := str(r.get("full_name") or "").strip())
    }
    issues = (export_issues or export_bd_issues)(bd_dir)
    by_id = {i["id"]: i for i in issues}
    bd_repos = sorted({r for i in issues if (r := extract_repo(i, by_id))})
    for raw_repo in bd_repos:
        canonical.add(client.canonical_repo_name(raw_repo))
    return sorted(canonical)


def _group_issues_by_repo(
    client: ForgejoClient, issues: list[dict], filter_repo: str | None
) -> tuple[dict[str, list[dict]], list[str]]:
    by_id = {i["id"]: i for i in issues}
    canonical_filter = client.canonical_repo_name(filter_repo) if filter_repo else None
    by_repo: dict[str, list[dict]] = {}
    skipped: list[str] = []
    for issue in issues:
        raw_repo = extract_repo(issue, by_id)
        if not raw_repo:
            if (issue.get("status") or "").lower() != "closed":
                skipped.append(issue["id"])
            continue
        repo = client.canonical_repo_name(raw_repo)
        if canonical_filter and repo != canonical_filter:
            continue
        by_repo.setdefault(repo, []).append(issue)
    return by_repo, skipped


def _issue_label_names(issue: dict) -> list[str]:
    names: list[str] = []
    if issue.get("issue_type"):
        names.append(str(issue["issue_type"]))
    if issue.get("priority") is not None:
        names.append(f"P{issue['priority']}")
    for lb in issue.get("labels") or []:
        if lb not in names:
            names.append(lb)
    return names


def _upsert_forgejo_issue(
    client: ForgejoClient, repo: str, issue: dict, fj_by_bd: dict[str, dict]
) -> tuple[int, bool, bool]:
    bid = issue["id"]
    title = f"[{bid}] {issue['title']}"
    state = "closed" if issue.get("status") == "closed" else "open"
    desc_body = (issue.get("description") or "").rstrip()
    body = f"{desc_body}\n\n<!-- bd-id: {bid} -->\n"
    label_ids = client.ensure_labels(repo, _issue_label_names(issue))
    if bid not in fj_by_bd:
        payload = {"title": title, "body": body, "labels": label_ids}
        created = client.request("POST", f"/repos/{repo}/issues", payload)
        assert isinstance(created, dict)
        num = created["number"]
        if state == "closed":
            client.request("PATCH", f"/repos/{repo}/issues/{num}", {"state": "closed"})
        return num, True, False
    fj = fj_by_bd[bid]
    num, cur_ids = fj["number"], sorted(lb["id"] for lb in (fj.get("labels") or []))
    needs_patch = (
        fj.get("title") != title
        or fj.get("state") != state
        or (fj.get("body") or "").strip() != body.strip()
    )
    if needs_patch:
        patch = {"title": title, "body": body, "state": state}
        client.request("PATCH", f"/repos/{repo}/issues/{num}", patch)
    labels_changed = cur_ids != sorted(label_ids)
    if labels_changed:
        path = f"/repos/{repo}/issues/{num}/labels"
        client.request("PUT", path, {"labels": label_ids})
    return num, False, needs_patch or labels_changed


def _comment_marker(comment: dict, ts: str, txt: str) -> str:
    cid = str(comment.get("id") or "").strip()
    return cid or hashlib.sha1(f"{ts}|{txt}".encode("utf-8")).hexdigest()[:12]


def _sync_bd_comments(
    client: ForgejoClient, repo: str, num: int, comments: list[dict]
) -> bool:
    if not comments:
        return False
    existing_markers = {
        m.group(1) for fc in client.list_issue_comments(repo, num)
        if (m := BD_COMMENT_MARKER_RE.search(fc.get("body") or ""))
    }
    changed = False
    for c in comments:
        txt = (c.get("text") or c.get("body") or "").strip()
        if not txt or FJ_ORIGIN_MARKER_RE.search(txt):
            continue
        ts = (c.get("created_at") or "")[:19].replace("T", " ")
        marker = _comment_marker(c, ts, txt)
        if marker in existing_markers:
            continue
        author = (c.get("author") or "Pi Agent").strip()
        prefix = f"**{author}** ({ts}):\n" if ts else f"**{author}**:\n"
        client.add_issue_comment(
            repo, num, f"{prefix}{txt}\n\n<!-- bd-comment: {marker} -->"
        )
        existing_markers.add(marker)
        changed = True
    return changed


def _sync_repo_issues(
    client: ForgejoClient, repo: str, repo_issues: list[dict]
) -> tuple[int, int]:
    fj_by_bd = {
        m.group(1): fj for fj in client.list_issues(repo, state="all")
        if (m := BD_MARKER_RE.search(fj.get("body") or ""))
    }
    created_n = updated_n = 0
    for issue in repo_issues:
        num, was_created, changed = _upsert_forgejo_issue(client, repo, issue, fj_by_bd)
        if _sync_bd_comments(client, repo, num, issue.get("comments") or []):
            changed = True
        if was_created:
            created_n += 1
        elif changed:
            updated_n += 1
    return created_n, updated_n


def sync_push(
    client: ForgejoClient, bd_dir: str | None, filter_repo: str | None,
    *, export_issues: ExportIssuesFn | None = None,
) -> None:
    issues = (export_issues or export_bd_issues)(bd_dir)
    by_repo, skipped = _group_issues_by_repo(client, issues, filter_repo)
    if skipped and not filter_repo:
        print(
            f"[push] skipped {len(skipped)} open bead(s) without a "
            f"Forgejo 'Repo: owner/repo' slug: {', '.join(skipped)}"
        )
    for repo, repo_issues in by_repo.items():
        created_n, updated_n = _sync_repo_issues(client, repo, repo_issues)
        print(
            f"[push] {repo}: {created_n} created, {updated_n} updated "
            f"({len(repo_issues)} total)"
        )


def parse_hitl_command(body: str) -> tuple[str, str] | None:
    lines = body.splitlines()
    first_idx = next((i for i, ln in enumerate(lines) if ln.strip()), None)
    if first_idx is None:
        return None
    m = HITL_CMD_RE.match(lines[first_idx].strip())
    if not m:
        return None
    action, inline = m.group(1).lower(), (m.group(2) or "").strip()
    rest = "\n".join(lines[first_idx + 1 :]).strip()
    return action, (f"{inline}\n{rest}" if (inline and rest) else (inline or rest))


def _collect_processed_comment_ids(issue: dict) -> set[str]:
    processed: set[str] = set()
    for c in issue.get("comments") or []:
        txt = c.get("text") or c.get("body") or ""
        processed.update(pm.group(1) for pm in FJ_COMMENT_MARKER_RE.finditer(txt))
        processed.update(om.group(1) for om in FJ_ORIGIN_MARKER_RE.finditer(txt))
    return processed


def _run_hitl_command(
    bd_dir: str | None, label: str, bid: str, fc_id: str, parsed: tuple[str, str]
) -> bool:
    action, notes = parsed
    bead_hitl = shutil.which("bead-hitl") or str(_TOOLS_DIR / "bead_hitl.sh")
    cmd = [bead_hitl, action, bid, "--source-comment", fc_id, "--no-sync"]
    if notes:
        cmd.extend(["--", notes])
    res = subprocess.run(cmd, cwd=bd_dir or None, capture_output=True, text=True)
    out, err = (res.stdout or "").strip(), (res.stderr or "").strip()
    if res.returncode == 0:
        print(f"[hitl] {label} /hitl {action}: {out}")
        return True
    msg = f"[hitl] {label} /hitl {action} FAILED (rc={res.returncode}): {err or out}"
    print(msg, file=sys.stderr)
    return False


def _pull_single_comment(
    bd_dir: str | None, label: str, bid: str, fc: dict, bd_runner: BdRunnerFn
) -> None:
    fc_id, fc_body = str(fc.get("id") or "").strip(), (fc.get("body") or "").strip()
    user_obj = fc.get("user") or {}
    author = (user_obj.get("login") or user_obj.get("username") or "user").strip()
    formatted = f"[Forgejo @{author}]:\n{fc_body}\n\n<!-- fj-origin: {fc_id} -->"
    bd_runner(["comment", bid, formatted], bd_dir)
    print(f"[pull-comment] {label} <- @{author} (comment #{fc_id})")


def _process_issue_comments(
    client: ForgejoClient, bd_dir: str | None, repo: str,
    fj: dict, issue: dict, bd_runner: BdRunnerFn,
) -> tuple[int, int]:
    bid, num = issue["id"], fj["number"]
    label = f"{repo}#{num} ({bid})"
    processed = _collect_processed_comment_ids(issue)
    is_hitl = "needs-hitl" in set(issue.get("labels") or [])
    hitl_handled = False
    pulled = resolved = 0
    for fc in client.list_issue_comments(repo, num):
        fc_body = (fc.get("body") or "").strip()
        fc_id = str(fc.get("id") or "").strip()
        if not fc_body or not fc_id or fc_id in processed:
            continue
        if BD_COMMENT_MARKER_RE.search(fc_body):
            continue
        parsed = parse_hitl_command(fc_body) if (is_hitl and not hitl_handled) else None
        if parsed:
            resolved += int(_run_hitl_command(bd_dir, label, bid, fc_id, parsed))
            hitl_handled = True
        else:
            _pull_single_comment(bd_dir, label, bid, fc, bd_runner)
            pulled += 1
        processed.add(fc_id)
    return pulled, resolved


def process_forgejo_comments(
    client: ForgejoClient, bd_dir: str | None, repo: str, open_issues: list[dict],
    *, export_issues: ExportIssuesFn | None = None, bd_runner: BdRunnerFn | None = None,
) -> tuple[int, int]:
    by_id = {i["id"]: i for i in (export_issues or export_bd_issues)(bd_dir)}
    runner = bd_runner or run_bd
    comments_pulled = hitl_resolved = 0
    for fj in open_issues:
        m = BD_MARKER_RE.search(fj.get("body") or "")
        issue = by_id.get(m.group(1)) if m else None
        if not issue or (issue.get("status") or "").lower() == "closed":
            continue
        if fj.get("comments") == 0:
            continue
        p, r = _process_issue_comments(client, bd_dir, repo, fj, issue, runner)
        comments_pulled, hitl_resolved = comments_pulled + p, hitl_resolved + r
    return comments_pulled, hitl_resolved


def _pull_intake_issue(
    client: ForgejoClient, bd_dir: str | None, repo: str,
    fj: dict, bd_runner: BdRunnerFn,
) -> None:
    body, num = fj.get("body") or "", fj["number"]
    url = fj.get("html_url") or f"{repo}#{num}"
    desc = f"Repo: {repo}\nSource: {url}\n\n{body}".strip()
    raw = bd_runner(
        ["create", "--title", fj["title"], "--type", "task", "--priority", "2",
         "--description", desc, "--json"],
        bd_dir,
    )
    bid = json.loads(raw[raw.find("{") :])["id"]  # skip optional NOTE prefix
    bd_runner(["label", "add", bid, "needs-plan"], bd_dir)
    new_body = f"{body.rstrip()}\n\n<!-- bd-id: {bid} -->\n"
    label_ids = client.ensure_labels(repo, ["needs-plan"])
    merged = sorted({*(lb["id"] for lb in (fj.get("labels") or [])), *label_ids})
    client.request("PATCH", f"/repos/{repo}/issues/{num}", {"body": new_body})
    client.request("PUT", f"/repos/{repo}/issues/{num}/labels", {"labels": merged})
    fj["body"] = new_body
    print(f"[pull] {repo}#{num} -> {bid} (labeled needs-plan)")


def sync_pull(
    client: ForgejoClient, bd_dir: str | None, repo: str,
    *, export_issues: ExportIssuesFn | None = None, bd_runner: BdRunnerFn | None = None,
) -> None:
    runner, pulled = bd_runner or run_bd, 0
    existing = client.list_issues(repo, state="open")
    for fj in existing:
        if not BD_MARKER_RE.search(fj.get("body") or ""):
            _pull_intake_issue(client, bd_dir, repo, fj, runner)
            pulled += 1
    c_pulled, h_resolved = process_forgejo_comments(
        client, bd_dir, repo, existing, export_issues=export_issues, bd_runner=runner
    )
    print(
        f"[pull] {repo}: {pulled} new intake issue(s), "
        f"{c_pulled} comment(s) pulled, {h_resolved} HITL command(s) resolved"
    )
