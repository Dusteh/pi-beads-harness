"""Tests for in-game HITL explicit-invocation guardrails in agent/prompt files."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
AGENTS_MD_PATH = REPO_ROOT / "pi-agent" / "AGENTS.md"
PLANNER_AGENT_PATH = REPO_ROOT / "pi-agent" / "agents" / "planner.md"
BUILDER_AGENT_PATH = REPO_ROOT / "pi-agent" / "agents" / "builder.md"
REVIEWER_AGENT_PATH = REPO_ROOT / "pi-agent" / "agents" / "reviewer.md"
REVIEW_BEAD_PROMPT_PATH = REPO_ROOT / "pi-agent" / "prompts" / "review-bead.md"
PLAN_LOOP_PROMPT_PATH = REPO_ROOT / "pi-agent" / "prompts" / "plan-loop.md"
PLAN_BEADS_PROMPT_PATH = REPO_ROOT / "pi-agent" / "prompts" / "plan-beads.md"

IN_GAME_RE = re.compile(r"\bin-game\b", re.IGNORECASE)
NO_WORLD_ENTRY_AUTORUN_RE = re.compile(
    r"(?:MUST\s+(?:NOT|never)\s+auto-(?:run|execute)|"
    r"FAIL[^\n]*runs?\s+automatically)\s+on\s+world\s+(?:entry|load)",
    re.IGNORECASE,
)
DEFAULT_EXECUTION_SPACE_RE = re.compile(
    r"default\s+execution\s+space", re.IGNORECASE
)
EXPLICIT_FUNCTION_CALL_RE = re.compile(
    r"explicit\s+function\s+call", re.IGNORECASE
)
IN_GAME_HITL_LABEL_RE = re.compile(
    r"In-game\s+HITL\s+explicit\s+invocation", re.IGNORECASE
)
EXPLICIT_INVOCATION_ENTRY_POINT_RE = re.compile(
    r"explicit\s+invocation\s+entry\s+point", re.IGNORECASE
)


def validate_in_game_hitl_explicit_invocation(
    text: str, *, require_planning_entry_point: bool = False
) -> None:
    """Validate that a prompt/policy forbids world-entry auto-run for in-game HITL."""
    if not IN_GAME_RE.search(text):
        raise ValueError("Missing 'in-game' HITL explicit-invocation scope")

    if not NO_WORLD_ENTRY_AUTORUN_RE.search(text):
        raise ValueError(
            "Missing prohibition against auto-running on world entry/load"
        )

    if not DEFAULT_EXECUTION_SPACE_RE.search(text):
        raise ValueError(
            "Missing prohibition against running in the default execution space"
        )

    if not EXPLICIT_FUNCTION_CALL_RE.search(text):
        raise ValueError(
            "Missing requirement to gate in-game HITL behind an explicit function call"
        )

    if require_planning_entry_point:
        if not IN_GAME_HITL_LABEL_RE.search(text):
            raise ValueError(
                "Missing 'In-game HITL explicit invocation' rule heading/label"
            )
        if not EXPLICIT_INVOCATION_ENTRY_POINT_RE.search(text):
            raise ValueError(
                "Missing requirement that Manual test (HITL) acceptance criteria "
                "specify the explicit invocation entry point"
            )


class TestInGameHitlExplicitInvocationEdgeCases(unittest.TestCase):
    """Negative / edge-case tests for in-game HITL explicit-invocation validation."""

    VALID_PLANNING_SAMPLE = (
        "**In-game HITL explicit invocation:** In-game HITL validation "
        "tests/harnesses MUST NOT auto-run on world entry or in the default "
        "execution space; they MUST only run when initiated by an explicit "
        "function call. For in-game HITL beads, `Manual test (HITL)` acceptance "
        "criteria MUST specify the explicit invocation entry point.\n"
    )

    def test_valid_planning_sample_passes(self) -> None:
        validate_in_game_hitl_explicit_invocation(
            self.VALID_PLANNING_SAMPLE, require_planning_entry_point=True
        )

    def test_missing_world_entry_prohibition_raises(self) -> None:
        sample = self.VALID_PLANNING_SAMPLE.replace("auto-run on world entry", "run")
        with self.assertRaises(ValueError):
            validate_in_game_hitl_explicit_invocation(sample)

    def test_missing_default_execution_space_raises(self) -> None:
        sample = self.VALID_PLANNING_SAMPLE.replace(
            "default execution space", "startup"
        )
        with self.assertRaises(ValueError):
            validate_in_game_hitl_explicit_invocation(sample)

    def test_missing_explicit_function_call_raises(self) -> None:
        sample = self.VALID_PLANNING_SAMPLE.replace("explicit function call", "command")
        with self.assertRaises(ValueError):
            validate_in_game_hitl_explicit_invocation(sample)

    def test_missing_planning_entry_point_raises_when_required(self) -> None:
        sample = self.VALID_PLANNING_SAMPLE.replace(
            "explicit invocation entry point", "steps"
        )
        with self.assertRaises(ValueError):
            validate_in_game_hitl_explicit_invocation(
                sample, require_planning_entry_point=True
            )


class TestInGameHitlExplicitInvocationPrompts(unittest.TestCase):
    """Ensure all agent/prompt policy files enforce no world-entry auto-run."""

    def test_all_policy_and_prompt_files_enforce_no_world_entry_autorun(self) -> None:
        targets: tuple[tuple[Path, bool], ...] = (
            (AGENTS_MD_PATH, False),
            (PLANNER_AGENT_PATH, True),
            (BUILDER_AGENT_PATH, False),
            (REVIEWER_AGENT_PATH, False),
            (REVIEW_BEAD_PROMPT_PATH, False),
            (PLAN_LOOP_PROMPT_PATH, True),
            (PLAN_BEADS_PROMPT_PATH, True),
        )
        for path, require_planning_entry_point in targets:
            with self.subTest(path=str(path.relative_to(REPO_ROOT))):
                self.assertTrue(path.is_file(), f"Missing file: {path}")
                text = path.read_text(encoding="utf-8")
                validate_in_game_hitl_explicit_invocation(
                    text, require_planning_entry_point=require_planning_entry_point
                )


if __name__ == "__main__":
    unittest.main()
