"""Tests for the /hitl prompt template (pi-agent/prompts/hitl.md)."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
HITL_PROMPT_PATH = REPO_ROOT / "pi-agent" / "prompts" / "hitl.md"

EXPECTED_ARGUMENT_HINT = "<bead-id> <pass|fail|retry|review|decompose> [notes]"
EXPECTED_CLI_INVOCATION = 'bead-hitl "$2" "$1" -- ${@:3}'
FORBIDDEN_THIRD_ARG_RE = re.compile(r"\$\{3(?:[^}]*)\}|\$3(?![0-9A-Za-z_])")
QUOTING_GUIDANCE_RE = re.compile(r"(quot|escap)", re.IGNORECASE)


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


if __name__ == "__main__":
    unittest.main()
