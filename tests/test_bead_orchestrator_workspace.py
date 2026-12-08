"""Workspace-isolation unit tests for tools/bead_orchestrator.py."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from test_bead_orchestrator import FakeBdState, bo, run_next  # noqa: E402


class BeadOrchestratorWorkspaceTest(unittest.TestCase):
    def test_next_works_without_local_clones(self) -> None:
        with tempfile.TemporaryDirectory() as empty_work_dir:
            fake = FakeBdState([
                {
                    "id": "gm-2.i.1",
                    "title": "Build task",
                    "status": "open",
                    "issue_type": "task",
                    "labels": [],
                    "priority": 1,
                    "description": "Repo: llm_org/demo",
                },
                {
                    "id": "gm-2.i.2",
                    "title": "Review task",
                    "status": "open",
                    "issue_type": "task",
                    "labels": ["needs-review"],
                    "priority": 2,
                    "description": "Repo: llm_org/demo",
                },
            ])

            # Review bead wins before task bead;
            # works with empty work_dir and no git calls
            rev = run_next(fake, ["--work-dir", empty_work_dir])
            self.assertEqual(rev["action"], "review")
            self.assertEqual(rev["bead_id"], "gm-2.i.2")
            self.assertNotIn("local dir:", rev["prompt"])
            self.assertIn("ephemeral repo=", rev["prompt"])
            self.assertIn("bead-review start", rev["prompt"])

            # Close review bead -> build bead runs cleanly
            # with empty work_dir and zero git calls
            fake.issues["gm-2.i.2"]["status"] = "closed"
            fake.calls.clear()
            bld = run_next(fake, ["--work-dir", empty_work_dir])
            self.assertEqual(bld["action"], "build")
            self.assertEqual(bld["bead_id"], "gm-2.i.1")
            self.assertNotIn("local dir:", bld["prompt"])
            self.assertIn("ephemeral repo=", bld["prompt"])
            self.assertIn("bead-build start", bld["prompt"])
            self.assertFalse(any(c and c[0] == "git" for c in fake.calls))

    def test_next_handles_missing_or_empty_work_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing_dir = str(Path(td) / "nonexistent-work-dir")
            fake = FakeBdState([
                {
                    "id": "gm-3.i.1",
                    "title": "Task",
                    "status": "open",
                    "issue_type": "task",
                    "labels": [],
                    "priority": 1,
                    "description": "Repo: llm_org/demo",
                },
            ])
            res = run_next(fake, ["--work-dir", missing_dir])
            self.assertEqual(res["action"], "build")
            self.assertEqual(res["bead_id"], "gm-3.i.1")
            self.assertFalse(any(c and c[0] == "git" for c in fake.calls))

            # Empty work_dir must never fall back to checking cwd/<local_dir>
            with mock.patch.object(
                bo,
                "run_cmd",
                side_effect=AssertionError("git must not be called"),
            ):
                self.assertEqual(bo.check_dirty_worktree("", "pi-beads-harness"), [])


if __name__ == "__main__":
    unittest.main()
