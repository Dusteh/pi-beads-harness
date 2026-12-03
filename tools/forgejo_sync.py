#!/usr/bin/env python3
"""Temporary Forgejo <-> bd (Beads) issue sync bridge.

DEPRECATION NOTE:
  This script is a thin stopgap until upstream Beads PR #8632 (`bd gitea`)
  merges into a released `bd` version. Prompts and workflows invoke only
  `forgejo-sync <pull|push|sync>` so this script can be replaced in one place
  by `bd gitea sync` with zero workflow changes.

Usage:
  forgejo-sync sync [--repo owner/repo] [--bd-dir path]
  forgejo-sync push [--repo owner/repo] [--bd-dir path]
  forgejo-sync pull --repo owner/repo [--bd-dir path]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BD_MARKER_RE = re.compile(r"<!--\s*bd-id:\s*([A-Za-z0-9._-]+)\s*-->")
REPO_LINE_RE = re.compile(r"^Repo:\s*([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)", re.MULTILINE)

LABEL_COLORS = {
    "epic": "#7057ff",
    "task": "#0075ca",
    "bug": "#d73a4a",
    "P0": "#b60205",
    "P1": "#d93f0b",
    "P2": "#fbca04",
    "P3": "#0e8a16",
    "in-progress": "#1d76db",
    "needs-review": "#fbca04",
    "needs-hitl": "#e99695",
    "needs-plan": "#c5def5",
    "needs-decompose": "#f9d0c4",
    "decomposed-once": "#d4c5f9",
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


class ForgejoClient:
    def __init__(self, base_url: str, token: str) -> None:
        self.api = f"{base_url}/api/v1"
        self.token = token
        self._label_cache: dict[str, dict[str, int]] = {}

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
        for attempt in range(5):
            try:
                with urllib.request.urlopen(req, timeout=15) as resp:
                    raw = resp.read().decode("utf-8")
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", errors="replace")
                raise RuntimeError(f"Forgejo {method} {path} -> HTTP {e.code}: {body}") from e
            except urllib.error.URLError:
                if attempt == 4:
                    raise
                time.sleep(2)
        return {}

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

    def ensure_labels(self, repo: str, names: list[str]) -> list[int]:
        if repo not in self._label_cache:
            existing = self.request("GET", f"/repos/{repo}/labels?limit=100")
            self._label_cache[repo] = {
                lb["name"]: lb["id"] for lb in (existing if isinstance(existing, list) else [])
            }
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


def sync_push(client: ForgejoClient, bd_dir: str | None, filter_repo: str | None) -> None:
    issues = export_bd_issues(bd_dir)
    by_id = {i["id"]: i for i in issues}
    by_repo: dict[str, list[dict]] = {}
    for issue in issues:
        repo = extract_repo(issue, by_id)
        if not repo:
            continue
        if filter_repo and repo != filter_repo:
            continue
        by_repo.setdefault(repo, []).append(issue)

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
            comments = issue.get("comments") or []
            if comments:
                notes = []
                for c in comments[-10:]:
                    ts = (c.get("created_at") or "")[:19].replace("T", " ")
                    txt = (c.get("text") or c.get("body") or "").strip()
                    if txt:
                        notes.append(f"- **{ts}**: {txt}")
                if notes:
                    desc_body = f"{desc_body}\n\n### Activity & Review Findings\n" + "\n".join(notes)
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
                    updated_n += 1
        print(f"[push] {repo}: {created_n} created, {updated_n} updated ({len(repo_issues)} total)")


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
        print(f"[pull] {repo}#{num} -> {bid} (labeled needs-plan)")
        pulled += 1
    print(f"[pull] {repo}: {pulled} new intake issue(s) pulled")


def main() -> int:
    parser = argparse.ArgumentParser(description="Temporary Forgejo <-> bd issue sync bridge")
    parser.add_argument("action", choices=["push", "pull", "sync"])
    parser.add_argument("--repo", help="Forgejo owner/repo slug (required for pull)")
    parser.add_argument("--bd-dir", help="Optional directory containing .beads (passed to bd -C)")
    parser.add_argument("--url", help="Forgejo base URL (default: GIT_REMOTE_BASE or 127.0.0.1:3030)")
    parser.add_argument("--token", help="Forgejo API token (default: GIT_TOKEN or .env)")
    args = parser.parse_args()

    url, token = resolve_config(args)
    client = ForgejoClient(url, token)

    if args.action in ("pull", "sync"):
        if args.repo:
            sync_pull(client, args.bd_dir, args.repo)
        else:
            issues = export_bd_issues(args.bd_dir)
            by_id = {i["id"]: i for i in issues}
            repos = sorted({r for i in issues if (r := extract_repo(i, by_id))})
            if not repos and args.action == "pull":
                raise SystemExit("ERROR: --repo owner/repo is required when no Repo: entries exist in bd yet.")
            for repo in repos:
                sync_pull(client, args.bd_dir, repo)
    if args.action in ("push", "sync"):
        sync_push(client, args.bd_dir, args.repo)
    return 0


if __name__ == "__main__":
    sys.exit(main())
