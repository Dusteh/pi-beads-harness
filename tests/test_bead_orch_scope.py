"""Unit tests for tools/lib/orch_scope.py pure scope-filtering helpers."""

from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools" / "lib"))
sys.path.insert(0, str(ROOT / "tests"))

import orch_scope  # noqa: E402
from test_bead_orchestrator import FakeBdState, run_next  # noqa: E402


def _extract_repo(desc: str) -> str:
    for line in (desc or "").splitlines():
        if line.startswith("Repo:"):
            return line.split(":", 1)[1].strip().rstrip("/")
    return ""


def _issue(
    iid: str,
    *,
    parent: str | None = None,
    repo: str | None = None,
    issue_type: str = "task",
) -> dict[str, object]:
    item: dict[str, object] = {
        "id": iid,
        "issue_type": issue_type,
        "description": f"Repo: {repo}\n\nGoal: test" if repo else "Goal: test",
    }
    if parent is not None:
        item["parent"] = parent
    return item


class MatchesEpicTest(unittest.TestCase):
    def test_matches_parent_and_child_id_formats(self) -> None:
        self.assertTrue(
            orch_scope.matches_epic(_issue("gm-s5a.i.1", parent="gm-s5a"), "gm-s5a")
        )
        self.assertTrue(orch_scope.matches_epic(_issue("gm-s5a.i.1"), "gm-s5a"))
        self.assertTrue(orch_scope.matches_epic(_issue("gm-s5a.b.1"), "gm-s5a"))
        self.assertTrue(orch_scope.matches_epic(_issue("gm-s5a.c.1"), "gm-s5a"))
        self.assertTrue(
            orch_scope.matches_epic(_issue("standalone-1", parent="gm-s5a"), "gm-s5a")
        )

    def test_excludes_epic_itself_and_non_matching_siblings(self) -> None:
        self.assertFalse(
            orch_scope.matches_epic(
                _issue("gm-s5a", issue_type="epic"),
                "gm-s5a",
            )
        )
        self.assertFalse(orch_scope.matches_epic(_issue("gm-s5a"), "gm-s5a"))
        self.assertFalse(
            orch_scope.matches_epic(
                _issue("gm-s5a.sub", parent="gm-s5a", issue_type="epic"),
                "gm-s5a",
            )
        )
        # Prefix boundary: gm-s5a2 must NOT match gm-s5a
        self.assertFalse(orch_scope.matches_epic(_issue("gm-s5a2.i.1"), "gm-s5a"))
        self.assertFalse(orch_scope.matches_epic(_issue("other.i.1"), "gm-s5a"))

    def test_empty_or_none_epic_id_returns_false(self) -> None:
        child = _issue("gm-s5a.i.1", parent="gm-s5a")
        self.assertFalse(orch_scope.matches_epic(child, ""))
        self.assertFalse(orch_scope.matches_epic(child, "   "))
        self.assertFalse(orch_scope.matches_epic(child, None))


class MatchesRepoTest(unittest.TestCase):
    def test_matches_normalized_owner_repo(self) -> None:
        item = _issue("gm-s5a.i.1", repo="llm_org/pi-beads-harness/")
        self.assertTrue(
            orch_scope.matches_repo(item, "llm_org/pi-beads-harness", _extract_repo)
        )
        self.assertTrue(
            orch_scope.matches_repo(
                item, "  LLM_ORG/Pi-Beads-Harness.git/ ", _extract_repo
            )
        )
        # Default extractor when extract_repo_fn is omitted
        self.assertTrue(orch_scope.matches_repo(item, "llm_org/pi-beads-harness"))

    def test_rejects_mismatch_missing_repo_or_empty_target(self) -> None:
        item = _issue("gm-s5a.i.1", repo="llm_org/pi-beads-harness")
        no_repo = _issue("gm-s5a.i.2")
        self.assertFalse(
            orch_scope.matches_repo(item, "llm_org/other-repo", _extract_repo)
        )
        self.assertFalse(
            orch_scope.matches_repo(no_repo, "llm_org/pi-beads-harness", _extract_repo)
        )
        self.assertFalse(orch_scope.matches_repo(item, "", _extract_repo))
        self.assertFalse(orch_scope.matches_repo(item, None, _extract_repo))


class FilterCandidatesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.issues = [
            _issue("gm-s5a", repo="llm_org/pi-beads-harness", issue_type="epic"),
            _issue("gm-s5a.i.1", parent="gm-s5a", repo="llm_org/pi-beads-harness"),
            _issue("gm-s5a.b.1", repo="llm_org/pi-beads-harness"),
            _issue("gm-s5a.c.1", repo="llm_org/other-repo"),
            _issue("gm-zzz.i.1", parent="gm-zzz", repo="llm_org/pi-beads-harness"),
            _issue("gm-zzz.i.2", parent="gm-zzz", repo="llm_org/other-repo"),
        ]

    def test_none_and_empty_filters_pass_through_without_mutating(self) -> None:
        snapshot = copy.deepcopy(self.issues)
        out_none = orch_scope.filter_candidates(
            self.issues, epic_id=None, repo=None, extract_repo_fn=_extract_repo
        )
        out_empty = orch_scope.filter_candidates(
            self.issues, epic_id="  ", repo="", extract_repo_fn=_extract_repo
        )
        self.assertEqual(
            [it["id"] for it in out_none], [it["id"] for it in self.issues]
        )
        self.assertEqual(
            [it["id"] for it in out_empty], [it["id"] for it in self.issues]
        )
        self.assertIsNot(out_none, self.issues)
        self.assertEqual(self.issues, snapshot)

    def test_epic_only_filter(self) -> None:
        filtered = orch_scope.filter_candidates(
            self.issues, epic_id="gm-s5a", extract_repo_fn=_extract_repo
        )
        self.assertEqual(
            [it["id"] for it in filtered],
            ["gm-s5a.i.1", "gm-s5a.b.1", "gm-s5a.c.1"],
        )

    def test_repo_only_filter(self) -> None:
        filtered = orch_scope.filter_candidates(
            self.issues,
            repo="llm_org/pi-beads-harness/",
            extract_repo_fn=_extract_repo,
        )
        self.assertEqual(
            [it["id"] for it in filtered],
            ["gm-s5a", "gm-s5a.i.1", "gm-s5a.b.1", "gm-zzz.i.1"],
        )

    def test_combined_epic_and_repo_filter(self) -> None:
        filtered = orch_scope.filter_candidates(
            self.issues,
            epic_id="gm-s5a",
            repo="llm_org/pi-beads-harness",
            extract_repo_fn=_extract_repo,
        )
        self.assertEqual(
            [it["id"] for it in filtered],
            ["gm-s5a.i.1", "gm-s5a.b.1"],
        )

    def test_no_matches_returns_empty_list(self) -> None:
        filtered = orch_scope.filter_candidates(
            self.issues,
            epic_id="gm-nonexistent",
            repo="llm_org/pi-beads-harness",
            extract_repo_fn=_extract_repo,
        )
        self.assertEqual(filtered, [])


class EpicMatchesScopeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.entry = {
            "epic_id": "gm-s5a",
            "title": "Scoping epic",
            "repo": "llm_org/pi-beads-harness",
            "local_dir": "pi-beads-harness",
            "closed_children": 3,
        }

    def test_pass_through_when_unscoped(self) -> None:
        self.assertTrue(orch_scope.epic_matches_scope(self.entry))
        self.assertTrue(orch_scope.epic_matches_scope(self.entry, epic_id="", repo=" "))

    def test_epic_only_repo_only_and_combined(self) -> None:
        self.assertTrue(orch_scope.epic_matches_scope(self.entry, epic_id="gm-s5a"))
        self.assertFalse(orch_scope.epic_matches_scope(self.entry, epic_id="gm-other"))
        self.assertTrue(
            orch_scope.epic_matches_scope(
                self.entry, repo="LLM_ORG/pi-beads-harness.git"
            )
        )
        self.assertFalse(
            orch_scope.epic_matches_scope(self.entry, repo="llm_org/other-repo")
        )
        self.assertTrue(
            orch_scope.epic_matches_scope(
                self.entry, epic_id="gm-s5a", repo="llm_org/pi-beads-harness"
            )
        )
        self.assertFalse(
            orch_scope.epic_matches_scope(
                self.entry, epic_id="gm-s5a", repo="llm_org/other-repo"
            )
        )

    def test_invalid_or_missing_entry_and_missing_repo(self) -> None:
        self.assertFalse(orch_scope.epic_matches_scope(None))
        self.assertFalse(orch_scope.epic_matches_scope({}))
        no_repo_entry = {"epic_id": "gm-s5a", "repo": ""}
        self.assertTrue(orch_scope.epic_matches_scope(no_repo_entry, epic_id="gm-s5a"))
        self.assertFalse(
            orch_scope.epic_matches_scope(
                no_repo_entry, repo="llm_org/pi-beads-harness"
            )
        )


def _bd_item(
    iid: str,
    *,
    repo: str = "llm_org/pi-beads-harness",
    issue_type: str = "task",
    priority: int = 2,
    status: str = "open",
    labels: list[str] | None = None,
    parent: str | None = None,
) -> dict[str, object]:
    item: dict[str, object] = {
        "id": iid,
        "title": f"Title {iid}",
        "status": status,
        "issue_type": issue_type,
        "priority": priority,
        "labels": list(labels or []),
        "description": f"Repo: {repo}\n\nGoal: {iid}",
    }
    if parent is not None:
        item["parent"] = parent
    return item


class ScopedCmdNextTest(unittest.TestCase):
    def test_scoped_next_selects_in_scope_and_skips_higher_priority_other(self) -> None:
        fake = FakeBdState([
            _bd_item(
                "gm-other.b.1",
                repo="llm_org/other-repo",
                issue_type="bug",
                priority=0,
            ),
            _bd_item(
                "gm-s5a.i.1",
                repo="llm_org/other-repo",
                parent="gm-s5a",
                priority=1,
            ),
            _bd_item(
                "gm-s5a.i.2",
                repo="llm_org/pi-beads-harness",
                parent="gm-s5a",
                priority=2,
            ),
            _bd_item(
                "gm-s5a.c.1",
                repo="llm_org/pi-beads-harness",
                issue_type="chore",
                priority=3,
            ),
        ])
        out_epic = run_next(fake, ["--epic", "gm-s5a"])
        self.assertEqual(out_epic["action"], "build")
        self.assertEqual(out_epic["bead_id"], "gm-s5a.i.1")

        out_repo = run_next(fake, ["--repo", "LLM_ORG/pi-beads-harness.git/"])
        self.assertEqual(out_repo["action"], "build")
        self.assertEqual(out_repo["bead_id"], "gm-s5a.i.2")

        out_both = run_next(
            fake, ["--epic", "gm-s5a", "--repo", "llm_org/pi-beads-harness"]
        )
        self.assertEqual(out_both["action"], "build")
        self.assertEqual(out_both["bead_id"], "gm-s5a.i.2")

    def test_scoped_next_filters_reviews_and_chores(self) -> None:
        fake = FakeBdState([
            _bd_item(
                "gm-other.i.1",
                repo="llm_org/other-repo",
                priority=0,
                labels=["needs-review"],
            ),
            _bd_item(
                "gm-s5a.i.3",
                repo="llm_org/pi-beads-harness",
                parent="gm-s5a",
                priority=2,
                labels=["needs-review"],
            ),
            _bd_item(
                "gm-other.c.1",
                repo="llm_org/other-repo",
                issue_type="chore",
                priority=0,
            ),
            _bd_item(
                "gm-s5a.c.2",
                repo="llm_org/pi-beads-harness",
                issue_type="chore",
                priority=3,
            ),
        ])
        out_rev = run_next(fake, ["--epic", "gm-s5a"])
        self.assertEqual(out_rev["action"], "review")
        self.assertEqual(out_rev["bead_id"], "gm-s5a.i.3")

        # Close in-scope review; fall through to in-scope chore,
        # ignoring other-repo chore
        fake.issues["gm-s5a.i.3"]["status"] = "closed"
        out_chore = run_next(fake, ["--repo", "llm_org/pi-beads-harness"])
        self.assertEqual(out_chore["action"], "build")
        self.assertEqual(out_chore["queue"], "chore")
        self.assertEqual(out_chore["bead_id"], "gm-s5a.c.2")

    def test_unrelated_orphan_bypassed_while_in_scope_orphan_stops(self) -> None:
        fake = FakeBdState([
            _bd_item("gm-other.i.1", repo="llm_org/other-repo", labels=["in-progress"]),
            _bd_item("gm-s5a.i.2", repo="llm_org/pi-beads-harness", parent="gm-s5a"),
        ])
        # Unrelated orphan is ignored when scoped to gm-s5a or pi-beads-harness
        out_epic = run_next(fake, ["--epic", "gm-s5a"])
        self.assertEqual(out_epic["action"], "build")
        self.assertEqual(out_epic["bead_id"], "gm-s5a.i.2")

        out_repo = run_next(fake, ["--repo", "llm_org/pi-beads-harness"])
        self.assertEqual(out_repo["action"], "build")
        self.assertEqual(out_repo["bead_id"], "gm-s5a.i.2")

        # In-scope orphan MUST stop
        out_stop = run_next(fake, ["--epic", "gm-other"])
        self.assertEqual(out_stop["action"], "stop")
        self.assertEqual(out_stop["reason"], "orphaned_in_progress")
        self.assertEqual(out_stop["bead_id"], "gm-other.i.1")

    def test_scoped_hygiene_dispatch_and_non_matching_drains(self) -> None:
        fake = FakeBdState([
            _bd_item(
                "gm-other",
                repo="llm_org/other-repo",
                issue_type="epic",
                priority=1,
            ),
            _bd_item("gm-other.i.1", repo="llm_org/other-repo", status="closed"),
            _bd_item(
                "gm-s5a",
                repo="llm_org/pi-beads-harness",
                issue_type="epic",
                priority=2,
            ),
            _bd_item("gm-s5a.i.1", repo="llm_org/pi-beads-harness", status="closed"),
        ])
        out_epic = run_next(fake, ["--epic", "gm-s5a"])
        self.assertEqual(out_epic["action"], "hygiene")
        self.assertEqual(out_epic["bead_id"], "gm-s5a")

        out_repo = run_next(fake, ["--repo", "llm_org/pi-beads-harness"])
        self.assertEqual(out_repo["action"], "hygiene")
        self.assertEqual(out_repo["bead_id"], "gm-s5a")

        out_miss = run_next(fake, ["--epic", "gm-nonexistent"])
        self.assertEqual(out_miss["action"], "stop")
        self.assertEqual(out_miss["reason"], "queue_drained")

    def test_scoped_queue_drained_when_only_out_of_scope_beads_exist(self) -> None:
        fake = FakeBdState([
            _bd_item(
                "gm-other.b.1",
                repo="llm_org/other-repo",
                issue_type="bug",
                priority=0,
            ),
            _bd_item(
                "gm-other.i.1",
                repo="llm_org/other-repo",
                labels=["needs-review"],
            ),
            _bd_item("gm-other.i.2", repo="llm_org/other-repo", issue_type="task"),
            _bd_item("gm-other.c.1", repo="llm_org/other-repo", issue_type="chore"),
        ])
        out_epic = run_next(fake, ["--epic", "gm-s5a"])
        self.assertEqual(out_epic["action"], "stop")
        self.assertEqual(out_epic["reason"], "queue_drained")

        out_repo = run_next(fake, ["--repo", "llm_org/pi-beads-harness"])
        self.assertEqual(out_repo["action"], "stop")
        self.assertEqual(out_repo["reason"], "queue_drained")


def _validate_run_loop_prompt(text: str) -> list[str]:
    """Return contract violation messages for pi-agent/prompts/run-loop.md."""
    errors: list[str] = []
    lines = text.splitlines()
    hint_line = next((ln for ln in lines if ln.startswith("argument-hint:")), "")
    if "max-cycles=10" not in hint_line:
        errors.append(
            "argument-hint missing backwards-compatible max-cycles=10 default"
        )
    if "[--epic <epic-id>]" not in hint_line:
        errors.append("argument-hint missing optional [--epic <epic-id>]")
    if "[--repo <owner/repo>]" not in hint_line:
        errors.append("argument-hint missing optional [--repo <owner/repo>]")

    step1_idx = text.find("1. **Deterministic pre-flight")
    step2_idx = text.find("2. **Build phase")
    step1_block = (
        text[step1_idx:step2_idx] if step1_idx != -1 and step2_idx != -1 else ""
    )
    if "bead-orch next" not in step1_block:
        errors.append("Step 1 missing bead-orch next invocation")
    if "--epic" not in step1_block or "--repo" not in step1_block:
        errors.append("Step 1 missing --epic / --repo forwarding to bead-orch next")
    return errors


class RunLoopPromptContractTest(unittest.TestCase):
    def test_run_loop_prompt_documents_and_forwards_scope_flags(self) -> None:
        prompt_path = ROOT / "pi-agent" / "prompts" / "run-loop.md"
        text = prompt_path.read_text(encoding="utf-8")
        self.assertEqual(_validate_run_loop_prompt(text), [])
        self.assertIn("**Hard orchestrator rules (non-negotiable):**", text)
        self.assertIn("**Circuit-breaker:**", text)

    def test_prompt_contract_detects_missing_scope_flags_or_default(self) -> None:
        missing_flags = (
            '---\nargument-hint: "[max-cycles=10]"\n---\n'
            "1. **Deterministic pre-flight & next action:**\n"
            "   - Run `bead-orch next`.\n"
            "2. **Build phase:**\n"
        )
        errors = _validate_run_loop_prompt(missing_flags)
        self.assertTrue(any("--epic" in err for err in errors))
        self.assertTrue(any("--repo" in err for err in errors))

        missing_default = (
            '---\nargument-hint: "[--epic <epic-id>] [--repo <owner/repo>]"\n---\n'
            "1. **Deterministic pre-flight & next action:**\n"
            "   - Run `bead-orch next --epic <id> --repo <owner/repo>`.\n"
            "2. **Build phase:**\n"
        )
        errors_default = _validate_run_loop_prompt(missing_default)
        self.assertTrue(any("max-cycles=10" in err for err in errors_default))

    def test_next_repo_scope_forwards_to_sync_and_honors_no_sync(self) -> None:
        issue = {
            "id": "gm-1.i.1", "title": "Scoped task", "status": "open",
            "issue_type": "task", "labels": [], "priority": 2,
            "description": "Repo: org/target",
        }
        fake = FakeBdState([issue])
        with mock.patch("shutil.which", return_value="/usr/local/bin/forgejo-sync"):
            res = run_next(fake, ["--repo", "org/target"])
        self.assertEqual(res["action"], "build")
        self.assertEqual(
            fake.calls[0], ["forgejo-sync", "sync", "--repo", "org/target"]
        )

        fake_no = FakeBdState([issue])
        with mock.patch("shutil.which", return_value="/usr/local/bin/forgejo-sync"):
            res_no = run_next(fake_no, ["--repo", "org/target", "--no-sync"])
        self.assertEqual(res_no["action"], "build")
        self.assertFalse(any(c[0] == "forgejo-sync" for c in fake_no.calls))


if __name__ == "__main__":
    unittest.main()
