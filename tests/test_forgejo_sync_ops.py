"""Unit tests for tools/lib/forgejo_sync_ops.py extraction and helpers."""

from __future__ import annotations

import io
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
LIB_DIR = TOOLS_DIR / "lib"
for _p in (str(TOOLS_DIR), str(LIB_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import forgejo_sync  # noqa: E402
import forgejo_sync_ops  # noqa: E402


class _FakeClient:
    """Minimal in-memory ForgejoClient stand-in for sync_ops unit tests."""

    def __init__(self) -> None:
        self.org_repos: list[dict] = []
        self.canonical_map: dict[str, str] = {}
        self.issues_by_repo: dict[str, list[dict]] = {}
        self.comments_by_issue: dict[tuple[str, int], list[dict]] = {}
        self.requests: list[tuple[str, str, dict | None]] = []
        self.added_comments: list[tuple[str, int, str]] = []
        self.next_issue_num = 10

    def list_org_repos(self, org: str) -> list[dict]:
        return list(self.org_repos)

    def canonical_repo_name(self, repo: str) -> str:
        return self.canonical_map.get(repo, repo)

    def list_issues(self, repo: str, state: str = "all") -> list[dict]:
        return list(self.issues_by_repo.get(repo, []))

    def ensure_labels(self, repo: str, names: list[str]) -> list[int]:
        return [idx + 1 for idx, _ in enumerate(names)]

    def request(
        self, method: str, path: str, payload: dict | None = None
    ) -> dict:
        self.requests.append((method, path, payload))
        if method == "POST" and path.endswith("/issues"):
            num = self.next_issue_num
            self.next_issue_num += 1
            return {"number": num}
        return {}

    def list_issue_comments(self, repo: str, num: int) -> list[dict]:
        return list(self.comments_by_issue.get((repo, num), []))

    def add_issue_comment(self, repo: str, num: int, body: str) -> dict:
        self.added_comments.append((repo, num, body))
        return {"id": len(self.added_comments)}


class TestForgejoSyncOpsModule(unittest.TestCase):
    def test_reexports_from_forgejo_sync(self) -> None:
        self.assertIs(forgejo_sync.BD_MARKER_RE, forgejo_sync_ops.BD_MARKER_RE)
        self.assertIs(
            forgejo_sync.BD_COMMENT_MARKER_RE,
            forgejo_sync_ops.BD_COMMENT_MARKER_RE,
        )
        self.assertIs(
            forgejo_sync.FJ_COMMENT_MARKER_RE,
            forgejo_sync_ops.FJ_COMMENT_MARKER_RE,
        )
        self.assertIs(
            forgejo_sync.FJ_ORIGIN_MARKER_RE,
            forgejo_sync_ops.FJ_ORIGIN_MARKER_RE,
        )
        self.assertIs(forgejo_sync.HITL_CMD_RE, forgejo_sync_ops.HITL_CMD_RE)
        self.assertIs(forgejo_sync.REPO_LINE_RE, forgejo_sync_ops.REPO_LINE_RE)
        self.assertIs(forgejo_sync.run_bd, forgejo_sync_ops.run_bd)
        self.assertIs(
            forgejo_sync.export_bd_issues, forgejo_sync_ops.export_bd_issues
        )
        self.assertIs(forgejo_sync.extract_repo, forgejo_sync_ops.extract_repo)
        self.assertIs(
            forgejo_sync.parse_hitl_command, forgejo_sync_ops.parse_hitl_command
        )

    def test_extract_repo_direct_child_and_missing(self) -> None:
        child = {
            "id": "ep-1.1",
            "description": "Repo: llm_org/demo.git\nGoal: x",
        }
        epic = {"id": "ep-1", "description": "No repo line here"}
        orphan = {"id": "solo-1", "description": "No repo at all"}
        all_issues = {i["id"]: i for i in (epic, child, orphan)}

        self.assertEqual(
            forgejo_sync_ops.extract_repo(child, all_issues), "llm_org/demo"
        )
        self.assertEqual(
            forgejo_sync_ops.extract_repo(epic, all_issues), "llm_org/demo"
        )
        self.assertIsNone(forgejo_sync_ops.extract_repo(orphan, all_issues))

    def test_parse_hitl_command_valid_and_invalid(self) -> None:
        self.assertEqual(
            forgejo_sync_ops.parse_hitl_command("\n  /HITL Pass looks good\nline 2"),
            ("pass", "looks good\nline 2"),
        )
        self.assertEqual(
            forgejo_sync_ops.parse_hitl_command("/hitl fail"),
            ("fail", ""),
        )
        self.assertIsNone(forgejo_sync_ops.parse_hitl_command("   \n  "))
        self.assertIsNone(forgejo_sync_ops.parse_hitl_command("not a command"))
        self.assertIsNone(forgejo_sync_ops.parse_hitl_command("/hitl unknown"))

    def test_run_bd_raises_on_nonzero_exit(self) -> None:
        failed = subprocess.CompletedProcess(
            args=["bd", "export"], returncode=2, stdout="", stderr="boom"
        )
        with (
            mock.patch.object(subprocess, "run", return_value=failed),
            self.assertRaises(RuntimeError) as ctx,
        ):
            forgejo_sync_ops.run_bd(["export"], "/tmp/bd")
        self.assertIn("Command failed (2)", str(ctx.exception))

    def test_sync_push_creates_updates_and_skips_echo_comments(self) -> None:
        client = _FakeClient()
        client.issues_by_repo["llm_org/app"] = [
            {
                "number": 5,
                "title": "[b-2] Old title",
                "state": "open",
                "body": "Repo: llm_org/app\n\n<!-- bd-id: b-2 -->\n",
                "labels": [],
            }
        ]
        client.comments_by_issue[("llm_org/app", 5)] = [
            {"id": 99, "body": "old\n\n<!-- bd-comment: c1 -->"}
        ]
        bd_issues = [
            {
                "id": "b-1",
                "title": "New closed",
                "status": "closed",
                "issue_type": "bug",
                "priority": 1,
                "labels": ["harness"],
                "description": "Repo: llm_org/app",
                "comments": [],
            },
            {
                "id": "b-2",
                "title": "Updated",
                "status": "open",
                "description": "Repo: llm_org/app",
                "comments": [
                    {"id": "c1", "text": "already synced"},
                    {
                        "id": "c2",
                        "text": "from fj\n<!-- fj-origin: 77 -->",
                    },
                    {"id": "c3", "text": "fresh bd note", "author": "Bot"},
                ],
            },
            {
                "id": "b-norepo",
                "title": "No repo",
                "status": "open",
                "description": "missing repo",
            },
        ]
        buf = io.StringIO()
        with redirect_stdout(buf):
            forgejo_sync_ops.sync_push(
                client, None, None, export_issues=lambda _: bd_issues
            )
        out = buf.getvalue()
        self.assertIn("skipped 1 open bead(s)", out)
        self.assertIn("1 created, 1 updated (2 total)", out)
        # Closed created issue triggers POST then PATCH closed
        self.assertTrue(
            any(
                m == "PATCH" and p == "/repos/llm_org/app/issues/10"
                for m, p, _ in client.requests
            )
        )
        # Only c3 should be pushed as a new comment
        self.assertEqual(len(client.added_comments), 1)
        self.assertIn("fresh bd note", client.added_comments[0][2])
        self.assertIn("<!-- bd-comment: c3 -->", client.added_comments[0][2])

    def test_process_forgejo_comments_hitl_and_regular_pull(self) -> None:
        client = _FakeClient()
        open_issues = [
            {
                "number": 7,
                "body": "desc\n\n<!-- bd-id: b-hitl -->\n",
                "comments": 3,
            }
        ]
        client.comments_by_issue[("llm_org/app", 7)] = [
            {"id": 100, "body": "bot\n<!-- bd-comment: 1 -->"},
            {"id": 101, "body": "/hitl pass verified"},
            {
                "id": 102,
                "body": "regular feedback",
                "user": {"login": "alice"},
            },
        ]
        bd_issues = [
            {
                "id": "b-hitl",
                "status": "open",
                "labels": ["needs-hitl"],
                "comments": [],
            }
        ]
        bd_calls: list[list[str]] = []

        def fake_run_bd(args: list[str], bd_dir: str | None) -> str:
            bd_calls.append(args)
            return ""

        ok_proc = subprocess.CompletedProcess(
            args=["bead-hitl"], returncode=0, stdout="ok", stderr=""
        )
        buf = io.StringIO()
        with (
            mock.patch.object(subprocess, "run", return_value=ok_proc),
            redirect_stdout(buf),
        ):
            pulled, resolved = forgejo_sync_ops.process_forgejo_comments(
                client,
                None,
                "llm_org/app",
                open_issues,
                export_issues=lambda _: bd_issues,
                bd_runner=fake_run_bd,
            )
        self.assertEqual((pulled, resolved), (1, 1))
        self.assertEqual(len(bd_calls), 1)
        self.assertIn("@alice", bd_calls[0][2])
        self.assertIn("<!-- fj-origin: 102 -->", bd_calls[0][2])

    def test_process_forgejo_comments_hitl_failure_logs_stderr(self) -> None:
        client = _FakeClient()
        open_issues = [
            {"number": 8, "body": "<!-- bd-id: b-fail -->", "comments": 1}
        ]
        client.comments_by_issue[("llm_org/app", 8)] = [
            {"id": 201, "body": "/hitl fail broken"}
        ]
        bd_issues = [
            {
                "id": "b-fail",
                "status": "open",
                "labels": ["needs-hitl"],
                "comments": [],
            }
        ]
        fail_proc = subprocess.CompletedProcess(
            args=["bead-hitl"], returncode=1, stdout="", stderr="err msg"
        )
        err_buf = io.StringIO()
        with (
            mock.patch.object(subprocess, "run", return_value=fail_proc),
            redirect_stderr(err_buf),
        ):
            pulled, resolved = forgejo_sync_ops.process_forgejo_comments(
                client,
                None,
                "llm_org/app",
                open_issues,
                export_issues=lambda _: bd_issues,
                bd_runner=lambda _a, _d: "",
            )
        self.assertEqual((pulled, resolved), (0, 0))
        self.assertIn("FAILED (rc=1): err msg", err_buf.getvalue())

    def test_patch_forgejo_sync_export_bd_issues_compatibility(self) -> None:
        client = _FakeClient()
        client.org_repos = [{"full_name": "llm_org/from-org"}]
        bd_issues = [
            {
                "id": "b-9",
                "title": "T",
                "status": "open",
                "description": "Repo: llm_org/from-bd",
            }
        ]
        with mock.patch.object(
            forgejo_sync, "export_bd_issues", return_value=bd_issues
        ):
            repos = forgejo_sync.discover_repos(client, None, "llm_org")
        self.assertEqual(repos, ["llm_org/from-bd", "llm_org/from-org"])


if __name__ == "__main__":
    unittest.main()
