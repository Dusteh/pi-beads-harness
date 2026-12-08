"""Unit tests for Forgejo organization creation, org-level label pre-population, and org-parented repo sync."""

from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import forgejo_sync  # noqa: E402


class _MockForgejoHandler(http.server.BaseHTTPRequestHandler):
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
        path = self.path.split("?", 1)[0]
        self.state["requests"].append(("GET", path))

        if path.startswith("/api/v1/orgs/") and path.endswith("/labels"):
            org = path.split("/")[4]
            if org not in self.state["orgs"]:
                self._send_json(404, {"message": "not found"})
                return
            self._send_json(200, list(self.state["org_labels"].get(org, {}).values()))
            return

        if path.startswith("/api/v1/orgs/"):
            org = path.split("/")[4]
            if org in self.state["orgs"]:
                self._send_json(200, {"username": org, "id": 1})
            else:
                self._send_json(404, {"message": "not found"})
            return

        if path.startswith("/api/v1/repos/") and path.endswith("/labels"):
            parts = path.split("/")
            repo = f"{parts[4]}/{parts[5]}"
            self._send_json(200, list(self.state["repo_labels"].get(repo, {}).values()))
            return

        self._send_json(404, {"message": f"unhandled GET {path}"})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        body = self._read_json()
        self.state["requests"].append(("POST", path, body))

        if path == "/api/v1/orgs":
            org = body["username"]
            if org in self.state["orgs"]:
                self._send_json(422, {"message": "org already exists"})
                return
            self.state["orgs"].add(org)
            self.state["org_labels"].setdefault(org, {})
            self._send_json(201, {"username": org, "id": 1})
            return

        if path.startswith("/api/v1/orgs/") and path.endswith("/labels"):
            org = path.split("/")[4]
            labels = self.state["org_labels"].setdefault(org, {})
            name = body["name"]
            lid = self.state["next_id"]
            self.state["next_id"] += 1
            entry = {"id": lid, "name": name, "color": body["color"]}
            labels[name] = entry
            self._send_json(201, entry)
            return

        if path.startswith("/api/v1/orgs/") and path.endswith("/repos"):
            org = path.split("/")[4]
            repo = f"{org}/{body['name']}"
            if repo in self.state["repos"]:
                self._send_json(409, {"message": "repo exists"})
                return
            self.state["repos"].add(repo)
            self._send_json(201, {"full_name": repo})
            return

        if path.startswith("/api/v1/repos/") and path.endswith("/labels"):
            parts = path.split("/")
            repo = f"{parts[4]}/{parts[5]}"
            labels = self.state["repo_labels"].setdefault(repo, {})
            name = body["name"]
            lid = self.state["next_id"]
            self.state["next_id"] += 1
            entry = {"id": lid, "name": name, "color": body["color"]}
            labels[name] = entry
            self._send_json(201, entry)
            return

        self._send_json(404, {"message": f"unhandled POST {path}"})


class ForgejoOrgSetupTest(unittest.TestCase):
    def setUp(self) -> None:
        self.state = {
            "orgs": set(),
            "org_labels": {},
            "repo_labels": {},
            "repos": set(),
            "requests": [],
            "next_id": 100,
        }
        _MockForgejoHandler.state = self.state
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockForgejoHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.client = forgejo_sync.ForgejoClient(self.base_url, "test-token")

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def test_ensure_org_and_org_labels_idempotent(self) -> None:
        self.assertTrue(self.client.ensure_org("llm_org"))
        self.assertFalse(self.client.ensure_org("llm_org"))
        self.assertIn("llm_org", self.state["orgs"])

        created, existing = self.client.ensure_org_labels("llm_org")
        self.assertEqual(created, len(forgejo_sync.LABEL_COLORS))
        self.assertEqual(existing, 0)
        for required in ("P0", "P1", "P2", "P3", "bug", "chore", "epic", "feature", "harness", "task", "needs-plan"):
            self.assertIn(required, self.state["org_labels"]["llm_org"])

        # Re-running is idempotent (0 newly created)
        created2, existing2 = self.client.ensure_org_labels("llm_org")
        self.assertEqual(created2, 0)
        self.assertEqual(existing2, len(forgejo_sync.LABEL_COLORS))

    def test_ensure_labels_reuses_org_labels_without_duplicating_repo_labels(self) -> None:
        self.client.ensure_org("llm_org")
        self.client.ensure_org_labels("llm_org")

        ids = self.client.ensure_labels("llm_org/demo", ["bug", "P1", "custom-only"])
        self.assertEqual(len(ids), 3)
        # bug and P1 must come from org_labels and NOT be duplicated into repo_labels
        self.assertNotIn("bug", self.state["repo_labels"].get("llm_org/demo", {}))
        self.assertNotIn("P1", self.state["repo_labels"].get("llm_org/demo", {}))
        # custom-only wasn't at org level so it gets created at repo level
        self.assertIn("custom-only", self.state["repo_labels"].get("llm_org/demo", {}))

    def test_cli_init_org_creates_org_and_labels(self) -> None:
        res = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools" / "forgejo_sync.py"),
                "init-org",
                "--org",
                "llm_org",
                "--url",
                self.base_url,
                "--token",
                "test-token",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("[init-org] org=llm_org status=created", res.stdout)
        self.assertIn("llm_org", self.state["orgs"])
        self.assertEqual(len(self.state["org_labels"]["llm_org"]), len(forgejo_sync.LABEL_COLORS))

    def test_sync_forgejo_script_creates_org_and_uses_org_repo_endpoint(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            # Copy sync-forgejo.sh + minimal tools/forgejo_sync.py wrapper via symlink
            (td_path / "tools").mkdir()
            (td_path / "tools" / "forgejo_sync.py").symlink_to(ROOT / "tools" / "forgejo_sync.py")
            script_copy = td_path / "sync-forgejo.sh"
            script_copy.write_text((ROOT / "sync-forgejo.sh").read_text(encoding="utf-8"), encoding="utf-8")
            script_copy.chmod(0o755)
            (td_path / ".env").write_text(
                f"FORGEJO_HTTP_PORT={self.port}\nGIT_USER=admin_llm\nGIT_ORG=llm_org\nGIT_TOKEN=test-token\n",
                encoding="utf-8",
            )

            res = subprocess.run(
                [str(script_copy), "--init-org"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("llm_org", self.state["orgs"])
            self.assertEqual(len(self.state["org_labels"]["llm_org"]), len(forgejo_sync.LABEL_COLORS))

            # Verify sync-forgejo.sh posts to /orgs/${GIT_ORG}/repos and never /user/repos
            script_text = script_copy.read_text(encoding="utf-8")
            self.assertIn("/orgs/${GIT_ORG}/repos", script_text)
            self.assertNotIn("/user/repos", script_text)


if __name__ == "__main__":
    unittest.main()
