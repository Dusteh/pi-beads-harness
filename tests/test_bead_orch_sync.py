"""Unit tests for bead_orchestrator post-build/post-review handoffs and Forgejo sync."""

from __future__ import annotations

import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))

import bead_orchestrator as bo  # noqa: E402
from test_bead_orchestrator import FakeBdState, run_next  # noqa: E402


class BeadOrchestratorSyncTest(unittest.TestCase):
    def test_post_build_validates_handoff_and_syncs_scoped_repo(self) -> None:
        fake = FakeBdState([
            {
                "id": "gm-1.i.1",
                "title": "Task",
                "status": "open",
                "issue_type": "task",
                "labels": ["needs-review"],
                "priority": 2,
                "description": "Repo: llm_org/demo",
            },
        ])
        buf = io.StringIO()
        with (
            mock.patch.object(bo, "run_cmd", side_effect=fake.run_cmd),
            mock.patch("shutil.which", return_value="/usr/local/bin/forgejo-sync"),
            mock.patch("sys.stdout", buf),
        ):
            rc = bo.main(["post-build", "gm-1.i.1"])
        self.assertEqual(rc, 0)
        res = json.loads(buf.getvalue())
        self.assertEqual(res["status"], "ready_for_review")
        self.assertEqual(res["sync"]["repo"], "llm_org/demo")
        self.assertIn(["forgejo-sync", "sync", "--repo", "llm_org/demo"], fake.calls)

    def test_post_review_outcomes(self) -> None:
        # 1. Closed -> passed
        fake = FakeBdState(
            [
                {
                    "id": "gm-1.i.1",
                    "title": "T",
                    "status": "closed",
                    "issue_type": "task",
                    "labels": [],
                    "description": "Repo: llm_org/demo",
                },
                {
                    "id": "gm-1.i.2",
                    "title": "T",
                    "status": "open",
                    "issue_type": "task",
                    "labels": ["needs-hitl"],
                    "description": "Repo: llm_org/demo",
                },
                {
                    "id": "gm-1.i.3",
                    "title": "T",
                    "status": "open",
                    "issue_type": "task",
                    "labels": ["needs-review"],
                    "description": "Repo: llm_org/demo",
                },
                {
                    "id": "gm-1.i.4",
                    "title": "T",
                    "status": "open",
                    "issue_type": "task",
                    "labels": ["needs-review"],
                    "description": "Repo: llm_org/demo",
                },
            ],
            deps_down={
                "gm-1.i.3": [{"id": "gm-1.b.9", "issue_type": "bug", "status": "open"}],
                "gm-1.i.4": [],
            },
        )
        for bid, expected in [
            ("gm-1.i.1", "passed"),
            ("gm-1.i.2", "needs_hitl"),
            ("gm-1.i.3", "failed_with_defect"),
            ("gm-1.i.4", "protocol_violation"),
        ]:
            buf = io.StringIO()
            with (
                mock.patch.object(bo, "run_cmd", side_effect=fake.run_cmd),
                mock.patch("sys.stdout", buf),
            ):
                bo.main(["post-review", bid, "--no-sync"])
            self.assertEqual(json.loads(buf.getvalue())["outcome"], expected)

    def test_next_syncs_at_start_honors_no_sync_and_stops_on_unreachable(self) -> None:
        issue = {
            "id": "gm-1.i.1", "title": "Task", "status": "open",
            "issue_type": "task", "labels": [], "priority": 2,
            "description": "Repo: llm_org/demo",
        }
        fake_ok = FakeBdState([issue])
        with mock.patch("shutil.which", return_value="/usr/local/bin/forgejo-sync"):
            res_ok = run_next(fake_ok)
        self.assertEqual(res_ok["action"], "build")
        self.assertEqual(fake_ok.calls[0], ["forgejo-sync", "sync"])

        fake_nosync = FakeBdState([issue])
        with mock.patch("shutil.which", return_value="/usr/local/bin/forgejo-sync"):
            res_nosync = run_next(fake_nosync, ["--no-sync"])
        self.assertEqual(res_nosync["action"], "build")
        self.assertFalse(any(c[0] == "forgejo-sync" for c in fake_nosync.calls))

        fake_fail = FakeBdState(
            [issue], sync_result=(1, "", "dial tcp: connection refused")
        )
        with mock.patch("shutil.which", return_value="/usr/local/bin/forgejo-sync"):
            res_fail = run_next(fake_fail)
        self.assertEqual(res_fail["action"], "stop")
        self.assertEqual(res_fail["status"], "error")
        self.assertEqual(res_fail["reason"], "forgejo_unreachable")
        self.assertIn("connection refused", res_fail["error"])
        self.assertEqual(fake_fail.calls, [["forgejo-sync", "sync"]])

    def test_report_syncs_honors_flags_and_stops_on_unreachable(self) -> None:
        issue = {
            "id": "gm-1.i.1", "title": "HITL task", "status": "open",
            "issue_type": "task", "labels": ["needs-hitl"],
            "description": "Repo: llm_org/demo\nManual test (HITL): verify UI",
        }
        for args, sync_res, expect_cmd, expect_err in [
            (["report"], None, ["forgejo-sync", "sync"], False),
            (
                ["report", "--repo", "llm_org/demo"],
                None,
                ["forgejo-sync", "sync", "--repo", "llm_org/demo"],
                False,
            ),
            (["report", "--no-sync"], None, None, False),
            (["report"], (1, "", "503 Forgejo down"), ["forgejo-sync", "sync"], True),
        ]:
            fake = FakeBdState([issue], sync_result=sync_res)
            buf = io.StringIO()
            with (
                mock.patch.object(bo, "run_cmd", side_effect=fake.run_cmd),
                mock.patch("shutil.which", return_value="/usr/local/bin/forgejo-sync"),
                mock.patch("sys.stdout", buf),
            ):
                rc = bo.main(args)
            self.assertEqual(rc, 0)
            res = json.loads(buf.getvalue())
            if expect_err:
                self.assertEqual(res["action"], "stop")
                self.assertEqual(res["status"], "error")
                self.assertEqual(res["reason"], "forgejo_unreachable")
                self.assertIn("503 Forgejo down", res["error"])
                self.assertEqual(fake.calls, [expect_cmd])
            else:
                self.assertEqual(res["open_count"], 1)
                if expect_cmd is None:
                    self.assertFalse(any(c[0] == "forgejo-sync" for c in fake.calls))
                else:
                    self.assertEqual(fake.calls[0], expect_cmd)

    def test_post_build_and_post_review_stop_on_forgejo_unreachable(self) -> None:
        for argv, issue in [
            (
                ["post-build", "gm-1.i.1"],
                {
                    "id": "gm-1.i.1", "title": "T", "status": "open",
                    "issue_type": "task", "labels": ["needs-review"],
                    "description": "Repo: llm_org/demo",
                },
            ),
            (
                ["post-review", "gm-1.i.2"],
                {
                    "id": "gm-1.i.2", "title": "T", "status": "closed",
                    "issue_type": "task", "labels": [],
                    "description": "Repo: llm_org/demo",
                },
            ),
        ]:
            fake = FakeBdState([issue], sync_result=(1, "", "Forgejo timeout"))
            buf = io.StringIO()
            with (
                mock.patch.object(bo, "run_cmd", side_effect=fake.run_cmd),
                mock.patch("shutil.which", return_value="/usr/local/bin/forgejo-sync"),
                mock.patch("sys.stdout", buf),
            ):
                rc = bo.main(argv)
            self.assertEqual(rc, 0)
            res = json.loads(buf.getvalue())
            self.assertEqual(res["action"], "stop")
            self.assertEqual(res["status"], "error")
            self.assertEqual(res["reason"], "forgejo_unreachable")
            self.assertIn("Forgejo timeout", res["error"])


if __name__ == "__main__":
    unittest.main()
