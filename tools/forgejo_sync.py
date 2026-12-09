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
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

BD_MARKER_RE = re.compile(r"<!--\s*bd-id:\s*([A-Za-z0-9._-]+)\s*-->")
BD_COMMENT_MARKER_RE = re.compile(r"<!--\s*bd-comment:\s*([A-Za-z0-9._-]+)\s*-->")
FJ_COMMENT_MARKER_RE = re.compile(r"<!--\s*fj-comment:\s*(\d+)\s*-->")
FJ_ORIGIN_MARKER_RE = re.compile(r"<!--\s*fj-origin:\s*(\d+)\s*-->")
HITL_CMD_RE = re.compile(r"^/hitl\s+(pass|fail|retry|review|decompose)(?:\s+(.*))?$", re.IGNORECASE)
REPO_LINE_RE = re.compile(r"^Repo:\s*([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)", re.MULTILINE)

LABEL_COLORS = {
    "epic": "#7057ff",
    "task": "#0075ca",
    "bug": "#d73a4a",
    "chore": "#ededed",
    "feature": "#ededed",
    "harness": "#ededed",
    "P0": "#b60205",
    "P1": "#d93f0b",
    "P2": "#fbca04",
    "P3": "#0e8a16",
    "in-progress": "#1d76db",
    "needs-review": "#fbca04",
    "needs-hitl": "#e99695",
    "hitl-required": "#d93f0b",
    "needs-plan": "#c5def5",
    "needs-decompose": "#f9d0c4",
    "decomposed-once": "#d4c5f9",
    "decomposed-parent": "#b6e3ff",
}


def load_dotenv(env_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not env_path.is_file():
        return values
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        values[k.strip()] = v.strip()
    return values


def resolve_config(args: argparse.Namespace) -> tuple[str, str]:
    dotenv = load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    token = args.token or os.environ.get("GIT_TOKEN") or dotenv.get("GIT_TOKEN", "")
    url = args.url or os.environ.get("GIT_REMOTE_BASE") or ""
    if not url:
        port = os.environ.get("FORGEJO_HTTP_PORT") or dotenv.get("FORGEJO_HTTP_PORT", "3030")
        url = f"http://127.0.0.1:{port}"
    url = url.rstrip("/")
    if not token or token == "replace-with-forgejo-token":
        raise SystemExit("ERROR: GIT_TOKEN not configured (set env var or .env).")
    return url, token


def resolve_org(args: argparse.Namespace) -> str:
    dotenv = load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    return args.org or os.environ.get("GIT_ORG") or dotenv.get("GIT_ORG") or "llm_org"


class ForgejoError(RuntimeError):
    """Raised on Forgejo connection or HTTP errors."""


class ForgejoClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        retries: int = 3,
        retry_delay: float = 0.5,
    ) -> None:
        self.api = f"{base_url}/api/v1"
        self.token = token
        self.retries = max(1, retries)
        self.retry_delay = max(0.0, retry_delay)
        self._label_cache: dict[str, dict[str, int]] = {}
        self._canonical_repo_cache: dict[str, str] = {}

    def request(self, method: str, path: str, payload: dict | None = None) -> object:
        url = f"{self.api}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {
            "Authorization": f"token {self.token}",
            "Accept": "application/json",
        }
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        for attempt in range(self.retries):
            try:
                with urllib.request.urlopen(req, timeout=15) as resp:
                    raw = resp.read().decode("utf-8")
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", errors="replace")
                raise ForgejoError(f"Forgejo {method} {path} -> HTTP {e.code}: {body}") from e
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                if attempt == self.retries - 1:
                    raise ForgejoError(f"Forgejo {method} {path} connection error: {e}") from e
                if self.retry_delay > 0:
                    time.sleep(self.retry_delay)
        return {}

    def list_org_repos(self, org: str) -> list[dict]:
        repos: list[dict] = []
        page = 1
        while True:
            q = urllib.parse.urlencode({"limit": 50, "page": page})
            batch = self.request("GET", f"/orgs/{org}/repos?{q}")
            if not isinstance(batch, list) or not batch:
                break
            for r in batch:
                if not isinstance(r, dict):
                    continue
                full_name = str(r.get("full_name") or "").strip()
                if full_name:
                    self._canonical_repo_cache[full_name] = full_name
                if not r.get("archived"):
                    repos.append(r)
            if len(batch) < 50:
                break
            page += 1
        return repos

    def canonical_repo_name(self, repo: str) -> str:
        slug = repo.strip().removesuffix(".git")
        if slug in self._canonical_repo_cache:
            return self._canonical_repo_cache[slug]
        res = self.request("GET", f"/repos/{slug}")
        full_name = slug
        if isinstance(res, dict) and res.get("full_name"):
            full_name = str(res["full_name"]).strip()
        self._canonical_repo_cache[slug] = full_name
        self._canonical_repo_cache[full_name] = full_name
        return full_name

    def list_issues(self, repo: str, state: str = "all") -> list[dict]:
        issues: list[dict] = []
        page = 1
        while True:
            q = urllib.parse.urlencode({"state": state, "type": "issues", "limit": 50, "page": page})
            batch = self.request("GET", f"/repos/{repo}/issues?{q}")
            if not isinstance(batch, list) or not batch:
                break
            issues.extend(i for i in batch if not i.get("pull_request"))
            if len(batch) < 50:
                break
            page += 1
        return issues

    def list_pulls(self, repo: str, state: str = "open") -> list[dict]:
        pulls: list[dict] = []
        page = 1
        while True:
            q = urllib.parse.urlencode({"state": state, "limit": 50, "page": page})
            batch = self.request("GET", f"/repos/{repo}/pulls?{q}")
            if not isinstance(batch, list) or not batch:
                break
            pulls.extend(batch)
            if len(batch) < 50:
                break
            page += 1
        return pulls

    def list_issue_comments(self, repo: str, number: int) -> list[dict]:
        res = self.request("GET", f"/repos/{repo}/issues/{number}/comments")
        return res if isinstance(res, list) else []

    def add_issue_comment(self, repo: str, number: int, body: str) -> dict:
        res = self.request("POST", f"/repos/{repo}/issues/{number}/comments", {"body": body})
        assert isinstance(res, dict)
        return res

    def list_issue_assets(self, repo: str, number: int) -> list[dict]:
        res = self.request("GET", f"/repos/{repo}/issues/{number}/assets")
        return res if isinstance(res, list) else []

    def delete_issue_asset(self, repo: str, number: int, asset_id: int) -> None:
        self.request("DELETE", f"/repos/{repo}/issues/{number}/assets/{asset_id}")

    def upload_issue_asset(self, repo: str, number: int, file_path: Path) -> dict:
        filename = file_path.name
        content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        file_bytes = file_path.read_bytes()
        boundary = f"----PiHarnessBoundary{uuid.uuid4().hex}"
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="attachment"; filename="{filename}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode("utf-8") + file_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")

        q = urllib.parse.urlencode({"name": filename})
        url = f"{self.api}/repos/{repo}/issues/{number}/assets?{q}"
        headers = {
            "Authorization": f"token {self.token}",
            "Accept": "application/json",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        }
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        for attempt in range(self.retries):
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    raw = resp.read().decode("utf-8")
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as e:
                err_body = e.read().decode("utf-8", errors="replace")
                raise ForgejoError(
                    f"Forgejo POST /repos/{repo}/issues/{number}/assets -> HTTP {e.code}: {err_body}"
                ) from e
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                if attempt == self.retries - 1:
                    raise ForgejoError(
                        f"Forgejo POST /repos/{repo}/issues/{number}/assets connection error: {e}"
                    ) from e
                if self.retry_delay > 0:
                    time.sleep(self.retry_delay)
        return {}

    def ensure_org(self, org_name: str, visibility: str = "private") -> bool:
        """Ensure Forgejo organization exists. Returns True if created, False if already present."""
        try:
            self.request("GET", f"/orgs/{org_name}")
            return False
        except RuntimeError as e:
            if "HTTP 404" not in str(e):
                raise
        try:
            self.request("POST", "/orgs", {"username": org_name, "visibility": visibility})
            return True
        except RuntimeError as e:
            if "HTTP 422" in str(e):
                return False
            raise

    def ensure_org_labels(
        self, org_name: str, labels: dict[str, str] | None = None
    ) -> tuple[int, int]:
        """Ensure default labels exist at the organization level. Returns (created, existing)."""
        target = labels if labels is not None else LABEL_COLORS
        existing_list = self.request("GET", f"/orgs/{org_name}/labels?limit=100")
        existing = {
            lb["name"]: lb["id"]
            for lb in (existing_list if isinstance(existing_list, list) else [])
        }
        created = 0
        for name, color in target.items():
            if name not in existing:
                norm_color = color if color.startswith("#") else f"#{color}"
                res = self.request(
                    "POST", f"/orgs/{org_name}/labels", {"name": name, "color": norm_color}
                )
                assert isinstance(res, dict)
                existing[name] = res["id"]
                created += 1
        return created, len(existing) - created

    def ensure_labels(self, repo: str, names: list[str]) -> list[int]:
        if repo not in self._label_cache:
            merged: dict[str, int] = {}
            owner = repo.split("/", 1)[0] if "/" in repo else ""
            if owner:
                try:
                    org_existing = self.request("GET", f"/orgs/{owner}/labels?limit=100")
                    for lb in (org_existing if isinstance(org_existing, list) else []):
                        merged[lb["name"]] = lb["id"]
                except RuntimeError as e:
                    if "HTTP 404" not in str(e):
                        raise
            existing = self.request("GET", f"/repos/{repo}/labels?limit=100")
            for lb in (existing if isinstance(existing, list) else []):
                merged[lb["name"]] = lb["id"]
            self._label_cache[repo] = merged
        cache = self._label_cache[repo]
        ids: list[int] = []
        for name in names:
            if name not in cache:
                color = LABEL_COLORS.get(name, "#ededed")
                created = self.request(
                    "POST", f"/repos/{repo}/labels", {"name": name, "color": color}
                )
                assert isinstance(created, dict)
                cache[name] = created["id"]
            ids.append(cache[name])
        return ids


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
