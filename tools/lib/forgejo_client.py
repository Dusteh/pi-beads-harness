"""Forgejo API client, configuration helpers, and label palette."""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent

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


def resolve_config(
    args: argparse.Namespace,
    *,
    dotenv_loader: Callable[[Path], dict[str, str]] | None = None,
) -> tuple[str, str]:
    dotenv = (dotenv_loader or load_dotenv)(_REPO_ROOT / ".env")
    token = args.token or os.environ.get("GIT_TOKEN") or dotenv.get("GIT_TOKEN", "")
    url = args.url or os.environ.get("GIT_REMOTE_BASE") or ""
    if not url:
        port = os.environ.get("FORGEJO_HTTP_PORT") or dotenv.get(
            "FORGEJO_HTTP_PORT", "3030"
        )
        url = f"http://127.0.0.1:{port}"
    url = url.rstrip("/")
    if not token or token == "replace-with-forgejo-token":
        raise SystemExit("ERROR: GIT_TOKEN not configured (set env var or .env).")
    return url, token


def resolve_org(
    args: argparse.Namespace,
    *,
    dotenv_loader: Callable[[Path], dict[str, str]] | None = None,
) -> str:
    dotenv = (dotenv_loader or load_dotenv)(_REPO_ROOT / ".env")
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

    def _send(
        self, req: urllib.request.Request, desc: str, *, timeout: int = 15
    ) -> object:
        for attempt in range(self.retries):
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    raw = resp.read().decode("utf-8")
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", errors="replace")
                raise ForgejoError(f"{desc} -> HTTP {e.code}: {body}") from e
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                if attempt == self.retries - 1:
                    raise ForgejoError(f"{desc} connection error: {e}") from e
                if self.retry_delay > 0:
                    time.sleep(self.retry_delay)
        return {}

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
        return self._send(req, f"Forgejo {method} {path}", timeout=15)

    def _paginate(
        self, path: str, params: dict[str, object] | None = None
    ) -> list[dict]:
        items: list[dict] = []
        page = 1
        while True:
            q = urllib.parse.urlencode({**(params or {}), "limit": 50, "page": page})
            batch = self.request("GET", f"{path}?{q}")
            if not isinstance(batch, list) or not batch:
                break
            items.extend(batch)
            if len(batch) < 50:
                break
            page += 1
        return items

    def list_org_repos(self, org: str) -> list[dict]:
        repos: list[dict] = []
        for r in self._paginate(f"/orgs/{org}/repos"):
            if not isinstance(r, dict):
                continue
            full_name = str(r.get("full_name") or "").strip()
            if full_name:
                self._canonical_repo_cache[full_name] = full_name
            if not r.get("archived"):
                repos.append(r)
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
        items = self._paginate(
            f"/repos/{repo}/issues", {"state": state, "type": "issues"}
        )
        return [i for i in items if not i.get("pull_request")]

    def list_pulls(self, repo: str, state: str = "open") -> list[dict]:
        return self._paginate(f"/repos/{repo}/pulls", {"state": state})

    def list_issue_comments(self, repo: str, number: int) -> list[dict]:
        res = self.request("GET", f"/repos/{repo}/issues/{number}/comments")
        return res if isinstance(res, list) else []

    def add_issue_comment(self, repo: str, number: int, body: str) -> dict:
        res = self.request(
            "POST", f"/repos/{repo}/issues/{number}/comments", {"body": body}
        )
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
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="attachment"; '
                f'filename="{filename}"\r\n'
                f"Content-Type: {content_type}\r\n\r\n"
            ).encode("utf-8")
            + file_bytes
            + f"\r\n--{boundary}--\r\n".encode("utf-8")
        )
        q = urllib.parse.urlencode({"name": filename})
        url = f"{self.api}/repos/{repo}/issues/{number}/assets?{q}"
        headers = {
            "Authorization": f"token {self.token}",
            "Accept": "application/json",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        }
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        res = self._send(
            req, f"Forgejo POST /repos/{repo}/issues/{number}/assets", timeout=30
        )
        assert isinstance(res, dict)
        return res

    def ensure_org(self, org_name: str, visibility: str = "private") -> bool:
        """Ensure Forgejo organization exists. True if created, False if present."""
        try:
            self.request("GET", f"/orgs/{org_name}")
            return False
        except RuntimeError as e:
            if "HTTP 404" not in str(e):
                raise
        try:
            self.request(
                "POST", "/orgs", {"username": org_name, "visibility": visibility}
            )
            return True
        except RuntimeError as e:
            if "HTTP 422" in str(e):
                return False
            raise

    def ensure_org_labels(
        self, org_name: str, labels: dict[str, str] | None = None
    ) -> tuple[int, int]:
        """Ensure default labels exist at the org level. Returns (created, existing)."""
        target = labels if labels is not None else LABEL_COLORS
        existing_list = self.request("GET", f"/orgs/{org_name}/labels?limit=100")
        items = existing_list if isinstance(existing_list, list) else []
        existing = {lb["name"]: lb["id"] for lb in items}
        created = 0
        for name, color in target.items():
            if name not in existing:
                norm_color = color if color.startswith("#") else f"#{color}"
                payload = {"name": name, "color": norm_color}
                res = self.request("POST", f"/orgs/{org_name}/labels", payload)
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
                    org_lbs = self.request("GET", f"/orgs/{owner}/labels?limit=100")
                    for lb in org_lbs if isinstance(org_lbs, list) else []:
                        merged[lb["name"]] = lb["id"]
                except RuntimeError as e:
                    if "HTTP 404" not in str(e):
                        raise
            existing = self.request("GET", f"/repos/{repo}/labels?limit=100")
            for lb in existing if isinstance(existing, list) else []:
                merged[lb["name"]] = lb["id"]
            self._label_cache[repo] = merged
        cache = self._label_cache[repo]
        ids: list[int] = []
        for name in names:
            if name not in cache:
                payload = {"name": name, "color": LABEL_COLORS.get(name, "#ededed")}
                created = self.request("POST", f"/repos/{repo}/labels", payload)
                assert isinstance(created, dict)
                cache[name] = created["id"]
            ids.append(cache[name])
        return ids
