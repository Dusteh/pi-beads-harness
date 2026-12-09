"""Unit tests for tools/lib/forgejo_pr_attach.py and forgejo_sync.main()."""

from __future__ import annotations

import io
import sys
import tempfile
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

import forgejo_pr_attach  # noqa: E402
import forgejo_sync  # noqa: E402


class _FakeClient:
    """In-memory ForgejoClient stand-in for PR and attachment tests."""

    def __init__(self) -> None:
        self.repo_info: dict[str, dict] = {}
        self.branches: set[tuple[str, str]] = set()
        self.issues_by_repo: dict[str, list[dict]] = {}
        self.pulls_by_repo: dict[str, list[dict]] = {}
        self.assets_by_issue: dict[tuple[str, int], list[dict]] = {}
        self.requests: list[tuple[str, str, dict | None]] = []
        self.deleted_assets: list[tuple[str, int, int]] = []
        self.uploaded_assets: list[tuple[str, int, Path]] = []

    def request(
        self, method: str, path: str, payload: dict | None = None
    ) -> dict:
        self.requests.append((method, path, payload))
        if method == "GET" and "/branches/" in path:
            repo_part, branch = path.split("/branches/", 1)
            repo = repo_part.removeprefix("/repos/")
            if (repo, branch) not in self.branches:
                raise RuntimeError(f"404 branch {branch} not found")
            return {"name": branch}
        if method == "GET" and path.startswith("/repos/"):
            repo = path.removeprefix("/repos/")
            return self.repo_info.get(repo, {})
        if method == "POST" and path.endswith("/pulls"):
            return {"number": 42, "html_url": "http://fj/pulls/42"}
        if method == "PATCH" and "/pulls/" in path:
            num = int(path.rsplit("/", 1)[1])
            return {"number": num, "html_url": f"http://fj/pulls/{num}"}
        return {}

    def list_issues(self, repo: str, state: str = "all") -> list[dict]:
        return list(self.issues_by_repo.get(repo, []))

    def list_pulls(self, repo: str, state: str = "open") -> list[dict]:
        return list(self.pulls_by_repo.get(repo, []))

    def list_issue_assets(self, repo: str, num: int) -> list[dict]:
        return list(self.assets_by_issue.get((repo, num), []))

    def delete_issue_asset(self, repo: str, num: int, asset_id: int) -> None:
        self.deleted_assets.append((repo, num, asset_id))

    def upload_issue_asset(self, repo: str, num: int, path: Path) -> dict:
        self.uploaded_assets.append((repo, num, path))
        return {"browser_download_url": f"http://fj/dl/{path.name}"}


class TestForgejoPrAttach(unittest.TestCase):
    def test_public_symbols_reexported_from_forgejo_sync(self) -> None:
        self.assertTrue(callable(forgejo_sync.open_epic_pr))
        self.assertTrue(callable(forgejo_sync.attach_files_to_bead))
        self.assertTrue(callable(forgejo_pr_attach.open_epic_pr))
        self.assertTrue(callable(forgejo_pr_attach.attach_files_to_bead))

    def test_open_epic_pr_creates_pr_with_body_and_default_branch(self) -> None:
        client = _FakeClient()
        client.repo_info["llm_org/demo"] = {"default_branch": "main"}
        client.branches.add(("llm_org/demo", "main"))
        client.issues_by_repo["llm_org/demo"] = [
            {"number": 1, "body": "<!-- bd-id: ep-1 -->"},
            {"number": 2, "body": "<!-- bd-id: ep-1.1 -->"},
        ]
        bd_issues = [
            {
                "id": "ep-1",
                "title": "Epic Title",
                "description": "Repo: llm_org/demo\nSummary text",
                "comments": [
                    {"text": "HYGIENE: old"},
                    {"text": "HYGIENE: all green"},
                ],
            },
            {"id": "ep-1.1", "title": "Child Done", "status": "closed"},
            {"id": "ep-1.2", "title": "Child Open", "status": "open"},
        ]
        buf = io.StringIO()
        opts = forgejo_pr_attach.EpicPrOptions(
            epic_id="ep-1",
            head_branch="epic/ep-1",
            extra_notes="Extra reviewer note",
        )
        with redirect_stdout(buf):
            forgejo_pr_attach.open_epic_pr(
                client,
                None,
                opts,
                export_issues=lambda _: bd_issues,
            )

        self.assertIn("Opened PR #42 (epic/ep-1 -> main)", buf.getvalue())
        post_calls = [
            p
            for m, path, p in client.requests
            if m == "POST" and path.endswith("/pulls")
        ]
        self.assertEqual(len(post_calls), 1)
        payload = post_calls[0]
        assert payload is not None
        self.assertEqual(payload["title"], "[ep-1] Epic Title")
        self.assertEqual(payload["head"], "epic/ep-1")
        self.assertEqual(payload["base"], "main")
        body = payload["body"]
        self.assertIn("Closes #1", body)
        self.assertIn("- [x] `ep-1.1` (#2): Child Done", body)
        self.assertIn("- [ ] `ep-1.2`: Child Open", body)
        self.assertIn("HYGIENE: all green", body)
        self.assertNotIn("HYGIENE: old", body)
        self.assertIn("Extra reviewer note", body)
        self.assertIn("<!-- bd-epic-pr: ep-1 -->", body)

    def test_open_epic_pr_updates_existing_pr(self) -> None:
        client = _FakeClient()
        client.branches.add(("llm_org/demo", "base"))
        client.pulls_by_repo["llm_org/demo"] = [
            {
                "number": 7,
                "head": {"ref": "epic/ep-1"},
                "base": {"ref": "base"},
            }
        ]
        bd_issues = [
            {"id": "ep-1", "title": "Epic", "description": "Repo: llm_org/demo"}
        ]
        buf = io.StringIO()
        opts = forgejo_pr_attach.EpicPrOptions(
            epic_id="ep-1", head_branch="epic/ep-1", base_branch="base"
        )
        with redirect_stdout(buf):
            forgejo_pr_attach.open_epic_pr(
                client,
                None,
                opts,
                export_issues=lambda _: bd_issues,
            )
        self.assertIn("Updated existing PR #7 (epic/ep-1 -> base)", buf.getvalue())
        patch_calls = [
            path for m, path, _ in client.requests if m == "PATCH"
        ]
        self.assertEqual(patch_calls, ["/repos/llm_org/demo/pulls/7"])

    def test_open_epic_pr_error_cases(self) -> None:
        client = _FakeClient()
        with self.assertRaises(SystemExit) as ctx:
            forgejo_pr_attach.open_epic_pr(
                client,
                None,
                forgejo_pr_attach.EpicPrOptions("missing", "h", "b"),
                export_issues=lambda _: [],
            )
        self.assertIn("not found in bd", str(ctx.exception))

        no_repo_issues = [{"id": "ep-1", "title": "E", "description": ""}]
        with self.assertRaises(SystemExit) as ctx:
            forgejo_pr_attach.open_epic_pr(
                client,
                None,
                forgejo_pr_attach.EpicPrOptions("ep-1", "h", "b"),
                export_issues=lambda _: no_repo_issues,
            )
        self.assertIn("could not determine Forgejo repo", str(ctx.exception))

        with self.assertRaises(SystemExit) as ctx:
            forgejo_pr_attach.open_epic_pr(
                client,
                None,
                forgejo_pr_attach.EpicPrOptions(
                    "ep-1", "h", "missing-base", "llm_org/demo"
                ),
                export_issues=lambda _: no_repo_issues,
            )
        self.assertIn("does not exist on Forgejo repo", str(ctx.exception))

    def test_attach_files_replaces_existing_and_triggers_sync_push(self) -> None:
        client = _FakeClient()
        bd_issues = [
            {"id": "b-1", "title": "Bead", "description": "Repo: llm_org/demo"}
        ]
        pushed: list[str] = []

        def fake_sync_push(
            _client: object, _bd_dir: str | None, repo: str | None, **_kw: object
        ) -> None:
            pushed.append(repo or "")
            client.issues_by_repo["llm_org/demo"] = [
                {"number": 9, "body": "<!-- bd-id: b-1 -->"}
            ]
            client.assets_by_issue[("llm_org/demo", 9)] = [
                {"name": "sample.txt", "id": 55}
            ]

        with tempfile.TemporaryDirectory() as tmp:
            fpath = Path(tmp) / "sample.txt"
            fpath.write_text("hello", encoding="utf-8")
            buf = io.StringIO()
            with (
                mock.patch.object(
                    forgejo_pr_attach, "export_bd_issues", return_value=bd_issues
                ),
                mock.patch.object(
                    forgejo_pr_attach, "sync_push", side_effect=fake_sync_push
                ),
                redirect_stdout(buf),
            ):
                forgejo_pr_attach.attach_files_to_bead(
                    client,
                    None,
                    "b-1",
                    [str(fpath)],
                    None,
                )

        self.assertEqual(pushed, ["llm_org/demo"])
        self.assertEqual(client.deleted_assets, [("llm_org/demo", 9, 55)])
        self.assertEqual(len(client.uploaded_assets), 1)
        self.assertIn(
            "[attach] llm_org/demo#9 (b-1): attached sample.txt",
            buf.getvalue(),
        )

    def test_attach_files_error_cases(self) -> None:
        client = _FakeClient()
        with (
            mock.patch.object(
                forgejo_pr_attach, "export_bd_issues", return_value=[]
            ),
            self.assertRaises(SystemExit) as ctx,
        ):
            forgejo_pr_attach.attach_files_to_bead(
                client, None, "missing", ["a.txt"], None
            )
        self.assertIn("not found in bd", str(ctx.exception))

        bd_issues = [
            {"id": "b-1", "title": "Bead", "description": "Repo: llm_org/demo"}
        ]
        client.issues_by_repo["llm_org/demo"] = [
            {"number": 9, "body": "<!-- bd-id: b-1 -->"}
        ]
        with (
            mock.patch.object(
                forgejo_pr_attach, "export_bd_issues", return_value=bd_issues
            ),
            self.assertRaises(SystemExit) as ctx,
        ):
            forgejo_pr_attach.attach_files_to_bead(
                client,
                None,
                "b-1",
                ["/nonexistent/file.bin"],
                None,
            )
        self.assertIn("attachment file not found", str(ctx.exception))

    def test_main_pr_and_attach_validation_and_dispatch(self) -> None:
        with (
            mock.patch.object(sys, "argv", ["forgejo_sync.py", "attach"]),
            mock.patch.object(
                forgejo_sync, "resolve_config", return_value=("http://x", "tok")
            ),
            self.assertRaises(SystemExit) as ctx,
        ):
            forgejo_sync.main()
        self.assertIn("--bead", str(ctx.exception))

        with (
            mock.patch.object(sys, "argv", ["forgejo_sync.py", "pr", "--epic", "e1"]),
            mock.patch.object(
                forgejo_sync, "resolve_config", return_value=("http://x", "tok")
            ),
            self.assertRaises(SystemExit) as ctx,
        ):
            forgejo_sync.main()
        self.assertIn("--epic and --head", str(ctx.exception))

        with (
            mock.patch.object(
                sys,
                "argv",
                [
                    "forgejo_sync.py",
                    "pr",
                    "--epic",
                    "e1",
                    "--head",
                    "epic/e1",
                    "--notes-file",
                    "/no/such/file.md",
                ],
            ),
            mock.patch.object(
                forgejo_sync, "resolve_config", return_value=("http://x", "tok")
            ),
            self.assertRaises(SystemExit) as ctx,
        ):
            forgejo_sync.main()
        self.assertIn("--notes-file not found", str(ctx.exception))

        with tempfile.TemporaryDirectory() as tmp:
            nf = Path(tmp) / "notes.md"
            nf.write_text("file note", encoding="utf-8")
            with (
                mock.patch.object(
                    sys,
                    "argv",
                    [
                        "forgejo_sync.py",
                        "pr",
                        "--epic",
                        "e1",
                        "--head",
                        "epic/e1",
                        "--notes",
                        "inline note",
                        "--notes-file",
                        str(nf),
                    ],
                ),
                mock.patch.object(
                    forgejo_sync, "resolve_config", return_value=("http://x", "tok")
                ),
                mock.patch.object(forgejo_sync, "open_epic_pr") as m_pr,
            ):
                rc = forgejo_sync.main()
            self.assertEqual(rc, 0)
            m_pr.assert_called_once()
            opts = m_pr.call_args[0][2]
            self.assertEqual(opts.extra_notes, "inline note\n\nfile note")

        err_buf = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["forgejo_sync.py", "init-org"]),
            mock.patch.object(
                forgejo_sync, "resolve_config", return_value=("http://x", "tok")
            ),
            mock.patch.object(forgejo_sync, "resolve_org", return_value="llm_org"),
            mock.patch.object(
                forgejo_sync.ForgejoClient,
                "ensure_org",
                side_effect=forgejo_sync.ForgejoError("down"),
            ),
            redirect_stderr(err_buf),
        ):
            rc = forgejo_sync.main()
        self.assertEqual(rc, 1)
        self.assertIn("Forgejo unreachable", err_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
