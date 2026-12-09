"""Unit tests for orch_bd, orch_dispatch, and bead_orchestrator modularization."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
LIB_DIR = TOOLS_DIR / "lib"
for _p in (str(TOOLS_DIR), str(LIB_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import bead_orchestrator as bo  # noqa: E402
import orch_bd  # noqa: E402
import orch_dispatch  # noqa: E402


class TestOrchBd(unittest.TestCase):
    def test_pure_metadata_and_json_parsers(self) -> None:
        self.assertEqual(orch_bd.parse_json_list('noise\n[{"id": "a"}]'), [{"id": "a"}])
        self.assertEqual(orch_bd.parse_json_list('{"id": "solo"}'), [{"id": "solo"}])
        self.assertEqual(orch_bd.parse_json_list("not json"), [])
        self.assertEqual(orch_bd.parse_json_list("{bad json"), [])

        desc = (
            "Repo: org/my-repo/\n"
            "Base branch: epic/e-1\n"
            "Manual test (HITL): Run smoke check\n"
        )
        self.assertEqual(orch_bd.extract_repo(desc), "org/my-repo")
        self.assertEqual(orch_bd.extract_base_branch(desc), "epic/e-1")
        self.assertEqual(orch_bd.extract_manual_test(desc), "Run smoke check")
        self.assertTrue(orch_bd.is_real_manual_test("Run smoke check"))
        self.assertFalse(orch_bd.is_real_manual_test("none."))
        self.assertEqual(orch_bd.repo_local_dir("org/my-repo.git"), "my-repo")
        self.assertEqual(orch_bd.repo_local_dir(""), "")

        sorted_items = orch_bd.sort_by_priority([
            {"id": "b", "priority": "bad"},
            {"id": "c", "priority": 1},
            {"id": "a", "priority": 1},
        ])
        self.assertEqual([x["id"] for x in sorted_items], ["a", "c", "b"])

        self.assertEqual(
            orch_bd.comment_text({"body": "READY FOR REVIEW: ok"}),
            "READY FOR REVIEW: ok",
        )
        self.assertTrue(orch_bd.has_ready_or_prior_review([{"text": "REVIEW FAILED"}]))
        self.assertFalse(orch_bd.has_ready_or_prior_review([{"text": "note"}]))

    def test_bd_json_and_get_issue_di_success_and_error(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], cwd: str | None = None) -> tuple[int, str, str]:
            calls.append(cmd)
            if "missing" in cmd:
                return 0, "[]", ""
            if "fail" in cmd:
                return 1, "", "boom"
            return 0, json.dumps([{"id": "b-1", "title": "ok"}]), ""

        self.assertEqual(
            orch_bd.bd_json(["list"], run_cmd=fake_run),
            [{"id": "b-1", "title": "ok"}],
        )
        self.assertEqual(calls[-1], ["bd", "list", "--json"])
        self.assertEqual(orch_bd.get_issue("b-1", run_cmd=fake_run)["id"], "b-1")

        with self.assertRaises(RuntimeError):
            orch_bd.bd_json(["fail"], run_cmd=fake_run)
        with self.assertRaises(RuntimeError):
            orch_bd.get_issue("missing", run_cmd=fake_run)

    def test_comments_blocking_bugs_and_dirty_worktree_di(self) -> None:
        def fake_run(cmd: list[str], cwd: str | None = None) -> tuple[int, str, str]:
            if cmd[:2] == ["bd", "comments"]:
                return 0, json.dumps([{"text": "hi"}]), ""
            if cmd[:3] == ["bd", "dep", "list"]:
                return 0, json.dumps([
                    {"id": "bug-1", "issue_type": "bug", "status": "open"},
                    {"id": "bug-2", "issue_type": "bug", "status": "closed"},
                    {"id": "t-1", "issue_type": "task", "status": "open"},
                ]), ""
            if cmd[0] == "git":
                return 0, " M tools/bead_orchestrator.py\n", ""
            return 1, "", "err"

        self.assertEqual(
            orch_bd.get_comments("b-1", run_cmd=fake_run), [{"text": "hi"}]
        )
        self.assertEqual(orch_bd.open_blocking_bugs("b-1", run_cmd=fake_run), ["bug-1"])
        self.assertEqual(
            orch_bd.open_blocking_bugs(
                "b-1", run_cmd=lambda _c, _d=None: (1, "", "err")
            ),
            [],
        )
        self.assertEqual(orch_bd.check_dirty_worktree("", "repo", run_cmd=fake_run), [])
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "repo" / ".git").mkdir(parents=True)
            dirty = orch_bd.check_dirty_worktree(td, "repo", run_cmd=fake_run)
            self.assertEqual(dirty, [" M tools/bead_orchestrator.py"])

    def test_scoped_forgejo_push_di(self) -> None:
        self.assertEqual(
            orch_bd.scoped_forgejo_push("org/repo", True),
            {"ran": False, "reason": "disabled"},
        )
        with mock.patch("orch_bd.shutil.which", return_value="/usr/bin/forgejo-sync"):
            seen: list[list[str]] = []

            def fake_run(
                cmd: list[str], cwd: str | None = None
            ) -> tuple[int, str, str]:
                seen.append(cmd)
                return 0, "synced ok", ""

            res = orch_bd.scoped_forgejo_push("org/repo.git", False, run_cmd=fake_run)
            self.assertTrue(res["ran"])
            self.assertTrue(res["ok"])
            self.assertEqual(res["repo"], "org/repo")
            self.assertNotIn("reason", res)

            res_unscoped = orch_bd.scoped_forgejo_push("", False, run_cmd=fake_run)
            self.assertTrue(res_unscoped["ran"])
            self.assertTrue(res_unscoped["ok"])
            self.assertEqual(res_unscoped["repo"], "")

            res_invalid = orch_bd.scoped_forgejo_push(
                "invalid_slug", False, run_cmd=fake_run
            )
            self.assertTrue(res_invalid["ran"])
            self.assertTrue(res_invalid["ok"])
            self.assertEqual(res_invalid["repo"], "")

            self.assertEqual(
                seen,
                [
                    ["forgejo-sync", "sync", "--repo", "org/repo"],
                    ["forgejo-sync", "sync"],
                    ["forgejo-sync", "sync"],
                ],
            )

            def fake_fail(
                cmd: list[str], cwd: str | None = None
            ) -> tuple[int, str, str]:
                return 1, "", "ERROR: Forgejo unreachable"

            res_fail = orch_bd.scoped_forgejo_push(
                "org/repo", False, run_cmd=fake_fail
            )
            self.assertTrue(res_fail["ran"])
            self.assertFalse(res_fail["ok"])
            self.assertEqual(res_fail["reason"], "forgejo_unreachable")
            self.assertIn("unreachable", res_fail["output"].lower())


class TestOrchDispatch(unittest.TestCase):
    def test_resolve_epic_repo_and_prompts(self) -> None:
        epic = {"id": "e-1", "description": ""}
        children = [{"id": "e-1.1", "description": "Repo: org/app"}]
        self.assertEqual(orch_dispatch.resolve_epic_repo(epic, children), "org/app")
        self.assertEqual(orch_dispatch.resolve_epic_repo(epic, []), "")

        build_prompt = orch_dispatch.make_dispatch_prompt(
            "build", "b-1", "org/app", "app"
        )
        review_prompt = orch_dispatch.make_dispatch_prompt("review", "b-1", "", "")
        hygiene_prompt = orch_dispatch.make_dispatch_prompt(
            "hygiene", "e-1", "org/app", "app"
        )
        self.assertIn("Implement bead b-1 (Repo: org/app)", build_prompt)
        self.assertIn("Review bead b-1", review_prompt)
        self.assertIn("Run epic hygiene audit for epic e-1", hygiene_prompt)

    def test_find_hygiene_ready_epic_and_drained_action_di(self) -> None:
        def fake_bd(args: list[str]) -> list[dict[str, Any]]:
            if args == ["list", "--type", "epic", "--status", "open"]:
                return [{
                    "id": "e-1",
                    "title": "Epic 1",
                    "priority": 1,
                    "description": "Repo: org/r",
                }]
            if args == ["list", "--all"]:
                return [{
                    "id": "e-1.1",
                    "parent": "e-1",
                    "status": "closed",
                    "description": "Repo: org/r",
                }]
            return []

        found = orch_dispatch.find_hygiene_ready_epic(epic_id="e-1", bd_json=fake_bd)
        self.assertIsNotNone(found)
        assert found is not None
        self.assertEqual(found["epic_id"], "e-1")
        self.assertIsNone(
            orch_dispatch.find_hygiene_ready_epic(epic_id="other", bd_json=fake_bd)
        )

        stopped = orch_dispatch.drained_action(True, [], bd_json=fake_bd)
        self.assertEqual(stopped["action"], "stop")
        hygiene = orch_dispatch.drained_action(
            False, [], epic_id="e-1", bd_json=fake_bd
        )
        self.assertEqual(hygiene["action"], "hygiene")
        self.assertEqual(hygiene["bead_id"], "e-1")

    def test_pick_p0_fix_and_pick_next_bead_di(self) -> None:
        excl = f"--exclude-label={orch_dispatch.EXCLUDE_CHORES}"

        def fake_bd(args: list[str]) -> list[dict[str, Any]]:
            if args[0] == "ready" and excl in args:
                return [
                    {
                        "id": "c-1", "priority": 0, "issue_type": "chore",
                        "description": "Repo: org/r",
                    },
                    {
                        "id": "b-1", "priority": 0, "issue_type": "bug",
                        "description": "Repo: org/r",
                    },
                    {
                        "id": "t-1", "priority": 2, "issue_type": "task",
                        "description": "Repo: org/r",
                    },
                ]
            return []

        picked_p0 = orch_dispatch.pick_p0_fix(repo="org/r", bd_json=fake_bd)
        self.assertIsNotNone(picked_p0)
        assert picked_p0 is not None
        self.assertEqual(picked_p0["id"], "b-1")
        self.assertIsNone(orch_dispatch.pick_p0_fix(repo="org/other", bd_json=fake_bd))

        removed: list[list[str]] = []

        def fake_run(cmd: list[str], cwd: str | None = None) -> tuple[int, str, str]:
            if cmd[:3] == ["bd", "label", "remove"]:
                removed.append(cmd)
                return 0, "", ""
            if cmd[:2] == ["bd", "comments"]:
                return 0, "[]", ""
            if "--label" in cmd and "needs-review" in cmd:
                payload = [{"id": "bug-9", "priority": 1, "issue_type": "bug"}]
                return 0, json.dumps(payload), ""
            return 0, "[]", ""

        picked = orch_dispatch.pick_next_bead(None, run_cmd=fake_run)
        self.assertIsNotNone(picked)
        assert picked is not None
        self.assertEqual(
            (picked[0], picked[1], picked[2]["id"]),
            ("build", "bug_stale_review_stripped", "bug-9"),
        )
        self.assertEqual(removed, [["bd", "label", "remove", "bug-9", "needs-review"]])


class TestBeadOrchestratorCompatibilityAndSize(unittest.TestCase):
    def test_backward_compatible_exports_and_run_cmd_patch(self) -> None:
        expected_symbols = (
            "REPO_RE", "BASE_BRANCH_RE", "MANUAL_TEST_RE", "READY_COMMENT_RE",
            "REVIEW_FAILED_RE", "BLOCKED_COMMENT_RE", "EXCLUDE_UNBUILT",
            "EXCLUDE_TASKS", "EXCLUDE_CHORES", "P0_RANK", "run_cmd",
            "parse_json_list", "bd_json", "extract_repo", "extract_base_branch",
            "extract_manual_test", "is_real_manual_test", "repo_local_dir",
            "check_dirty_worktree", "sort_by_priority", "get_issue",
            "get_comments", "comment_text", "has_ready_or_prior_review",
            "scoped_forgejo_push", "find_hygiene_ready_epic",
            "make_dispatch_prompt", "pick_next_bead", "open_blocking_bugs",
            "cmd_next", "cmd_post_build", "cmd_post_review", "cmd_report", "main",
        )
        for sym in expected_symbols:
            self.assertTrue(
                hasattr(bo, sym), f"Missing symbol on bead_orchestrator: {sym}"
            )

        def fake_run(cmd: list[str], cwd: str | None = None) -> tuple[int, str, str]:
            if cmd[:2] == ["bd", "show"]:
                return 0, json.dumps([{"id": "x-1", "labels": ["needs-review"]}]), ""
            return 0, "[]", ""

        with mock.patch.object(bo, "run_cmd", side_effect=fake_run) as mocked:
            picked = bo.pick_next_bead("x-1")
            self.assertIsNotNone(picked)
            assert picked is not None
            self.assertEqual(picked[0], "review")
            self.assertTrue(mocked.called)

    def test_line_count_ceiling(self) -> None:
        for rel in (
            "tools/bead_orchestrator.py",
            "tools/lib/orch_bd.py",
            "tools/lib/orch_dispatch.py",
            "tests/test_orch_modules.py",
        ):
            lines = (REPO_ROOT / rel).read_text(encoding="utf-8").splitlines()
            self.assertLessEqual(
                len(lines), 500, f"{rel} exceeds 500 lines ({len(lines)})"
            )


if __name__ == "__main__":
    unittest.main()
