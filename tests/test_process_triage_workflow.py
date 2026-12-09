"""Workflow unit tests for tools/lib/process_triage.py."""

from __future__ import annotations

import json
import os
import sys
import unittest
from unittest import mock

TOOLS_LIB = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "tools", "lib")
)
if TOOLS_LIB not in sys.path:
    sys.path.insert(0, TOOLS_LIB)

import process_triage  # noqa: E402


class FakeRunner:
    """Deterministic fake subprocess runner recording invoked commands."""

    def __init__(self, responses: dict[tuple[str, ...], tuple[int, str, str]]):
        self.responses = responses
        self.calls: list[list[str]] = []

    def __call__(
        self, cmd: list[str], cwd: str | None = None
    ) -> tuple[int, str, str]:
        self.calls.append(list(cmd))
        for prefix, resp in self.responses.items():
            if tuple(cmd[: len(prefix)]) == prefix:
                return resp
        return (0, "", "")


class TriageProcessBlockerTest(unittest.TestCase):
    def test_creates_p0_ticket_dep_blocks_clears_in_progress_and_syncs(self) -> None:
        runner = FakeRunner(
            {
                ("bd", "list"): (0, "[]", ""),
                ("bd", "create"): (0, json.dumps({"id": "gm-p0.1"}), ""),
                ("bd", "dep", "add"): (0, "", ""),
                ("bd", "label", "remove"): (0, "", ""),
                ("forgejo-sync", "sync"): (0, "synced 1 issue", ""),
            }
        )
        with mock.patch.dict(
            os.environ, {"HARNESS_REPO": "llm_org/pi-beads-harness"}, clear=False
        ), mock.patch("shutil.which", return_value="/usr/local/bin/forgejo-sync"):
            result = process_triage.triage_process_blocker(
                bead_id="sf-100",
                repo="admin_llm/style_framework",
                status="protocol_violation",
                reason="Builder did not swap in-progress -> needs-review.",
                no_sync=False,
                runner=runner,
            )

        self.assertTrue(result["triaged"])
        self.assertFalse(result["deduplicated"])
        self.assertEqual(result["filed_ticket_id"], "gm-p0.1")
        self.assertEqual(result["filed_ticket_priority"], 0)
        self.assertEqual(result["filed_ticket_repo"], "llm_org/pi-beads-harness")
        self.assertTrue(result["auto_blocked_bead"])
        self.assertTrue(result["in_progress_cleared"])
        self.assertTrue(result["sync"]["ran"])
        self.assertTrue(result["sync"]["ok"])
        self.assertEqual(result["sync"]["repo"], "llm_org/pi-beads-harness")

        create_cmds = [c for c in runner.calls if c[:2] == ["bd", "create"]]
        self.assertEqual(len(create_cmds), 1)
        create_cmd = create_cmds[0]
        self.assertIn("--priority", create_cmd)
        self.assertEqual(create_cmd[create_cmd.index("--priority") + 1], "0")
        self.assertIn("--labels", create_cmd)
        self.assertEqual(
            create_cmd[create_cmd.index("--labels") + 1], "harness,needs-plan"
        )

        self.assertIn(["bd", "dep", "add", "sf-100", "gm-p0.1"], runner.calls)
        self.assertIn(
            ["bd", "label", "remove", "sf-100", "in-progress"], runner.calls
        )
        self.assertIn(
            ["forgejo-sync", "sync", "--repo", "llm_org/pi-beads-harness"],
            runner.calls,
        )

    def test_idempotent_dedup_reuses_existing_open_ticket(self) -> None:
        spec = process_triage.classify_process_blocker(
            bead_id="sf-101",
            repo="admin_llm/style_framework",
            status="blocked",
            reason="BLOCKED: MISSING TOOLING (lizard) — add to repo mise.toml",
            harness_repo="llm_org/pi-beads-harness",
        )
        assert spec is not None
        existing_issues = [
            {
                "id": "sf-p0-existing",
                "status": "open",
                "priority": 0,
                "description": (
                    "Repo: admin_llm/style_framework\n"
                    f"Dedup-Signature: {spec.signature}\n"
                ),
            }
        ]
        runner = FakeRunner(
            {
                ("bd", "list"): (0, json.dumps(existing_issues), ""),
                ("bd", "dep", "add"): (0, "", ""),
                ("bd", "label", "remove"): (0, "", ""),
            }
        )
        with mock.patch.dict(
            os.environ, {"HARNESS_REPO": "llm_org/pi-beads-harness"}, clear=False
        ):
            result = process_triage.triage_process_blocker(
                bead_id="sf-101",
                repo="admin_llm/style_framework",
                status="blocked",
                reason="BLOCKED: MISSING TOOLING (lizard) — add to repo mise.toml",
                no_sync=True,
                runner=runner,
            )

        self.assertTrue(result["triaged"])
        self.assertTrue(result["deduplicated"])
        self.assertEqual(result["filed_ticket_id"], "sf-p0-existing")
        self.assertEqual(result["filed_ticket_priority"], 0)
        self.assertEqual(result["filed_ticket_repo"], "admin_llm/style_framework")
        self.assertTrue(result["auto_blocked_bead"])
        self.assertTrue(result["in_progress_cleared"])
        self.assertFalse(result["sync"]["ran"])
        self.assertEqual(result["sync"]["reason"], "disabled")

        create_cmds = [c for c in runner.calls if c[:2] == ["bd", "create"]]
        self.assertEqual(create_cmds, [])
        self.assertIn(
            ["bd", "dep", "add", "sf-101", "sf-p0-existing"], runner.calls
        )
        self.assertIn(
            ["bd", "label", "remove", "sf-101", "in-progress"], runner.calls
        )

    def test_project_spec_defect_syncs_bead_repo_not_harness_repo(self) -> None:
        runner = FakeRunner(
            {
                ("bd", "list"): (0, "[]", ""),
                ("bd", "create"): (0, json.dumps({"id": "sf-p0.2"}), ""),
                ("bd", "dep", "add"): (0, "", ""),
                ("bd", "label", "remove"): (0, "", ""),
                ("forgejo-sync", "sync"): (0, "ok", ""),
            }
        )
        with mock.patch.dict(
            os.environ, {"HARNESS_REPO": "llm_org/pi-beads-harness"}, clear=False
        ), mock.patch("shutil.which", return_value="/usr/local/bin/forgejo-sync"):
            result = process_triage.triage_process_blocker(
                bead_id="sf-200",
                repo="admin_llm/style_framework",
                status="blocked",
                reason="BLOCKED: invalid Verify: flag --max-complexity",
                no_sync=False,
                runner=runner,
            )

        self.assertEqual(result["filed_ticket_repo"], "admin_llm/style_framework")
        self.assertIn(
            ["forgejo-sync", "sync", "--repo", "admin_llm/style_framework"],
            runner.calls,
        )
        create_cmd = next(c for c in runner.calls if c[:2] == ["bd", "create"])
        self.assertNotIn("--labels", create_cmd)

    def test_non_process_blocker_is_noop(self) -> None:
        runner = FakeRunner({})
        result = process_triage.triage_process_blocker(
            bead_id="sf-300",
            repo="admin_llm/style_framework",
            status="blocked",
            reason="BLOCKED: NullPointerException in ServiceImpl",
            no_sync=False,
            runner=runner,
        )
        self.assertFalse(result["triaged"])
        self.assertIsNone(result["filed_ticket_id"])
        self.assertFalse(result["auto_blocked_bead"])
        self.assertFalse(result["in_progress_cleared"])
        self.assertEqual(runner.calls, [])

    def test_bd_create_failure_raises_runtime_error(self) -> None:
        runner = FakeRunner(
            {
                ("bd", "list"): (0, "[]", ""),
                ("bd", "create"): (1, "", "database locked"),
            }
        )
        with self.assertRaises(RuntimeError):
            process_triage.triage_process_blocker(
                bead_id="sf-400",
                repo="admin_llm/style_framework",
                status="protocol_violation",
                reason="Builder exited without updating labels.",
                no_sync=True,
                runner=runner,
            )

    def test_sync_failure_reports_forgejo_unreachable(self) -> None:
        runner = FakeRunner(
            {
                ("bd", "list"): (0, "[]", ""),
                ("bd", "create"): (0, json.dumps({"id": "gm-p0.9"}), ""),
                ("bd", "dep", "add"): (0, "", ""),
                ("bd", "label", "remove"): (0, "", ""),
                ("forgejo-sync", "sync"): (1, "", "ERROR: Forgejo unreachable"),
            }
        )
        with mock.patch.dict(
            os.environ, {"HARNESS_REPO": "llm_org/pi-beads-harness"}, clear=False
        ), mock.patch("shutil.which", return_value="/usr/local/bin/forgejo-sync"):
            result = process_triage.triage_process_blocker(
                bead_id="sf-500",
                repo="admin_llm/style_framework",
                status="protocol_violation",
                reason="Builder did not swap in-progress -> needs-review.",
                no_sync=False,
                runner=runner,
            )

        self.assertTrue(result["sync"]["ran"])
        self.assertFalse(result["sync"]["ok"])
        self.assertEqual(result["sync"]["reason"], "forgejo_unreachable")
        self.assertIn("unreachable", result["sync"]["output"].lower())

    def test_scoped_forgejo_push_unscoped_runs_sync_without_repo(self) -> None:
        runner = FakeRunner({("forgejo-sync", "sync"): (0, "synced all", "")})
        with mock.patch("shutil.which", return_value="/usr/local/bin/forgejo-sync"):
            res = process_triage._scoped_forgejo_push("", False, runner)

        self.assertTrue(res["ran"])
        self.assertTrue(res["ok"])
        self.assertEqual(res["repo"], "")
        self.assertEqual(runner.calls, [["forgejo-sync", "sync"]])


if __name__ == "__main__":
    unittest.main()
