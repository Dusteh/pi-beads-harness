"""Unit tests for tools/bead_orchestrator.py deterministic control plane."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import NamedTuple
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import bead_orchestrator as bo  # noqa: E402


class _IssueFilter(NamedTuple):
    type_f: str | None
    label_f: str | None
    status_f: str | None
    excl_labels: frozenset[str]
    excl_types: frozenset[str]
    include_all: bool


class FakeBdState:
    def __init__(
        self,
        issues: list[dict],
        comments: dict[str, list[dict]] | None = None,
        deps_down: dict[str, list[dict]] | None = None,
        sync_result: tuple[int, str, str] | None = None,
    ):
        self.issues = {it["id"]: dict(it) for it in issues}
        self.comments = comments or {}
        self.deps_down = deps_down or {}
        self.sync_result = sync_result
        self.calls: list[list[str]] = []

    def run_cmd(self, cmd: list[str], cwd: str | None = None) -> tuple[int, str, str]:
        self.calls.append(list(cmd))
        if cmd[0] == "forgejo-sync":
            if self.sync_result is not None:
                return self.sync_result
            return (0, f"[sync] {cmd[-1]}: ok", "")
        if cmd[0] == "git":
            return (0, "", "")
        if cmd[0] != "bd":
            return (1, "", f"unexpected cmd {cmd}")

        sub = cmd[1]
        if sub == "show":
            bid = cmd[2]
            it = self.issues.get(bid)
            return (0, json.dumps([it] if it else []), "")
        if sub == "comments":
            bid = cmd[2]
            return (0, json.dumps(self.comments.get(bid, [])), "")
        if sub == "label" and cmd[2] == "remove":
            bid, lbl = cmd[3], cmd[4]
            if bid in self.issues:
                self.issues[bid]["labels"] = [
                    x for x in self.issues[bid].get("labels", []) if x != lbl
                ]
            return (0, "", "")
        if sub == "dep" and cmd[2] == "list":
            bid = cmd[3]
            return (0, json.dumps(self.deps_down.get(bid, [])), "")
        if sub in ("list", "ready"):
            filtered = self._filter_issues(cmd[2:], ready_only=(sub == "ready"))
            return (0, json.dumps(filtered), "")
        return (1, "", f"unhandled bd args: {cmd}")

    @staticmethod
    def _parse_filter_args(args: list[str]) -> _IssueFilter:
        type_f = None
        label_f = None
        status_f = None
        excl_labels: set[str] = set()
        excl_types: set[str] = set()
        include_all = False
        i = 0
        while i < len(args):
            a = args[i]
            if a == "--all":
                include_all = True
                i += 1
            elif a == "--type":
                type_f = args[i + 1]
                i += 2
            elif a == "--label":
                label_f = args[i + 1]
                i += 2
            elif a == "--status":
                status_f = args[i + 1]
                i += 2
            elif a.startswith("--exclude-label="):
                excl_labels.update(a.split("=", 1)[1].split(","))
                i += 1
            elif a.startswith("--exclude-type="):
                excl_types.update(a.split("=", 1)[1].split(","))
                i += 1
            else:
                i += 1
        return _IssueFilter(
            type_f=type_f,
            label_f=label_f,
            status_f=status_f,
            excl_labels=frozenset(excl_labels),
            excl_types=frozenset(excl_types),
            include_all=include_all,
        )

    @staticmethod
    def _matches_filter(it: dict, flt: _IssueFilter, ready_only: bool) -> bool:
        st = (it.get("status") or "open").lower()
        if not flt.include_all and flt.status_f is None and st == "closed":
            return False
        if flt.status_f and st != flt.status_f:
            return False
        if ready_only and it.get("_blocked"):
            return False
        issue_type = (it.get("issue_type") or "").lower()
        if flt.type_f and issue_type != flt.type_f:
            return False
        if issue_type in flt.excl_types:
            return False
        labels = set(it.get("labels") or [])
        if flt.label_f and flt.label_f not in labels:
            return False
        return not (labels & flt.excl_labels)

    def _filter_issues(self, args: list[str], ready_only: bool) -> list[dict]:
        flt = self._parse_filter_args(args)
        return [
            it
            for it in self.issues.values()
            if self._matches_filter(it, flt, ready_only)
        ]


def run_next(fake: FakeBdState, extra_args: list[str] | None = None) -> dict:
    args = ["next", *(extra_args or [])]
    with mock.patch.object(bo, "run_cmd", side_effect=fake.run_cmd):
        # invoke via main to test CLI parsing too
        import io
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            rc = bo.main(args)
        if rc != 0:
            raise AssertionError(f"bo.main({args}) returned {rc}: {buf.getvalue()}")
        return json.loads(buf.getvalue())


class BeadOrchestratorTest(unittest.TestCase):
    def _run_next(self, fake: FakeBdState, extra_args: list[str] | None = None) -> dict:
        return run_next(fake, extra_args)

    def test_stops_on_orphaned_in_progress(self) -> None:
        fake = FakeBdState([
            {
                "id": "gm-1.i.1",
                "title": "Stuck",
                "status": "open",
                "issue_type": "task",
                "labels": ["in-progress"],
                "priority": 2,
                "description": "Repo: llm_org/demo",
            },
            {
                "id": "gm-1.i.2",
                "title": "Ready",
                "status": "open",
                "issue_type": "task",
                "labels": [],
                "priority": 2,
                "description": "Repo: llm_org/demo",
            },
        ])
        res = self._run_next(fake)
        self.assertEqual(res["action"], "stop")
        self.assertEqual(res["reason"], "orphaned_in_progress")
        self.assertEqual(res["bead_id"], "gm-1.i.1")

    def test_strict_priority_order_bug_over_review_over_task_over_chore(self) -> None:
        fake = FakeBdState([
            {
                "id": "gm-1.c.1",
                "title": "Chore",
                "status": "open",
                "issue_type": "chore",
                "labels": [],
                "priority": 1,
                "description": "Repo: llm_org/demo",
            },
            {
                "id": "gm-1.i.1",
                "title": "Task",
                "status": "open",
                "issue_type": "task",
                "labels": [],
                "priority": 1,
                "description": "Repo: llm_org/demo",
            },
            {
                "id": "gm-1.i.2",
                "title": "Review",
                "status": "open",
                "issue_type": "task",
                "labels": ["needs-review"],
                "priority": 2,
                "description": "Repo: llm_org/demo",
            },
            {
                "id": "gm-1.b.1",
                "title": "Bug",
                "status": "open",
                "issue_type": "bug",
                "labels": [],
                "priority": 2,
                "description": "Repo: llm_org/demo",
            },
        ])
        # 1. Bug wins first
        r1 = self._run_next(fake)
        self.assertEqual(
            (r1["action"], r1["agent"], r1["bead_id"]),
            ("build", "builder", "gm-1.b.1"),
        )

        # 2. Close bug -> needs-review wins next
        fake.issues["gm-1.b.1"]["status"] = "closed"
        r2 = self._run_next(fake)
        self.assertEqual(
            (r2["action"], r2["agent"], r2["bead_id"]),
            ("review", "reviewer", "gm-1.i.2"),
        )

        # 3. Close review -> task wins next
        fake.issues["gm-1.i.2"]["status"] = "closed"
        r3 = self._run_next(fake)
        self.assertEqual(
            (r3["action"], r3["agent"], r3["bead_id"]),
            ("build", "builder", "gm-1.i.1"),
        )

        # 4. Close task -> chore fallback wins last
        fake.issues["gm-1.i.1"]["status"] = "closed"
        r4 = self._run_next(fake)
        self.assertEqual(
            (r4["action"], r4["agent"], r4["bead_id"]),
            ("build", "builder", "gm-1.c.1"),
        )

    def test_stale_needs_review_on_unbuilt_bug_is_stripped_and_built(self) -> None:
        fake = FakeBdState(
            [
                {
                    "id": "gm-1.b.2",
                    "title": "New bug",
                    "status": "open",
                    "issue_type": "bug",
                    "labels": ["needs-review"],
                    "priority": 0,
                    "description": "Repo: llm_org/demo",
                }
            ],
            comments={"gm-1.b.2": []},
        )
        res = self._run_next(fake)
        self.assertEqual(res["action"], "build")
        self.assertEqual(res["queue"], "bug_stale_review_stripped")
        self.assertNotIn("needs-review", fake.issues["gm-1.b.2"]["labels"])

    def test_stops_on_dirty_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo_dir = Path(td) / "demo"
            repo_dir.mkdir()
            subprocess.run(["git", "-C", str(repo_dir), "init", "-q"], check=True)
            (repo_dir / "dirty.txt").write_text("uncommitted", encoding="utf-8")

            fake = FakeBdState([
                {
                    "id": "gm-1.i.1",
                    "title": "Task",
                    "status": "open",
                    "issue_type": "task",
                    "labels": [],
                    "priority": 2,
                    "description": "Repo: llm_org/demo",
                },
            ])
            orig_run = bo.run_cmd

            def dispatch(cmd: list[str], cwd: str | None = None):
                if cmd[0] == "git":
                    return orig_run(cmd, cwd)
                return fake.run_cmd(cmd, cwd)

            import io
            buf = io.StringIO()
            with (
                mock.patch.object(bo, "run_cmd", side_effect=dispatch),
                mock.patch("sys.stdout", buf),
            ):
                rc = bo.main(["next", "--work-dir", td])
            self.assertEqual(rc, 0)
            res = json.loads(buf.getvalue())
            self.assertEqual(res["action"], "stop")
            self.assertEqual(res["reason"], "dirty_worktree")
            self.assertIn("?? dirty.txt", res["dirty_files"])

    def test_triggers_epic_hygiene_when_all_children_closed(self) -> None:
        fake = FakeBdState([
            {
                "id": "gm-9",
                "title": "Epic Nine",
                "status": "open",
                "issue_type": "epic",
                "labels": [],
                "priority": 2,
                "description": "Repo: llm_org/demo",
            },
            {
                "id": "gm-9.i.1",
                "parent": "gm-9",
                "title": "Child 1",
                "status": "closed",
                "issue_type": "task",
                "labels": [],
                "priority": 2,
                "description": "Repo: llm_org/demo",
            },
        ])
        res = self._run_next(fake)
        self.assertEqual(res["action"], "hygiene")
        self.assertEqual(res["agent"], "hygiene")
        self.assertEqual(res["bead_id"], "gm-9")
        self.assertEqual(res["repo"], "llm_org/demo")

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
        import io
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

    def test_post_build_detects_blocked_and_protocol_violation(self) -> None:
        fake_blocked = FakeBdState(
            [
                {
                    "id": "gm-1.i.1",
                    "title": "Task",
                    "status": "open",
                    "issue_type": "task",
                    "labels": [],
                    "priority": 2,
                    "description": "Repo: llm_org/demo",
                }
            ],
            comments={"gm-1.i.1": [{"text": "BLOCKED: MISSING TOOLING (blender)"}]},
        )
        import io
        buf = io.StringIO()
        with (
            mock.patch.object(bo, "run_cmd", side_effect=fake_blocked.run_cmd),
            mock.patch("sys.stdout", buf),
        ):
            bo.main(["post-build", "gm-1.i.1", "--no-sync"])
        res = json.loads(buf.getvalue())
        self.assertEqual(res["status"], "blocked")
        self.assertEqual(res["next_action"], "stop")

        fake_viol = FakeBdState(
            [
                {
                    "id": "gm-1.i.2",
                    "title": "Task",
                    "status": "open",
                    "issue_type": "task",
                    "labels": ["in-progress"],
                    "priority": 2,
                    "description": "Repo: llm_org/demo",
                }
            ],
            comments={"gm-1.i.2": []},
        )
        buf2 = io.StringIO()
        with (
            mock.patch.object(bo, "run_cmd", side_effect=fake_viol.run_cmd),
            mock.patch("sys.stdout", buf2),
        ):
            bo.main(["post-build", "gm-1.i.2", "--no-sync"])
        res2 = json.loads(buf2.getvalue())
        self.assertEqual(res2["status"], "protocol_violation")
        self.assertEqual(res2["next_action"], "stop")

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
        import io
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
            res_ok = self._run_next(fake_ok)
        self.assertEqual(res_ok["action"], "build")
        self.assertEqual(fake_ok.calls[0], ["forgejo-sync", "sync"])

        fake_nosync = FakeBdState([issue])
        with mock.patch("shutil.which", return_value="/usr/local/bin/forgejo-sync"):
            res_nosync = self._run_next(fake_nosync, ["--no-sync"])
        self.assertEqual(res_nosync["action"], "build")
        self.assertFalse(any(c[0] == "forgejo-sync" for c in fake_nosync.calls))

        fake_fail = FakeBdState([issue], sync_result=(1, "", "dial tcp: connection refused"))
        with mock.patch("shutil.which", return_value="/usr/local/bin/forgejo-sync"):
            res_fail = self._run_next(fake_fail)
        self.assertEqual(res_fail["action"], "stop")
        self.assertEqual(res_fail["status"], "error")
        self.assertEqual(res_fail["reason"], "forgejo_unreachable")
        self.assertIn("connection refused", res_fail["error"])
        self.assertEqual(fake_fail.calls, [["forgejo-sync", "sync"]])

    def test_report_syncs_honors_flags_and_stops_on_unreachable(self) -> None:
        import io
        issue = {
            "id": "gm-1.i.1", "title": "HITL task", "status": "open",
            "issue_type": "task", "labels": ["needs-hitl"],
            "description": "Repo: llm_org/demo\nManual test (HITL): verify UI",
        }
        for args, sync_res, expect_cmd, expect_err in [
            (["report"], None, ["forgejo-sync", "sync"], False),
            (["report", "--repo", "llm_org/demo"], None, ["forgejo-sync", "sync", "--repo", "llm_org/demo"], False),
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
        import io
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
