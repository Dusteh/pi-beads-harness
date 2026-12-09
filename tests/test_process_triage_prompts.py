"""Prompt-contract tests for P0 process auto-triage and no-manual-process-fix rules."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
RUN_LOOP_PROMPT_PATH = REPO_ROOT / "pi-agent" / "prompts" / "run-loop.md"
BUILDER_AGENT_PATH = REPO_ROOT / "pi-agent" / "agents" / "builder.md"

REQUIRED_RUN_LOOP_FIELDS: tuple[str, ...] = (
    "filed_ticket_id",
    "filed_ticket_repo",
    "auto_blocked_bead",
)

NO_MANUAL_PROCESS_FIX_RE = re.compile(
    r"(?:never|do\s+not)[^\n]*(?:ask|instruct|tell)[^\n]*(?:human|user)"
    r"[^\n]*manually\s+fix[^\n]*process",
    re.IGNORECASE,
)
NEEDS_PLAN_DIRECTION_RE = re.compile(
    r"(?:plan|approve)[^\n]*`?needs-plan`?|only\s+direct[^\n]*`?needs-plan`?",
    re.IGNORECASE,
)
FORBIDDEN_ASK_MANUAL_FIX_RE = re.compile(
    r"(?<!never\s)(?<!do not\s)(?<!rather than\s)"
    r"\b(?:ask|tell|instruct)\s+the\s+(?:human|user)\s+to\s+"
    r"(?:manually\s+fix|hand-edit)\s+(?:the\s+)?(?:bead|process|verify)",
    re.IGNORECASE,
)

BUILDER_STRUCTURED_BLOCKED_RE = re.compile(
    r"BLOCKED:[^\n]*(?:category|<category>)[^\n]*(?:command|error)",
    re.IGNORECASE,
)
BUILDER_TRIAGE_RE = re.compile(
    r"(?:deterministic\s+triage|auto-triage|process\s+triage)",
    re.IGNORECASE,
)
BUILDER_NO_HAND_EDIT_RE = re.compile(
    r"(?:never|do\s+not|rather\s+than)[^\n]*(?:ask|tell|instruct)[^\n]*"
    r"(?:user|human)[^\n]*hand-edit[^\n]*bead\s+description",
    re.IGNORECASE,
)
REQUIRED_BUILDER_CATEGORIES: tuple[str, ...] = (
    "missing_tooling",
    "invalid_verify_flags",
    "verify_preflight",
    "harness_cli_error",
)


def validate_run_loop_triage_contract(text: str) -> None:
    """Validate that run-loop.md enforces P0 auto-triage reporting and no-manual-fix."""
    missing_fields = [field for field in REQUIRED_RUN_LOOP_FIELDS if field not in text]
    if missing_fields:
        joined = ", ".join(missing_fields)
        raise ValueError(
            f"run-loop.md missing auto-triage report fields: {joined}"
        )

    if not NO_MANUAL_PROCESS_FIX_RE.search(text):
        raise ValueError(
            "run-loop.md must forbid asking the human to manually fix a "
            "process-created issue"
        )

    if not NEEDS_PLAN_DIRECTION_RE.search(text):
        raise ValueError(
            "run-loop.md must direct the human only to plan/approve filed P0 tickets "
            "labeled needs-plan"
        )

    if FORBIDDEN_ASK_MANUAL_FIX_RE.search(text):
        raise ValueError(
            "run-loop.md must not instruct asking the human to manually fix/hand-edit "
            "process or bead issues"
        )


def validate_builder_triage_contract(text: str) -> None:
    """Validate that builder.md enforces structured BLOCKED diagnostics for triage."""
    if not BUILDER_STRUCTURED_BLOCKED_RE.search(text):
        raise ValueError(
            "builder.md must specify a structured BLOCKED diagnostic format with "
            "category and exact command/error"
        )

    if not BUILDER_TRIAGE_RE.search(text):
        raise ValueError(
            "builder.md must state that structured BLOCKED diagnostics feed "
            "deterministic triage"
        )

    missing_categories = [
        cat for cat in REQUIRED_BUILDER_CATEGORIES if cat not in text
    ]
    if missing_categories:
        raise ValueError(
            "builder.md missing process-blocker categories: "
            + ", ".join(missing_categories)
        )

    if not BUILDER_NO_HAND_EDIT_RE.search(text):
        raise ValueError(
            "builder.md must forbid asking the user to hand-edit bead descriptions"
        )

    if FORBIDDEN_ASK_MANUAL_FIX_RE.search(text):
        raise ValueError(
            "builder.md must not instruct asking the user to manually fix/hand-edit "
            "bead or process issues"
        )


class TestRunLoopProcessTriageContract(unittest.TestCase):
    """Contract checks for pi-agent/prompts/run-loop.md."""

    def test_actual_run_loop_prompt_enforces_triage_contract(self) -> None:
        text = RUN_LOOP_PROMPT_PATH.read_text(encoding="utf-8")
        validate_run_loop_triage_contract(text)

    def test_rejects_missing_triage_fields(self) -> None:
        sample = (
            "On blocked/protocol_violation stops, report filed_ticket_id. "
            "NEVER ask the human to manually fix a process-created issue; "
            "only direct them to plan/approve the filed P0 ticket if labeled "
            "`needs-plan`."
        )
        with self.assertRaisesRegex(ValueError, "filed_ticket_repo"):
            validate_run_loop_triage_contract(sample)

    def test_rejects_missing_no_manual_fix_rule(self) -> None:
        sample = (
            "Report filed_ticket_id, filed_ticket_repo, auto_blocked_bead. "
            "Only direct them to plan/approve the filed P0 ticket if labeled "
            "`needs-plan`."
        )
        with self.assertRaisesRegex(ValueError, "manually fix"):
            validate_run_loop_triage_contract(sample)

    def test_rejects_missing_needs_plan_guidance(self) -> None:
        sample = (
            "Report filed_ticket_id, filed_ticket_repo, auto_blocked_bead. "
            "NEVER ask the human to manually fix a process-created issue."
        )
        with self.assertRaisesRegex(ValueError, "needs-plan"):
            validate_run_loop_triage_contract(sample)


class TestBuilderProcessTriageContract(unittest.TestCase):
    """Contract checks for pi-agent/agents/builder.md."""

    def test_actual_builder_prompt_enforces_triage_contract(self) -> None:
        text = BUILDER_AGENT_PATH.read_text(encoding="utf-8")
        validate_builder_triage_contract(text)

    def test_rejects_missing_structured_blocked_format(self) -> None:
        sample = (
            "Record diagnostic for deterministic triage covering missing_tooling, "
            "invalid_verify_flags, verify_preflight, harness_cli_error "
            "rather than asking the user to hand-edit bead descriptions."
        )
        with self.assertRaisesRegex(ValueError, "structured BLOCKED"):
            validate_builder_triage_contract(sample)

    def test_rejects_missing_categories(self) -> None:
        sample = (
            'Run `bd comment <id> "BLOCKED: <category> — <exact command>: <error>"` '
            "for deterministic triage (missing_tooling) rather than asking the user "
            "to hand-edit bead descriptions."
        )
        with self.assertRaisesRegex(ValueError, "invalid_verify_flags"):
            validate_builder_triage_contract(sample)

    def test_rejects_missing_no_hand_edit_rule(self) -> None:
        sample = (
            'Run `bd comment <id> "BLOCKED: <category> — <exact command>: <error>"` '
            "for deterministic triage (missing_tooling, invalid_verify_flags, "
            "verify_preflight, harness_cli_error)."
        )
        with self.assertRaisesRegex(ValueError, "hand-edit bead descriptions"):
            validate_builder_triage_contract(sample)

    def test_rejects_imperative_manual_fix_instruction(self) -> None:
        sample = (
            'Run `bd comment <id> "BLOCKED: <category> — <exact command>: <error>"` '
            "for deterministic triage (missing_tooling, invalid_verify_flags, "
            "verify_preflight, harness_cli_error) rather than asking the user to "
            "hand-edit bead descriptions. Otherwise ask the user to hand-edit bead "
            "descriptions."
        )
        with self.assertRaisesRegex(ValueError, "must not instruct"):
            validate_builder_triage_contract(sample)


if __name__ == "__main__":
    unittest.main()
