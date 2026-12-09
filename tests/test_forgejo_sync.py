"""Unit tests for org-wide repo discovery, slug canonicalization,
and fail-fast errors in tools/forgejo_sync.py."""

from __future__ import annotations

import http.server
import json
import os
import socket
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import forgejo_sync  # noqa: E402


class _MockForgejoSyncHandler(http.server.BaseHTTPRequestHandler):
    state: dict = {}

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def _send_json(self, code: int, obj: object) -> None:
        raw = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_GET(self) -> None:  # noqa: N802
        path, _, query = self.path.partition("?")
        self.state["requests"].append(("GET", path, query))

        fail_status = self.state.get("fail_http_status")
        if fail_status:
            self._send_json(fail_status, {"message": "injected failure"})
            return

        # Redirect legacy repo metadata requests
        # (e.g. /api/v1/repos/admin_llm/demo -> /api/v1/repos/llm_org/demo)
        redirects: dict[str, str] = self.state.get("redirects", {})
        if path in redirects:
            self.send_response(301)
            self.send_header("Location", redirects[path])
            self.end_headers()
            return

        if path.startswith("/api/v1/orgs/") and path.endswith("/repos"):
            org = path.split("/")[4]
            if org not in self.state["org_repos"]:
                self._send_json(404, {"message": "org not found"})
                return
            all_repos = self.state["org_repos"][org]
            # Simple pagination support
            page = 1
            limit = 50
            for pair in query.split("&"):
                if pair.startswith("page="):
                    page = int(pair.split("=", 1)[1])
                elif pair.startswith("limit="):
                    limit = int(pair.split("=", 1)[1])
            start = (page - 1) * limit
            self._send_json(200, all_repos[start : start + limit])
            return

        if path.startswith("/api/v1/orgs/") and path.endswith("/labels"):
            self._send_json(200, [])
            return

        parts = path.split("/")
        # /api/v1/repos/<owner>/<repo>
        if len(parts) == 6 and parts[1:4] == ["api", "v1", "repos"]:
            slug = f"{parts[4]}/{parts[5]}"
            repo_obj = self.state["repos"].get(slug)
            if repo_obj is None:
                self._send_json(404, {"message": f"repo {slug} not found"})
                return
            self._send_json(200, repo_obj)
            return

        # /api/v1/repos/<owner>/<repo>/issues
        if (
            len(parts) == 7
            and parts[1:4] == ["api", "v1", "repos"]
            and parts[6] == "issues"
        ):
            slug = f"{parts[4]}/{parts[5]}"
            self._send_json(200, self.state["issues"].get(slug, []))
            return

        # /api/v1/repos/<owner>/<repo>/labels
        if (
            len(parts) == 7
            and parts[1:4] == ["api", "v1", "repos"]
            and parts[6] == "labels"
        ):
            self._send_json(200, [])
            return

        self._send_json(404, {"message": f"unhandled GET {path}"})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        body = self._read_json()
        self.state["requests"].append(("POST", path, body))
        parts = path.split("/")

        if (
            len(parts) == 7
            and parts[1:4] == ["api", "v1", "repos"]
            and parts[6] == "labels"
        ):
            lid = self.state["next_id"]
            self.state["next_id"] += 1
            self._send_json(
                201, {"id": lid, "name": body["name"], "color": body["color"]}
            )
            return

        if (
            len(parts) == 7
            and parts[1:4] == ["api", "v1", "repos"]
            and parts[6] == "issues"
        ):
            slug = f"{parts[4]}/{parts[5]}"
            num = self.state["next_id"]
            self.state["next_id"] += 1
            created = {
                "number": num,
                "title": body["title"],
                "body": body.get("body", ""),
                "state": "open",
                "labels": [],
            }
            self.state["issues"].setdefault(slug, []).append(created)
            self._send_json(201, created)
            return

        self._send_json(404, {"message": f"unhandled POST {path}"})


class ForgejoSyncDiscoveryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.state: dict = {
            "org_repos": {
                "llm_org": [
                    {"full_name": "llm_org/demo", "archived": False},
                    {"full_name": "llm_org/fresh_repo", "archived": False},
                    {"full_name": "llm_org/archived_repo", "archived": True},
                ]
            },
            "repos": {
                "llm_org/demo": {"full_name": "llm_org/demo", "archived": False},
                "llm_org/fresh_repo": {
                    "full_name": "llm_org/fresh_repo",
                    "archived": False,
                },
                "llm_org/archived_repo": {
                    "full_name": "llm_org/archived_repo",
                    "archived": True,
                },
                "other_org/external": {
                    "full_name": "other_org/external",
                    "archived": False,
                },
            },
            "redirects": {
                "/api/v1/repos/admin_llm/demo": "/api/v1/repos/llm_org/demo",
            },
            "issues": {},
            "requests": [],
            "next_id": 100,
            "fail_http_status": None,
        }
        _MockForgejoSyncHandler.state = self.state
        self.server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), _MockForgejoSyncHandler
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.client = forgejo_sync.ForgejoClient(self.base_url, "test-token")

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def test_list_org_repos_excludes_archived_and_discovers_all_non_archived(
        self,
    ) -> None:
        repos = self.client.list_org_repos("llm_org")
        names = [r["full_name"] for r in repos]
        self.assertEqual(names, ["llm_org/demo", "llm_org/fresh_repo"])

    def test_list_org_repos_paginates_past_50_entries(self) -> None:
        self.state["org_repos"]["big_org"] = [
            {"full_name": f"big_org/repo-{i:02d}", "archived": i == 50}
            for i in range(52)
        ]
        repos = self.client.list_org_repos("big_org")
        names = [r["full_name"] for r in repos]
        self.assertEqual(len(names), 51)
        self.assertNotIn("big_org/repo-50", names)
        self.assertIn("big_org/repo-51", names)

    def test_pull_without_repo_uses_default_llm_org_when_bd_is_empty(self) -> None:
        clean_env = {k: v for k, v in os.environ.items() if k != "GIT_ORG"}
        with (
            mock.patch.object(forgejo_sync, "export_bd_issues", return_value=[]),
            mock.patch.object(forgejo_sync, "load_dotenv", return_value={}),
            mock.patch.dict(os.environ, clean_env, clear=True),
            mock.patch.object(
                sys,
                "argv",
                [
                    "forgejo-sync",
                    "pull",
                    "--url",
                    self.base_url,
                    "--token",
                    "test-token",
                ],
            ),
        ):
            rc = forgejo_sync.main()

        self.assertEqual(rc, 0)
        issue_get_paths = [
            req[1]
            for req in self.state["requests"]
            if req[0] == "GET" and req[1].endswith("/issues")
        ]
        self.assertEqual(
            issue_get_paths,
            [
                "/api/v1/repos/llm_org/demo/issues",
                "/api/v1/repos/llm_org/fresh_repo/issues",
            ],
        )

    def test_discover_repos_merges_org_and_bd_and_canonicalizes_redirects(self) -> None:
        bd_issues = [
            {
                "id": "bd-1",
                "title": "Legacy",
                "status": "open",
                "description": "Repo: admin_llm/demo",
            },
            {
                "id": "bd-2",
                "title": "Current",
                "status": "open",
                "description": "Repo: llm_org/demo",
            },
            {
                "id": "bd-3",
                "title": "External",
                "status": "open",
                "description": "Repo: other_org/external",
            },
        ]
        with mock.patch.object(
            forgejo_sync, "export_bd_issues", return_value=bd_issues
        ):
            repos = forgejo_sync.discover_repos(self.client, None, "llm_org")

        self.assertEqual(
            repos,
            ["llm_org/demo", "llm_org/fresh_repo", "other_org/external"],
        )

    def test_sync_without_repo_never_double_processes_legacy_redirect(self) -> None:
        bd_issues = [
            {
                "id": "bd-1",
                "title": "Legacy bead",
                "status": "open",
                "description": "Repo: admin_llm/demo",
                "labels": [],
                "comments": [],
            },
            {
                "id": "bd-2",
                "title": "Canonical bead",
                "status": "open",
                "description": "Repo: llm_org/demo",
                "labels": [],
                "comments": [],
            },
        ]
        with (
            mock.patch.object(forgejo_sync, "export_bd_issues", return_value=bd_issues),
            mock.patch.dict(os.environ, {"GIT_ORG": "llm_org"}, clear=False),
            mock.patch.object(
                sys,
                "argv",
                [
                    "forgejo-sync",
                    "sync",
                    "--url",
                    self.base_url,
                    "--token",
                    "test-token",
                ],
            ),
        ):
            rc = forgejo_sync.main()

        self.assertEqual(rc, 0)
        issue_get_paths = [
            req[1]
            for req in self.state["requests"]
            if req[0] == "GET" and req[1].endswith("/issues")
        ]
        # Never queried admin_llm/demo/issues directly
        self.assertNotIn("/api/v1/repos/admin_llm/demo/issues", issue_get_paths)
        # Discovered fresh_repo even though bd has no beads for it
        self.assertIn("/api/v1/repos/llm_org/fresh_repo/issues", issue_get_paths)
        # llm_org/demo queried once for pull (state=open) and once for push (state=all)
        self.assertEqual(issue_get_paths.count("/api/v1/repos/llm_org/demo/issues"), 2)
        # Both beads pushed to llm_org/demo
        self.assertEqual(len(self.state["issues"].get("llm_org/demo", [])), 2)

    def test_http_error_exits_nonzero_with_clear_stderr(self) -> None:
        self.state["fail_http_status"] = 500
        res = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools" / "forgejo_sync.py"),
                "pull",
                "--url",
                self.base_url,
                "--token",
                "test-token",
            ],
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, "GIT_ORG": "llm_org"},
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("ERROR: Forgejo unreachable", res.stderr)
        self.assertIn("500", res.stderr)

    def test_connection_error_exits_nonzero_with_clear_stderr(self) -> None:
        # Allocate and immediately close a local port so connection is refused
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            dead_port = s.getsockname()[1]

        res = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools" / "forgejo_sync.py"),
                "sync",
                "--url",
                f"http://127.0.0.1:{dead_port}",
                "--token",
                "test-token",
            ],
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, "GIT_ORG": "llm_org"},
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("ERROR: Forgejo unreachable", res.stderr)


if __name__ == "__main__":
    unittest.main()
