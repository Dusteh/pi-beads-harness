"""Unit tests for tools/lib/process_triage.py."""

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


class ClassifyProcessBlockerTest(unittest.TestCase):
    def test_resolve_harness_repo_env_precedence(self) -> None:
        self.assertEqual(
            process_triage.resolve_harness_repo(
                {"HARNESS_REPO": "custom_org/pi-beads-harness.git/"}
            ),
            "custom_org/pi-beads-harness",
        )
        self.assertEqual(
            process_triage.resolve_harness_repo({"GIT_ORG": "my_org"}),
            "my_org/pi-beads-harness",
        )
        self.assertEqual(
            process_triage.resolve_harness_repo({"GIT_USER": "alice"}),
            "alice/pi-beads-harness",
        )
        self.assertEqual(
            process_triage.resolve_harness_repo({}),
            "llm_org/pi-beads-harness",
        )

    def test_protocol_violation_routes_to_harness_as_p0_bug(self) -> None:
        spec = process_triage.classify_process_blocker(
            bead_id="sf-42",
            repo="admin_llm/style_framework",
            status="protocol_violation",
            reason="Builder did not swap in-progress -> needs-review.",
            harness_repo="llm_org/pi-beads-harness",
        )
        self.assertIsNotNone(spec)
        assert spec is not None
        self.assertEqual(spec.category, "protocol_violation")
        self.assertEqual(spec.issue_type, "bug")
        self.assertEqual(spec.priority, 0)
        self.assertEqual(spec.target_repo, "llm_org/pi-beads-harness")
        self.assertEqual(spec.labels, ("harness", "needs-plan"))
        self.assertTrue(spec.is_harness_defect)
        self.assertIn("Repo: llm_org/pi-beads-harness", spec.description)
        self.assertIn(f"Dedup-Signature: {spec.signature}", spec.description)

    def test_verify_preflight_exit_2_routes_to_harness_as_p0_bug(self) -> None:
        spec = process_triage.classify_process_blocker(
            bead_id="sf-10",
            repo="admin_llm/style_framework",
            status="blocked",
            reason="BLOCKED: bead-verify preflight exit 2: verify_preflight.py missing",
            harness_repo="llm_org/pi-beads-harness",
        )
        self.assertIsNotNone(spec)
        assert spec is not None
        self.assertEqual(spec.category, "verify_preflight")
        self.assertEqual(spec.issue_type, "bug")
        self.assertEqual(spec.priority, 0)
        self.assertEqual(spec.target_repo, "llm_org/pi-beads-harness")
        self.assertEqual(spec.labels, ("harness", "needs-plan"))

    def test_invalid_verify_flags_routes_to_bead_repo_as_p0_chore(self) -> None:
        spec = process_triage.classify_process_blocker(
            bead_id="sf-11",
            repo="admin_llm/style_framework",
            status="blocked",
            reason="BLOCKED: invalid Verify: flag --max-complexity rejected by ruff",
            harness_repo="llm_org/pi-beads-harness",
        )
        self.assertIsNotNone(spec)
        assert spec is not None
        self.assertEqual(spec.category, "invalid_verify_flags")
        self.assertEqual(spec.issue_type, "chore")
        self.assertEqual(spec.priority, 0)
        self.assertEqual(spec.target_repo, "admin_llm/style_framework")
        self.assertEqual(spec.labels, ())
        self.assertFalse(spec.is_harness_defect)

    def test_missing_tooling_routes_to_bead_repo_and_normalizes_tool(self) -> None:
        spec1 = process_triage.classify_process_blocker(
            bead_id="sf-21",
            repo="admin_llm/style_framework",
            status="blocked",
            reason="BLOCKED: MISSING TOOLING (lizard) — add to repo mise.toml",
            harness_repo="llm_org/pi-beads-harness",
        )
        spec2 = process_triage.classify_process_blocker(
            bead_id="sf-99",
            repo="admin_llm/style_framework",
            status="blocked",
            reason="BLOCKED: MISSING TOOLING (lizard) — not installed in image",
            harness_repo="llm_org/pi-beads-harness",
        )
        self.assertIsNotNone(spec1)
        self.assertIsNotNone(spec2)
        assert spec1 is not None and spec2 is not None
        self.assertEqual(spec1.category, "missing_tooling")
        self.assertEqual(spec1.issue_type, "chore")
        self.assertEqual(spec1.priority, 0)
        self.assertEqual(spec1.target_repo, "admin_llm/style_framework")
        self.assertEqual(spec1.signature, spec2.signature)
        self.assertIn("lizard", spec1.signature)

    def test_harness_cli_error_routes_to_harness_and_normalizes_ephemeral_paths(
        self,
    ) -> None:
        spec1 = process_triage.classify_process_blocker(
            bead_id="gm-1",
            repo="admin_llm/style_framework",
            status="blocked",
            reason=(
                "BLOCKED: start failed: bead-build could not checkout "
                "/tmp/bead-ws-build-gm-1-abc123/repo"
            ),
            harness_repo="llm_org/pi-beads-harness",
        )
        spec2 = process_triage.classify_process_blocker(
            bead_id="gm-2",
            repo="admin_llm/style_framework",
            status="blocked",
            reason=(
                "BLOCKED: start failed: bead-build could not checkout "
                "/tmp/bead-ws-build-gm-2-xyz999/repo"
            ),
            harness_repo="llm_org/pi-beads-harness",
        )
        self.assertIsNotNone(spec1)
        self.assertIsNotNone(spec2)
        assert spec1 is not None and spec2 is not None
        self.assertEqual(spec1.category, "harness_cli_error")
        self.assertEqual(spec1.priority, 0)
        self.assertEqual(spec1.target_repo, "llm_org/pi-beads-harness")
        self.assertEqual(spec1.labels, ("harness", "needs-plan"))
        self.assertEqual(spec1.signature, spec2.signature)

    def test_non_harness_defect_on_harness_repo_omits_harness_labels(self) -> None:
        spec = process_triage.classify_process_blocker(
            bead_id="gm-5",
            repo="llm_org/pi-beads-harness",
            status="blocked",
            reason="BLOCKED: MISSING TOOLING (shellcheck) — add to repo mise.toml",
            harness_repo="llm_org/pi-beads-harness",
        )
        self.assertIsNotNone(spec)
        assert spec is not None
        self.assertEqual(spec.target_repo, "llm_org/pi-beads-harness")
        self.assertFalse(spec.is_harness_defect)
        self.assertEqual(spec.labels, ())

    def test_epic_merge_conflict_classification_ahead_of_harness_cli_error(
        self,
    ) -> None:
        spec = process_triage.classify_process_blocker(
            bead_id="gm-s5a.1",
            repo="admin_llm/style_framework",
            status="blocked",
            reason=(
                "BLOCKED: start failed: bead-build: merge conflict syncing "
                "origin/base into epic/gm-s5a in /tmp/bead-ws-build-gm-s5a.1-abc/repo."
            ),
            harness_repo="llm_org/pi-beads-harness",
        )
        self.assertIsNotNone(spec)
        assert spec is not None
        self.assertEqual(spec.category, "epic_merge_conflict")
        self.assertEqual(spec.issue_type, "chore")
        self.assertEqual(spec.priority, 0)
        self.assertFalse(spec.is_harness_defect)
        self.assertEqual(spec.target_repo, "admin_llm/style_framework")
        self.assertEqual(spec.labels, ())
        self.assertEqual(spec.title, "Resolve epic merge conflict: epic/gm-s5a")
        self.assertIn("Base branch: epic/gm-s5a", spec.description)
        self.assertIn("epic/gm-s5a", spec.signature)

    def test_epic_merge_conflict_per_epic_dedup_separation(self) -> None:
        spec1 = process_triage.classify_process_blocker(
            bead_id="gm-s5a.1",
            repo="admin_llm/style_framework",
            status="blocked",
            reason="BLOCKED: merge conflict syncing origin/base into epic/gm-s5a",
            harness_repo="llm_org/pi-beads-harness",
        )
        spec2 = process_triage.classify_process_blocker(
            bead_id="gm-vu5.1",
            repo="admin_llm/style_framework",
            status="blocked",
            reason="BLOCKED: merge conflict syncing origin/base into epic/gm-vu5",
            harness_repo="llm_org/pi-beads-harness",
        )
        self.assertIsNotNone(spec1)
        self.assertIsNotNone(spec2)
        assert spec1 is not None and spec2 is not None
        self.assertNotEqual(spec1.signature, spec2.signature)
        self.assertIn("epic/gm-s5a", spec1.signature)
        self.assertIn("epic/gm-vu5", spec2.signature)

    def test_epic_merge_conflict_same_epic_deduplication(self) -> None:
        spec1 = process_triage.classify_process_blocker(
            bead_id="gm-s5a.1",
            repo="admin_llm/style_framework",
            status="blocked",
            reason=(
                "BLOCKED: start failed: merge conflict syncing origin/base "
                "into epic/gm-s5a in /tmp/bead-ws-build-gm-s5a.1-aaa/repo."
            ),
            harness_repo="llm_org/pi-beads-harness",
        )
        spec2 = process_triage.classify_process_blocker(
            bead_id="gm-s5a.2",
            repo="admin_llm/style_framework",
            status="blocked",
            reason=(
                "BLOCKED: start failed: merge conflict syncing origin/main "
                "into epic/gm-s5a in /tmp/bead-ws-build-gm-s5a.2-zzz/repo."
            ),
            harness_repo="llm_org/pi-beads-harness",
        )
        self.assertIsNotNone(spec1)
        self.assertIsNotNone(spec2)
        assert spec1 is not None and spec2 is not None
        self.assertEqual(spec1.signature, spec2.signature)
        self.assertEqual(
            process_triage.normalize_dedup_signature(
                "epic_merge_conflict",
                "BLOCKED: merge conflict syncing origin/base into epic/gm-s5a.",
                "admin_llm/style_framework",
            ),
            spec1.signature,
        )

    def test_epic_merge_conflict_on_harness_repo_omits_harness_labels(self) -> None:
        spec = process_triage.classify_process_blocker(
            bead_id="gm-hd2.i.1",
            repo="llm_org/pi-beads-harness",
            status="blocked",
            reason=(
                "BLOCKED: start failed: merge conflict syncing origin/base "
                "into epic/gm-hd2."
            ),
            harness_repo="llm_org/pi-beads-harness",
        )
        self.assertIsNotNone(spec)
        assert spec is not None
        self.assertEqual(spec.category, "epic_merge_conflict")
        self.assertEqual(spec.issue_type, "chore")
        self.assertFalse(spec.is_harness_defect)
        self.assertEqual(spec.target_repo, "llm_org/pi-beads-harness")
        self.assertEqual(spec.labels, ())
        self.assertIn("Base branch: epic/gm-hd2", spec.description)

    def test_non_epic_merge_conflict_does_not_match_epic_merge_conflict(self) -> None:
        self.assertIsNone(
            process_triage.classify_process_blocker(
                bead_id="sf-32",
                repo="admin_llm/style_framework",
                status="blocked",
                reason="BLOCKED: merge conflict syncing origin/base into base",
                harness_repo="llm_org/pi-beads-harness",
            )
        )

    def test_harness_p0_ticket_emits_base_branch_right_after_repo(self) -> None:
        harness_defect = process_triage.classify_process_blocker(
            bead_id="sf-42",
            repo="admin_llm/style_framework",
            status="protocol_violation",
            reason="Builder did not swap in-progress -> needs-review.",
            harness_repo="llm_org/pi-beads-harness",
        )
        harness_cli_defect = process_triage.classify_process_blocker(
            bead_id="gm-5",
            repo="llm_org/pi-beads-harness",
            status="blocked",
            reason="BLOCKED: bead-build start failed: exit 1 at 'return 1'",
            harness_repo="llm_org/pi-beads-harness",
        )
        for spec in (harness_defect, harness_cli_defect):
            self.assertIsNotNone(spec)
            assert spec is not None
            self.assertIn("harness", spec.labels)
            self.assertTrue(
                spec.description.startswith(
                    f"Repo: {spec.target_repo}\nBase branch: base\n"
                    f"Dedup-Signature: {spec.signature}\n"
                ),
                msg=f"Unexpected description:\n{spec.description}",
            )

    def test_non_harness_p0_ticket_omits_base_branch(self) -> None:
        spec = process_triage.classify_process_blocker(
            bead_id="sf-11",
            repo="admin_llm/style_framework",
            status="blocked",
            reason="BLOCKED: invalid Verify: flag --max-complexity rejected by ruff",
            harness_repo="llm_org/pi-beads-harness",
        )
        self.assertIsNotNone(spec)
        assert spec is not None
        self.assertNotIn("harness", spec.labels)
        self.assertNotIn("Base branch:", spec.description)
        self.assertTrue(
            spec.description.startswith(
                f"Repo: {spec.target_repo}\nDedup-Signature: {spec.signature}\n"
            ),
            msg=f"Unexpected description:\n{spec.description}",
        )

    def test_non_process_blocker_returns_none(self) -> None:
        self.assertIsNone(
            process_triage.classify_process_blocker(
                bead_id="sf-30",
                repo="admin_llm/style_framework",
                status="blocked",
                reason="BLOCKED: assertion failed in ParserTest.testParse",
                harness_repo="llm_org/pi-beads-harness",
            )
        )
        self.assertIsNone(
            process_triage.classify_process_blocker(
                bead_id="sf-31",
                repo="admin_llm/style_framework",
                status="ready_for_review",
                reason="",
                harness_repo="llm_org/pi-beads-harness",
            )
        )


class TriageProcessBlockerTest(unittest.TestCase):
    def test_creates_p0_ticket_dep_blocks_clears_in_progress_and_syncs(self) -> None:
        runner = FakeRunner(
            {
                ("bd", "list"): (0, "[]", ""),
                ("bd", "create"): (0, json.dumps({"id": "gm-p0.1"}), ""),
                ("bd", "dep", "add"): (0, "", ""),
                ("bd", "label", "remove"): (0, "", ""),
                ("forgejo-sync", "push"): (0, "pushed 1 issue", ""),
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
            ["forgejo-sync", "push", "--repo", "llm_org/pi-beads-harness"],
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
                ("forgejo-sync", "push"): (0, "ok", ""),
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
            ["forgejo-sync", "push", "--repo", "admin_llm/style_framework"],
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


if __name__ == "__main__":
    unittest.main()
