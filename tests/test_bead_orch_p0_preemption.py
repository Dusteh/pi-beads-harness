"""P0 preemption tests for tools/bead_orchestrator.py."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from test_bead_orch_triage import (  # noqa: E402
    FakeTriageBdState,
    _run_cli,
    bo,
)


class TestP0Preemption(unittest.TestCase):
    def test_p0_chore_preempts_p1_bug_review_task_and_chore(self) -> None:
        fake = FakeTriageBdState(
            [
                {
                    "id": "gm-1.b.1",
                    "title": "P1 Bug",
                    "status": "open",
                    "issue_type": "bug",
                    "priority": 1,
                    "labels": [],
                    "description": "Repo: llm_org/demo",
                },
                {
                    "id": "gm-1.r.1",
                    "title": "P1 Review",
                    "status": "open",
                    "issue_type": "task",
                    "priority": 1,
                    "labels": ["needs-review"],
                    "description": "Repo: llm_org/demo",
                },
                {
                    "id": "gm-1.i.1",
                    "title": "P1 Task",
                    "status": "open",
                    "issue_type": "task",
                    "priority": 1,
                    "labels": [],
                    "description": "Repo: llm_org/demo",
                },
                {
                    "id": "gm-1.c.1",
                    "title": "P0 Process Fix Chore",
                    "status": "open",
                    "issue_type": "chore",
                    "priority": 0,
                    "labels": [],
                    "description": "Repo: llm_org/demo",
                },
            ]
        )
        with mock.patch.object(bo, "run_cmd", side_effect=fake.run_cmd):
            picked = bo.pick_next_bead(None)
        self.assertIsNotNone(picked)
        assert picked is not None
        action, _queue, issue = picked
        self.assertEqual(action, "build")
        self.assertEqual(issue["id"], "gm-1.c.1")

    def test_p0_task_preempts_p1_bug_and_review(self) -> None:
        fake = FakeTriageBdState(
            [
                {
                    "id": "gm-1.b.1",
                    "title": "P1 Bug",
                    "status": "open",
                    "issue_type": "bug",
                    "priority": 1,
                    "labels": [],
                    "description": "Repo: llm_org/demo",
                },
                {
                    "id": "gm-1.i.0",
                    "title": "P0 Process Task",
                    "status": "open",
                    "issue_type": "task",
                    "priority": 0,
                    "labels": [],
                    "description": "Repo: llm_org/pi-beads-harness",
                },
            ]
        )
        with mock.patch.object(bo, "run_cmd", side_effect=fake.run_cmd):
            picked = bo.pick_next_bead(None)
        assert picked is not None
        self.assertEqual(picked[0], "build")
        self.assertEqual(picked[2]["id"], "gm-1.i.0")

    def test_p0_excludes_needs_plan_and_non_ready_labels(self) -> None:
        fake = FakeTriageBdState(
            [
                {
                    "id": "gm-0.plan",
                    "title": "Unplanned P0",
                    "status": "open",
                    "issue_type": "bug",
                    "priority": 0,
                    "labels": ["harness", "needs-plan"],
                    "description": "Repo: llm_org/pi-beads-harness",
                },
                {
                    "id": "gm-0.hitl",
                    "title": "HITL P0",
                    "status": "open",
                    "issue_type": "task",
                    "priority": 0,
                    "labels": ["needs-hitl"],
                    "description": "Repo: llm_org/demo",
                },
                {
                    "id": "gm-0.epic",
                    "title": "P0 Epic",
                    "status": "open",
                    "issue_type": "epic",
                    "priority": 0,
                    "labels": [],
                    "description": "Repo: llm_org/demo",
                },
                {
                    "id": "gm-1.b.1",
                    "title": "Ready P1 Bug",
                    "status": "open",
                    "issue_type": "bug",
                    "priority": 1,
                    "labels": [],
                    "description": "Repo: llm_org/demo",
                },
            ]
        )
        with mock.patch.object(bo, "run_cmd", side_effect=fake.run_cmd):
            picked = bo.pick_next_bead(None)
        assert picked is not None
        self.assertEqual(picked[2]["id"], "gm-1.b.1")

    def test_end_to_end_triage_then_next_dispatches_p0_first(self) -> None:
        fake = FakeTriageBdState(
            [
                {
                    "id": "gm-3.i.1",
                    "title": "Blocked task",
                    "status": "open",
                    "issue_type": "task",
                    "priority": 1,
                    "labels": ["in-progress"],
                    "description": "Repo: llm_org/demo",
                },
                {
                    "id": "gm-3.b.1",
                    "title": "P1 feature bug",
                    "status": "open",
                    "issue_type": "bug",
                    "priority": 1,
                    "labels": [],
                    "description": "Repo: llm_org/demo",
                },
            ],
            comments={
                "gm-3.i.1": [
                    {"text": "BLOCKED: invalid Verify: flag --max-complexity"}
                ]
            },
        )
        rc1, post_res = _run_cli(fake, ["post-build", "gm-3.i.1", "--no-sync"])
        self.assertEqual(rc1, 0)
        self.assertEqual(post_res["filed_ticket_id"], "gm-p0-1")
        self.assertTrue(post_res["auto_blocked_bead"])
        self.assertTrue(post_res["in_progress_cleared"])

        rc2, next_res = _run_cli(fake, ["next", "--work-dir", "/nonexistent"])
        self.assertEqual(rc2, 0)
        self.assertEqual(next_res["action"], "build")
        self.assertEqual(next_res["bead_id"], "gm-p0-1")


if __name__ == "__main__":
    unittest.main()
