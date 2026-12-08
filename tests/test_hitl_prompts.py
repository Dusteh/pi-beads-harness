"""Tests for HITL prompt templates and planner/plan-loop HITL contracts."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
HITL_PROMPT_PATH = REPO_ROOT / "pi-agent" / "prompts" / "hitl.md"
PLANNER_AGENT_PATH = REPO_ROOT / "pi-agent" / "agents" / "planner.md"
PLAN_LOOP_PROMPT_PATH = REPO_ROOT / "pi-agent" / "prompts" / "plan-loop.md"

EXPECTED_ARGUMENT_HINT = "<bead-id> <pass|fail|retry|review|decompose> [notes]"
EXPECTED_CLI_INVOCATION = 'bead-hitl "$2" "$1" -- ${@:3}'
FORBIDDEN_THIRD_ARG_RE = re.compile(r"\$\{3(?:[^}]*)\}|\$3(?![0-9A-Za-z_])")
QUOTING_GUIDANCE_RE = re.compile(r"(quot|escap)", re.IGNORECASE)

ACCEPTANCE_CRITERIA_RE = re.compile(r"acceptance\s+criteria", re.IGNORECASE)
NOT_FINAL_WORK_INSTRUCTIONS_RE = re.compile(
    r"not\s+final\s+human\s+work\s+instructions", re.IGNORECASE
)
EXPECTED_FIXTURE_RE = re.compile(r"expected-output\s+fixture", re.IGNORECASE)
REVIEWER_COMMENT_RE = re.compile(r"ticket\s+comment", re.IGNORECASE)
STEP_BY_STEP_HITL_WORK_RE = re.compile(
    r"step-by-step\s+HITL\s+work\s+instructions", re.IGNORECASE
)
LEGACY_MANUAL_TEST_STEPS_RE = re.compile(
    r"Manual test \(HITL\):[^\n]*step-by-step instructions", re.IGNORECASE
)


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Parse leading YAML-like frontmatter delimited by '---' lines."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("Missing opening '---' frontmatter delimiter")

    end_index: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_index = idx
            break

    if end_index is None:
        raise ValueError("Missing closing '---' frontmatter delimiter")

    meta: dict[str, str] = {}
    for line in lines[1:end_index]:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if ":" not in stripped:
            raise ValueError(f"Malformed frontmatter line: {line!r}")
        key, raw_val = stripped.split(":", 1)
        val = raw_val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        meta[key.strip()] = val

    body = "\n".join(lines[end_index + 1 :])
    return meta, body


def validate_hitl_prompt(text: str) -> tuple[dict[str, str], str]:
    """Validate hitl.md frontmatter, argument-hint, ${@:3} usage, and bead-hitl CLI."""
    meta, body = parse_frontmatter(text)

    if not meta.get("description"):
        raise ValueError("Prompt frontmatter missing non-empty 'description'")

    if meta.get("argument-hint") != EXPECTED_ARGUMENT_HINT:
        raise ValueError(
            f"Expected argument-hint {EXPECTED_ARGUMENT_HINT!r}, "
            f"got {meta.get('argument-hint')!r}"
        )

    if FORBIDDEN_THIRD_ARG_RE.search(body):
        raise ValueError(
            "Prompt body must not use ${3:-} or bare $3; use ${@:3} instead"
        )

    if "${@:3}" not in body:
        raise ValueError("Prompt body missing '${@:3}' for multi-word trailing notes")

    if EXPECTED_CLI_INVOCATION not in body:
        raise ValueError(
            f"Prompt body missing expected CLI invocation: {EXPECTED_CLI_INVOCATION!r}"
        )

    if not QUOTING_GUIDANCE_RE.search(body):
        raise ValueError(
            "Prompt body missing safe shell quoting/escaping guidance for notes"
        )

    return meta, body


def validate_planner_hitl_contract(text: str) -> tuple[dict[str, str], str]:
    """Validate planner.md / plan-loop.md HITL acceptance vs work-instruction separation."""
    meta, body = parse_frontmatter(text)

    if not meta.get("description"):
        raise ValueError("Frontmatter missing non-empty 'description'")

    if LEGACY_MANUAL_TEST_STEPS_RE.search(body):
        raise ValueError(
            "Manual test (HITL) field must not instruct planner to author "
            "step-by-step instructions"
        )

    if not ACCEPTANCE_CRITERIA_RE.search(body):
        raise ValueError(
            "Missing guidance that ticket descriptions specify HITL acceptance criteria"
        )

    if not NOT_FINAL_WORK_INSTRUCTIONS_RE.search(body):
        raise ValueError(
            "Missing explicit rule that ticket descriptions are not final human "
            "work instructions"
        )

    if not EXPECTED_FIXTURE_RE.search(body) or "--actual-cmd" not in body:
        raise ValueError(
            "Missing expected-output fixture / --actual-cmd expectations in HITL rules"
        )

    if "Reviewer prep:" not in body:
        raise ValueError("Missing 'Reviewer prep:' requirement for side-effecting prep")

    if "bead-review hitl --steps" not in body:
        raise ValueError(
            "Missing explicit requirement that reviewer posts instructions via "
            "'bead-review hitl --steps'"
        )

    if not STEP_BY_STEP_HITL_WORK_RE.search(body) or not REVIEWER_COMMENT_RE.search(
        body
    ):
        raise ValueError(
            "Missing explicit statement that reviewer authors and posts step-by-step "
            "HITL work instructions as a ticket comment"
        )

    if "needs-hitl" not in body:
        raise ValueError(
            "Missing 'needs-hitl' transition context for reviewer-posted HITL instructions"
        )

    return meta, body


class TestHitlPromptValidationEdgeCases(unittest.TestCase):
    """Negative / edge-case tests for hitl.md validation."""

    def test_missing_frontmatter_raises(self) -> None:
        with self.assertRaises(ValueError):
            validate_hitl_prompt("no frontmatter\n")

    def test_wrong_argument_hint_raises(self) -> None:
        sample = (
            '---\n'
            'description: "HITL decision"\n'
            'argument-hint: "<bead-id> <pass|fail>"\n'
            '---\n'
            f'Run `{EXPECTED_CLI_INVOCATION}` and shell-quote notes.\n'
        )
        with self.assertRaises(ValueError):
            validate_hitl_prompt(sample)

    def test_legacy_dollar_3_default_syntax_raises(self) -> None:
        sample = (
            '---\n'
            'description: "HITL decision"\n'
            f'argument-hint: "{EXPECTED_ARGUMENT_HINT}"\n'
            '---\n'
            'Run `bead-hitl "$2" "$1" -- "${3:-}"` and shell-quote notes.\n'
        )
        with self.assertRaises(ValueError):
            validate_hitl_prompt(sample)

    def test_bare_dollar_3_raises(self) -> None:
        sample = (
            '---\n'
            'description: "HITL decision"\n'
            f'argument-hint: "{EXPECTED_ARGUMENT_HINT}"\n'
            '---\n'
            'Run `bead-hitl "$2" "$1" -- $3` and shell-quote notes.\n'
        )
        with self.assertRaises(ValueError):
            validate_hitl_prompt(sample)

    def test_missing_quoting_guidance_raises(self) -> None:
        sample = (
            '---\n'
            'description: "HITL decision"\n'
            f'argument-hint: "{EXPECTED_ARGUMENT_HINT}"\n'
            '---\n'
            f'Run `{EXPECTED_CLI_INVOCATION}`.\n'
        )
        with self.assertRaises(ValueError):
            validate_hitl_prompt(sample)


class TestHitlPromptTemplate(unittest.TestCase):
    """Validate the actual pi-agent/prompts/hitl.md template."""

    def test_hitl_prompt_passes_validation(self) -> None:
        self.assertTrue(
            HITL_PROMPT_PATH.is_file(), f"Missing prompt file: {HITL_PROMPT_PATH}"
        )
        text = HITL_PROMPT_PATH.read_text(encoding="utf-8")

        meta, body = validate_hitl_prompt(text)
        self.assertIn("bead-hitl", meta["description"])
        for action in ("pass", "fail", "retry", "review", "decompose"):
            self.assertIn(action, body)
        self.assertNotIn("${3:-}", body)
        self.assertIn("${@:3}", body)
        self.assertIn(EXPECTED_CLI_INVOCATION, body)


class TestPlannerHitlContractEdgeCases(unittest.TestCase):
    """Negative / edge-case tests for planner/plan-loop HITL contract validation."""

    VALID_SAMPLE = (
        "---\n"
        'description: "Planner HITL contract"\n'
        "---\n"
        "Ticket descriptions specify concise HITL acceptance criteria, "
        "expected-output fixture / `--actual-cmd` expectations, and any "
        "side-effecting `Reviewer prep:` items—not final human work instructions.\n"
        "Actionable step-by-step HITL work instructions MUST be authored and "
        "posted as a ticket comment by `reviewer` via `bead-review hitl --steps` "
        "when transitioning to `needs-hitl`.\n"
    )

    def test_valid_sample_passes(self) -> None:
        meta, _ = validate_planner_hitl_contract(self.VALID_SAMPLE)
        self.assertEqual(meta["description"], "Planner HITL contract")

    def test_missing_not_final_work_instructions_raises(self) -> None:
        sample = self.VALID_SAMPLE.replace("not final human work instructions", "")
        with self.assertRaises(ValueError):
            validate_planner_hitl_contract(sample)

    def test_missing_actual_cmd_raises(self) -> None:
        sample = self.VALID_SAMPLE.replace("--actual-cmd", "")
        with self.assertRaises(ValueError):
            validate_planner_hitl_contract(sample)

    def test_missing_reviewer_prep_raises(self) -> None:
        sample = self.VALID_SAMPLE.replace("Reviewer prep:", "")
        with self.assertRaises(ValueError):
            validate_planner_hitl_contract(sample)

    def test_missing_bead_review_hitl_steps_raises(self) -> None:
        sample = self.VALID_SAMPLE.replace("bead-review hitl --steps", "")
        with self.assertRaises(ValueError):
            validate_planner_hitl_contract(sample)

    def test_missing_needs_hitl_raises(self) -> None:
        sample = self.VALID_SAMPLE.replace("needs-hitl", "")
        with self.assertRaises(ValueError):
            validate_planner_hitl_contract(sample)

    def test_legacy_manual_test_step_by_step_instructions_raises(self) -> None:
        sample = (
            self.VALID_SAMPLE
            + "- `Manual test (HITL):` `<none, or exact step-by-step instructions>`\n"
        )
        with self.assertRaises(ValueError):
            validate_planner_hitl_contract(sample)


class TestPlannerHitlContract(unittest.TestCase):
    """Validate pi-agent/agents/planner.md and pi-agent/prompts/plan-loop.md."""

    def test_planner_agent_enforces_hitl_separation(self) -> None:
        self.assertTrue(
            PLANNER_AGENT_PATH.is_file(), f"Missing agent file: {PLANNER_AGENT_PATH}"
        )
        text = PLANNER_AGENT_PATH.read_text(encoding="utf-8")
        validate_planner_hitl_contract(text)

    def test_plan_loop_prompt_enforces_hitl_separation(self) -> None:
        self.assertTrue(
            PLAN_LOOP_PROMPT_PATH.is_file(),
            f"Missing prompt file: {PLAN_LOOP_PROMPT_PATH}",
        )
        text = PLAN_LOOP_PROMPT_PATH.read_text(encoding="utf-8")
        validate_planner_hitl_contract(text)


if __name__ == "__main__":
    unittest.main()
