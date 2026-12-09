"""Contract tests for ruff CLI & Target-file Verify: guardrails in agent prompts."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
HYGIENE_AGENT_PATH = REPO_ROOT / "pi-agent" / "agents" / "hygiene.md"
PLANNER_AGENT_PATH = REPO_ROOT / "pi-agent" / "agents" / "planner.md"

REQUIRED_RUFF_CONFIG_FLAG = '--config "lint.mccabe.max-complexity=15"'
FORBID_MAX_COMPLEXITY_RE = re.compile(
    r"(?:never|do\s+not|avoid|forbidden)[^\n]*--max-complexity",
    re.IGNORECASE,
)
COPY_BEAD_QUALITY_RUFF_RE = re.compile(
    r"copy[^\n]*exact[^\n]*ruff[^\n]*bead-quality"
    r"|bead-quality[^\n]*exact[^\n]*ruff",
    re.IGNORECASE,
)
SCOPE_TO_TARGET_FILES_RE = re.compile(
    r"(?:scope|scoping|strictly\s+to)[^\n]*`?Target files`?",
    re.IGNORECASE,
)
FORBID_WHOLE_DIRS_RE = re.compile(
    r"(?:never|do\s+not)[^\n]*whole\s+director(?:y|ies)",
    re.IGNORECASE,
)
FORBID_FENCED_VERIFY_RE = re.compile(
    r"(?:never|do\s+not|avoid|forbidden)[^\n]*(?:markdown\s+)?fenced\s+code\s+blocks?",
    re.IGNORECASE,
)


def validate_verify_prompt_guardrails(text: str, *, prompt_name: str) -> None:
    """Validate ruff CLI syntax, bead-quality copy rule, and Target-file scoping."""
    if REQUIRED_RUFF_CONFIG_FLAG not in text:
        raise ValueError(
            f"{prompt_name}: missing required ruff complexity flag "
            f"{REQUIRED_RUFF_CONFIG_FLAG!r}"
        )

    if not FORBID_MAX_COMPLEXITY_RE.search(text):
        raise ValueError(
            f"{prompt_name}: missing explicit prohibition against '--max-complexity'"
        )

    if not COPY_BEAD_QUALITY_RUFF_RE.search(text):
        raise ValueError(
            f"{prompt_name}: missing instruction to copy the exact ruff command "
            "printed by bead-quality"
        )

    if not SCOPE_TO_TARGET_FILES_RE.search(text):
        raise ValueError(
            f"{prompt_name}: missing rule scoping Verify: linters strictly to "
            "Target files"
        )

    if not FORBID_WHOLE_DIRS_RE.search(text):
        raise ValueError(
            f"{prompt_name}: missing prohibition against linting whole directories"
        )

    if not FORBID_FENCED_VERIFY_RE.search(text):
        raise ValueError(
            f"{prompt_name}: missing prohibition against Markdown fenced code blocks "
            "in Verify:"
        )


class TestVerifyPromptGuardrailValidator(unittest.TestCase):
    """Negative and edge-case tests for validate_verify_prompt_guardrails."""

    VALID_SAMPLE = (
        'For Python complexity checks in `Verify:`, copy the exact `ruff` command '
        'printed by `bead-quality` using `--config "lint.mccabe.max-complexity=15"` '
        "(never `--max-complexity`). Scope `ruff`/`lizard`/linters strictly to "
        "`Target files` (never whole directories). Write `Verify:` as a plain shell "
        "command (never wrapped in Markdown fenced code blocks)."
    )

    def test_valid_sample_passes(self) -> None:
        validate_verify_prompt_guardrails(self.VALID_SAMPLE, prompt_name="sample.md")

    def test_missing_lint_mccabe_config_flag_fails(self) -> None:
        bad = self.VALID_SAMPLE.replace(REQUIRED_RUFF_CONFIG_FLAG, "--select C901")
        with self.assertRaisesRegex(ValueError, "lint.mccabe.max-complexity=15"):
            validate_verify_prompt_guardrails(bad, prompt_name="sample.md")

    def test_missing_max_complexity_prohibition_fails(self) -> None:
        bad = self.VALID_SAMPLE.replace("(never `--max-complexity`)", "")
        with self.assertRaisesRegex(ValueError, "--max-complexity"):
            validate_verify_prompt_guardrails(bad, prompt_name="sample.md")

    def test_missing_bead_quality_copy_rule_fails(self) -> None:
        bad = self.VALID_SAMPLE.replace(
            "copy the exact `ruff` command printed by `bead-quality`",
            "run `ruff`",
        )
        with self.assertRaisesRegex(ValueError, "bead-quality"):
            validate_verify_prompt_guardrails(bad, prompt_name="sample.md")

    def test_missing_target_file_scoping_rule_fails(self) -> None:
        bad = self.VALID_SAMPLE.replace(
            "Scope `ruff`/`lizard`/linters strictly to `Target files`",
            "Run linters on the repo",
        )
        with self.assertRaisesRegex(ValueError, "Target files"):
            validate_verify_prompt_guardrails(bad, prompt_name="sample.md")

    def test_missing_whole_directory_prohibition_fails(self) -> None:
        bad = self.VALID_SAMPLE.replace("(never whole directories)", "")
        with self.assertRaisesRegex(ValueError, "whole directories"):
            validate_verify_prompt_guardrails(bad, prompt_name="sample.md")

    def test_missing_fenced_code_block_prohibition_fails(self) -> None:
        bad = self.VALID_SAMPLE.replace(
            "(never wrapped in Markdown fenced code blocks)", ""
        )
        with self.assertRaisesRegex(ValueError, "fenced code blocks"):
            validate_verify_prompt_guardrails(bad, prompt_name="sample.md")


class TestAgentPromptVerifyGuardrails(unittest.TestCase):
    """Contract tests verifying hygiene.md and planner.md enforce Verify: guardrails."""

    def test_hygiene_prompt_contains_verify_guardrails(self) -> None:
        self.assertTrue(
            HYGIENE_AGENT_PATH.is_file(),
            f"Missing agent prompt: {HYGIENE_AGENT_PATH}",
        )
        text = HYGIENE_AGENT_PATH.read_text(encoding="utf-8")
        validate_verify_prompt_guardrails(text, prompt_name="hygiene.md")

    def test_planner_prompt_contains_verify_guardrails(self) -> None:
        self.assertTrue(
            PLANNER_AGENT_PATH.is_file(),
            f"Missing agent prompt: {PLANNER_AGENT_PATH}",
        )
        text = PLANNER_AGENT_PATH.read_text(encoding="utf-8")
        validate_verify_prompt_guardrails(text, prompt_name="planner.md")


if __name__ == "__main__":
    unittest.main()
