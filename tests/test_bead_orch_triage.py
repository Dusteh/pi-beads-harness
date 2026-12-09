"""Integration tests for process_triage wiring in tools/bead_orchestrator.py."""

from __future__ import annotations

import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import bead_orchestrator as bo  # noqa: E402


class FakeTriageBdState:
    """In-memory bd state supporting create, dep add, label remove, and ready."""

    def __init__(
        self,
        issues: list[dict],
        comments: dict[str, list[dict]] | None = None,
        fail_create: bool = False,
    ) -> None:
        self.issues: dict[str, dict] = {it["id"]: dict(it) for it in issues}
        self.comments: dict[str, list[dict]] = comments or {}
        self.deps: list[tuple[str, str]] = []
        self.calls: list[list[str]] = []
        self.fail_create = fail_create
        self._next_id = 1

    def run_cmd(self, cmd: list[str], cwd: str | None = None) -> tuple[int, str, str]:
        self.calls.append(list(cmd))
        if cmd[0] == "forgejo-sync":
            return (0, f"[push] {cmd[-1]}: ok", "")
        if cmd[0] == "git":
            return (0, "", "")
        if cmd[0] != "bd":
            return (1, "", f"unexpected cmd {cmd}")

        sub = cmd[1]
        if sub == "show":
            it = self.issues.get(cmd[2])
            return (0, json.dumps([it] if it else []), "")
        if sub == "comments":
            return (0, json.dumps(self.comments.get(cmd[2], [])), "")
        if sub == "create":
            return self._handle_create(cmd[2:])
        if sub == "dep" and cmd[2] == "add":
            bead_id, blocker_id = cmd[3], cmd[4]
            self.deps.append((bead_id, blocker_id))
            if bead_id in self.issues:
                self.issues[bead_id]["_blocked"] = True
            return (0, "", "")
        if sub == "label" and cmd[2] == "remove":
            bead_id, lbl = cmd[3], cmd[4]
            if bead_id in self.issues:
                self.issues[bead_id]["labels"] = [
                    x for x in self.issues[bead_id].get("labels", []) if x != lbl
                ]
            return (0, "", "")
        if sub in ("list", "ready"):
            return (0, json.dumps(self._filter(cmd[2:], ready_only=sub == "ready")), "")
        return (1, "", f"unhandled bd args: {cmd}")

    def _handle_create(self, args: list[str]) -> tuple[int, str, str]:
        if self.fail_create:
            return (1, "", "simulated bd create failure")
        title = _arg_val(args, "--title")
        itype = _arg_val(args, "--type") or "task"
        prio = int(_arg_val(args, "--priority") or "2")
        desc = _arg_val(args, "--description")
        labels_raw = _arg_val(args, "--labels")
        labels = [x for x in labels_raw.split(",") if x] if labels_raw else []
        tid = f"gm-p0-{self._next_id}"
        self._next_id += 1
        item = {
            "id": tid,
            "title": title,
            "status": "open",
            "issue_type": itype,
            "priority": prio,
            "labels": labels,
            "description": desc,
        }
        self.issues[tid] = item
        return (0, json.dumps(item), "")

    def _filter(self, args: list[str], ready_only: bool) -> list[dict]:
        type_f = _arg_val(args, "--type") or None
        label_f = _arg_val(args, "--label") or None
        status_f = _arg_val(args, "--status") or None
        excl_labels: set[str] = set()
        excl_types: set[str] = set()
        for a in args:
            if a.startswith("--exclude-label="):
                excl_labels.update(a.split("=", 1)[1].split(","))
            elif a.startswith("--exclude-type="):
                excl_types.update(a.split("=", 1)[1].split(","))

        out: list[dict] = []
        for it in self.issues.values():
            st = str(it.get("status") or "open").lower()
            if status_f and st != status_f:
                continue
            if not status_f and st == "closed":
                continue
            if ready_only and it.get("_blocked"):
                continue
            itype = str(it.get("issue_type") or "").lower()
            labels = set(it.get("labels") or [])
            if type_f and itype != type_f:
                continue
            if label_f and label_f not in labels:
                continue
            if itype in excl_types or (labels & excl_labels):
                continue
            out.append(it)
        return out


def _arg_val(args: list[str], flag: str) -> str:
    if flag in args:
        idx = args.index(flag)
        if idx + 1 < len(args):
            return args[idx + 1]
    return ""


def _run_cli(fake: FakeTriageBdState, argv: list[str]) -> tuple[int, dict]:
    buf = io.StringIO()
    with (
        mock.patch.object(bo, "run_cmd", side_effect=fake.run_cmd),
        mock.patch("sys.stdout", buf),
    ):
        rc = bo.main(argv)
    return rc, json.loads(buf.getvalue())


class TestPostBuildTriage(unittest.TestCase):
    def test_blocked_process_error_files_p0_and_dep_blocks(self) -> None:
        fake = FakeTriageBdState(
            [
                {
                    "id": "gm-2.i.1",
                    "title": "Build feature",
                    "status": "open",
                    "issue_type": "task",
                    "priority": 2,
                    "labels": ["in-progress"],
                    "description": "Repo: llm_org/demo",
                }
            ],
            comments={
                "gm-2.i.1": [
                    {
                        "text": (
                            "BLOCKED: MISSING TOOLING (blender) — "
                            "add to repo mise.toml"
                        )
                    }
                ]
            },
        )
        rc, res = _run_cli(fake, ["post-build", "gm-2.i.1", "--no-sync"])
        self.assertEqual(rc, 0)
        self.assertEqual(res["status"], "blocked")
        self.assertEqual(res["next_action"], "stop")
        self.assertEqual(res["filed_ticket_id"], "gm-p0-1")
        self.assertEqual(res["filed_ticket_priority"], 0)
        self.assertEqual(res["filed_ticket_repo"], "llm_org/demo")
        self.assertTrue(res["auto_blocked_bead"])
        self.assertTrue(res["in_progress_cleared"])
        self.assertNotIn("in-progress", fake.issues["gm-2.i.1"]["labels"])
        self.assertIn(("gm-2.i.1", "gm-p0-1"), fake.deps)

    def test_protocol_violation_files_p0_harness_bug(self) -> None:
        fake = FakeTriageBdState(
            [
                {
                    "id": "gm-2.i.2",
                    "title": "Silent exit",
                    "status": "open",
                    "issue_type": "task",
                    "priority": 2,
                    "labels": ["in-progress"],
                    "description": "Repo: llm_org/demo",
                }
            ],
            comments={"gm-2.i.2": []},
        )
        with mock.patch.dict(
            os.environ, {"HARNESS_REPO": "llm_org/pi-beads-harness"}, clear=False
        ):
            rc, res = _run_cli(fake, ["post-build", "gm-2.i.2", "--no-sync"])
        self.assertEqual(rc, 0)
        self.assertEqual(res["status"], "protocol_violation")
        self.assertEqual(res["filed_ticket_id"], "gm-p0-1")
        self.assertEqual(res["filed_ticket_priority"], 0)
        self.assertEqual(res["filed_ticket_repo"], "llm_org/pi-beads-harness")
        self.assertTrue(res["auto_blocked_bead"])
        self.assertTrue(res["in_progress_cleared"])
        created = fake.issues["gm-p0-1"]
        self.assertEqual(created["issue_type"], "bug")
        self.assertEqual(created["priority"], 0)
        self.assertIn("needs-plan", created["labels"])

    def test_non_process_blocker_does_not_file_ticket(self) -> None:
        fake = FakeTriageBdState(
            [
                {
                    "id": "gm-2.i.3",
                    "title": "Ambiguous spec",
                    "status": "open",
                    "issue_type": "task",
                    "priority": 2,
                    "labels": ["in-progress"],
                    "description": "Repo: llm_org/demo",
                }
            ],
            comments={
                "gm-2.i.3": [{"text": "BLOCKED: ambiguous product requirements"}]
            },
        )
        rc, res = _run_cli(fake, ["post-build", "gm-2.i.3", "--no-sync"])
        self.assertEqual(rc, 0)
        self.assertEqual(res["status"], "blocked")
        self.assertIsNone(res["filed_ticket_id"])
        self.assertIsNone(res["filed_ticket_priority"])
        self.assertIsNone(res["filed_ticket_repo"])
        self.assertFalse(res["auto_blocked_bead"])
        self.assertFalse(res["in_progress_cleared"])

    def test_triage_runtime_error_degrades_gracefully(self) -> None:
        fake = FakeTriageBdState(
            [
                {
                    "id": "gm-2.i.4",
                    "title": "Missing tool",
                    "status": "open",
                    "issue_type": "task",
                    "priority": 2,
                    "labels": ["in-progress"],
                    "description": "Repo: llm_org/demo",
                }
            ],
            comments={"gm-2.i.4": [{"text": "BLOCKED: MISSING TOOLING (cargo)"}]},
            fail_create=True,
        )
        rc, res = _run_cli(fake, ["post-build", "gm-2.i.4", "--no-sync"])
        self.assertEqual(rc, 0)
        self.assertEqual(res["status"], "blocked")
        self.assertIsNone(res["filed_ticket_id"])
        self.assertFalse(res["auto_blocked_bead"])
        self.assertIn("triage_error", res)

    def test_epic_merge_conflict_files_p0_chore_and_dedupes_same_epic(self) -> None:
        conflict_msg = (
            "BLOCKED: merge conflict syncing origin/base into epic/gm-vu5"
        )
        fake = FakeTriageBdState(
            [
                {
                    "id": "gm-vu5.i.1",
                    "title": "First epic bead",
                    "status": "open",
                    "issue_type": "task",
                    "priority": 1,
                    "labels": ["in-progress"],
                    "description": "Repo: llm_org/demo",
                },
                {
                    "id": "gm-vu5.i.2",
                    "title": "Second epic bead",
                    "status": "open",
                    "issue_type": "task",
                    "priority": 1,
                    "labels": ["in-progress"],
                    "description": "Repo: llm_org/demo",
                },
            ],
            comments={
                "gm-vu5.i.1": [{"text": conflict_msg}],
                "gm-vu5.i.2": [{"text": conflict_msg}],
            },
        )

        rc1, res1 = _run_cli(fake, ["post-build", "gm-vu5.i.1", "--no-sync"])
        self.assertEqual(rc1, 0)
        self.assertEqual(res1["status"], "blocked")
        self.assertEqual(res1["next_action"], "stop")
        self.assertEqual(res1["filed_ticket_id"], "gm-p0-1")
        self.assertEqual(res1["filed_ticket_priority"], 0)
        self.assertEqual(res1["filed_ticket_repo"], "llm_org/demo")
        self.assertTrue(res1["auto_blocked_bead"])
        self.assertTrue(res1["in_progress_cleared"])
        self.assertNotIn("in-progress", fake.issues["gm-vu5.i.1"]["labels"])
        self.assertIn(("gm-vu5.i.1", "gm-p0-1"), fake.deps)

        created = fake.issues["gm-p0-1"]
        self.assertEqual(created["issue_type"], "chore")
        self.assertEqual(created["priority"], 0)
        self.assertEqual(created["labels"], [])
        self.assertIn("Repo: llm_org/demo", created["description"])
        self.assertIn("Base branch: epic/gm-vu5", created["description"])

        rc2, res2 = _run_cli(fake, ["post-build", "gm-vu5.i.2", "--no-sync"])
        self.assertEqual(rc2, 0)
        self.assertEqual(res2["status"], "blocked")
        self.assertEqual(res2["filed_ticket_id"], "gm-p0-1")
        self.assertEqual(res2["filed_ticket_priority"], 0)
        self.assertEqual(res2["filed_ticket_repo"], "llm_org/demo")
        self.assertTrue(res2["auto_blocked_bead"])
        self.assertTrue(res2["in_progress_cleared"])
        self.assertNotIn("in-progress", fake.issues["gm-vu5.i.2"]["labels"])
        self.assertIn(("gm-vu5.i.2", "gm-p0-1"), fake.deps)

        create_calls = [c for c in fake.calls if c[:2] == ["bd", "create"]]
        self.assertEqual(len(create_calls), 1)
        self.assertNotIn("gm-p0-2", fake.issues)

    def test_non_epic_merge_conflict_does_not_file_ticket(self) -> None:
        fake = FakeTriageBdState(
            [
                {
                    "id": "gm-vu5.i.3",
                    "title": "Unrelated merge conflict",
                    "status": "open",
                    "issue_type": "task",
                    "priority": 1,
                    "labels": ["in-progress"],
                    "description": "Repo: llm_org/demo",
                }
            ],
            comments={
                "gm-vu5.i.3": [
                    {
                        "text": (
                            "BLOCKED: merge conflict syncing origin/base "
                            "into feature/foo"
                        )
                    }
                ]
            },
        )
        rc, res = _run_cli(fake, ["post-build", "gm-vu5.i.3", "--no-sync"])
        self.assertEqual(rc, 0)
        self.assertEqual(res["status"], "blocked")
        self.assertIsNone(res["filed_ticket_id"])
        self.assertIsNone(res["filed_ticket_priority"])
        self.assertIsNone(res["filed_ticket_repo"])
        self.assertFalse(res["auto_blocked_bead"])
        self.assertFalse(res["in_progress_cleared"])
        self.assertEqual(fake.deps, [])
        self.assertEqual([c for c in fake.calls if c[:2] == ["bd", "create"]], [])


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
