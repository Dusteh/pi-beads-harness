"""Tests for HITL prompt templates and planner/plan-loop HITL contracts."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
AGENTS_MD_PATH = REPO_ROOT / "pi-agent" / "AGENTS.md"
HITL_PROMPT_PATH = REPO_ROOT / "pi-agent" / "prompts" / "hitl.md"
PLANNER_AGENT_PATH = REPO_ROOT / "pi-agent" / "agents" / "planner.md"
BUILDER_AGENT_PATH = REPO_ROOT / "pi-agent" / "agents" / "builder.md"
REVIEWER_AGENT_PATH = REPO_ROOT / "pi-agent" / "agents" / "reviewer.md"
REVIEW_BEAD_PROMPT_PATH = REPO_ROOT / "pi-agent" / "prompts" / "review-bead.md"
PLAN_LOOP_PROMPT_PATH = REPO_ROOT / "pi-agent" / "prompts" / "plan-loop.md"
PLAN_BEADS_PROMPT_PATH = REPO_ROOT / "pi-agent" / "prompts" / "plan-beads.md"
RUN_LOOP_PROMPT_PATH = REPO_ROOT / "pi-agent" / "prompts" / "run-loop.md"
RUN_CYCLE_PROMPT_PATH = REPO_ROOT / "pi-agent" / "prompts" / "run-cycle.md"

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

UPCOMING_HITL_LABEL = "Upcoming (not yet ready for HITL — still in build/review queue)"
REVIEWER_POSTED_HITL_COMMENT_RE = re.compile(
    r"reviewer-posted\s+HITL\s+comment", re.IGNORECASE
)
ACTION_NEEDED_ONLY_RE = re.compile(
    r"ACTION NEEDED \(HITL\)[^\n]*\bONLY\b", re.IGNORECASE
)
NO_PREFILLED_STEPS_RE = re.compile(
    r"(?:without|never|do\s+not)[^\n]*pre-filled\s+steps", re.IGNORECASE
)
NO_SUGGEST_HITL_RE = re.compile(
    r"(?:without|never|do\s+not)[^\n]*suggesting\s+`?/hitl`?", re.IGNORECASE
)
LEGACY_COMBINED_HITL_LIST_RE = re.compile(
    r"list(?:ing)?\s+any\s+`needs_hitl`\s*(?:/|beads[^\n]*and\s+any)\s*`upcoming_hitl`",
    re.IGNORECASE,
)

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
    """Validate planner.md / plan-loop.md HITL acceptance vs work-instruction
    separation.
    """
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
            "Missing 'needs-hitl' transition context for reviewer-posted "
            "HITL instructions"
        )

    return meta, body


def validate_hitl_reporting_prompt(text: str) -> tuple[dict[str, str], str]:
    """Validate run-loop.md / run-cycle.md ACTION NEEDED (HITL) reporting rules."""
    meta, body = parse_frontmatter(text)

    if not meta.get("description"):
        raise ValueError("Frontmatter missing non-empty 'description'")

    if LEGACY_COMBINED_HITL_LIST_RE.search(body):
        raise ValueError(
            "Prompt must not lump needs_hitl and upcoming_hitl together in one list"
        )

    if "ACTION NEEDED (HITL)" not in body:
        raise ValueError("Prompt missing 'ACTION NEEDED (HITL)' section")

    if not ACTION_NEEDED_ONLY_RE.search(body):
        raise ValueError(
            "Prompt must explicitly restrict 'ACTION NEEDED (HITL)' with ONLY"
        )

    if "needs-hitl" not in body or "needs_hitl" not in body:
        raise ValueError(
            "Prompt must reference both 'needs_hitl' report entries and "
            "'needs-hitl' label"
        )

    if not REVIEWER_POSTED_HITL_COMMENT_RE.search(body):
        raise ValueError(
            "Prompt must require a reviewer-posted HITL comment for "
            "ACTION NEEDED (HITL)"
        )

    if "/hitl <id> pass|fail" not in body:
        raise ValueError(
            "Prompt must include '/hitl <id> pass|fail' for needs-hitl beads"
        )

    if "upcoming_hitl" not in body or "hitl-required" not in body:
        raise ValueError(
            "Prompt must reference 'upcoming_hitl' and 'hitl-required' beads separately"
        )

    if UPCOMING_HITL_LABEL not in body:
        raise ValueError(
            f"Prompt missing required upcoming section label: {UPCOMING_HITL_LABEL!r}"
        )

    if not NO_PREFILLED_STEPS_RE.search(body):
        raise ValueError(
            "Prompt must forbid dumping pre-filled steps for upcoming_hitl beads"
        )

    if not NO_SUGGEST_HITL_RE.search(body):
        raise ValueError(
            "Prompt must forbid suggesting '/hitl' for upcoming_hitl beads"
        )

    return meta, body


def validate_in_game_hitl_explicit_invocation(
    text: str, *, require_planning_entry_point: bool = False
) -> None:
    """Validate that a prompt/policy enforces no world-entry auto-run for in-game HITL."""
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


class TestHitlReportingPromptEdgeCases(unittest.TestCase):
    """Negative / edge-case tests for run-loop / run-cycle HITL reporting validation."""

    VALID_SAMPLE = (
        "---\n"
        'description: "Run loop reporting"\n'
        "---\n"
        "- From `bead-orch report`, print **`ACTION NEEDED (HITL)`** ONLY for "
        "`needs_hitl` beads actually labeled `needs-hitl` (with a reviewer-posted "
        "HITL comment), including their actionable steps and `/hitl <id> pass|fail`.\n"
        "- List any unbuilt/in-queue `upcoming_hitl` (`hitl-required`) beads "
        f"separately under **`{UPCOMING_HITL_LABEL}`** without dumping "
        "pre-filled steps or suggesting `/hitl`.\n"
    )

    def test_valid_sample_passes(self) -> None:
        meta, _ = validate_hitl_reporting_prompt(self.VALID_SAMPLE)
        self.assertEqual(meta["description"], "Run loop reporting")

    def test_missing_action_needed_only_raises(self) -> None:
        sample = self.VALID_SAMPLE.replace("ONLY ", "")
        with self.assertRaises(ValueError):
            validate_hitl_reporting_prompt(sample)

    def test_missing_reviewer_posted_comment_raises(self) -> None:
        sample = self.VALID_SAMPLE.replace("reviewer-posted HITL comment", "notes")
        with self.assertRaises(ValueError):
            validate_hitl_reporting_prompt(sample)

    def test_missing_upcoming_label_raises(self) -> None:
        sample = self.VALID_SAMPLE.replace(UPCOMING_HITL_LABEL, "Upcoming HITL")
        with self.assertRaises(ValueError):
            validate_hitl_reporting_prompt(sample)

    def test_missing_no_prefilled_steps_raises(self) -> None:
        sample = self.VALID_SAMPLE.replace(
            "without dumping pre-filled steps or suggesting `/hitl`",
            "without suggesting `/hitl`",
        )
        with self.assertRaises(ValueError):
            validate_hitl_reporting_prompt(sample)

    def test_missing_no_suggest_hitl_raises(self) -> None:
        sample = self.VALID_SAMPLE.replace(
            "without dumping pre-filled steps or suggesting `/hitl`",
            "without dumping pre-filled steps",
        )
        with self.assertRaises(ValueError):
            validate_hitl_reporting_prompt(sample)

    def test_legacy_combined_list_raises(self) -> None:
        sample = (
            self.VALID_SAMPLE
            + "- list any `needs_hitl` / `upcoming_hitl` beads\n"
        )
        with self.assertRaises(ValueError):
            validate_hitl_reporting_prompt(sample)


class TestHitlReportingPrompts(unittest.TestCase):
    """Validate pi-agent/prompts/run-loop.md and pi-agent/prompts/run-cycle.md."""

    def test_run_loop_prompt_restricts_action_needed_to_needs_hitl(self) -> None:
        self.assertTrue(
            RUN_LOOP_PROMPT_PATH.is_file(),
            f"Missing prompt file: {RUN_LOOP_PROMPT_PATH}",
        )
        text = RUN_LOOP_PROMPT_PATH.read_text(encoding="utf-8")
        validate_hitl_reporting_prompt(text)

    def test_run_cycle_prompt_restricts_action_needed_to_needs_hitl(self) -> None:
        self.assertTrue(
            RUN_CYCLE_PROMPT_PATH.is_file(),
            f"Missing prompt file: {RUN_CYCLE_PROMPT_PATH}",
        )
        text = RUN_CYCLE_PROMPT_PATH.read_text(encoding="utf-8")
        validate_hitl_reporting_prompt(text)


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
        sample = self.VALID_PLANNING_SAMPLE.replace("default execution space", "startup")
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
