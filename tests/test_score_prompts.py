"""Tests for /run-score, /score, and /reset-retry prompt templates and README docs."""
from __future__ import annotations

import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PROMPTS_DIR = REPO_ROOT / "pi-agent" / "prompts"
README_PATH = REPO_ROOT / "README.md"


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


def validate_prompt_document(
    text: str,
    *,
    expected_hint: str,
    expected_cli: str,
) -> tuple[dict[str, str], str]:
    """Validate prompt frontmatter, argument-hint, and CLI delegation."""
    meta, body = parse_frontmatter(text)
    if not meta.get("description"):
        raise ValueError("Prompt frontmatter missing non-empty 'description'")
    if meta.get("argument-hint") != expected_hint:
        raise ValueError(
            f"Expected argument-hint {expected_hint!r}, "
            f"got {meta.get('argument-hint')!r}"
        )
    if expected_cli not in body:
        raise ValueError(
            f"Prompt body missing expected CLI delegation: {expected_cli!r}"
        )
    return meta, body


class TestFrontmatterValidationEdgeCases(unittest.TestCase):
    """Negative / edge-case tests for frontmatter and prompt validation."""

    def test_missing_opening_delimiter_raises(self) -> None:
        with self.assertRaises(ValueError):
            parse_frontmatter("description: test\n---\nbody\n")

    def test_missing_closing_delimiter_raises(self) -> None:
        with self.assertRaises(ValueError):
            parse_frontmatter("---\ndescription: test\nbody\n")

    def test_malformed_frontmatter_line_raises(self) -> None:
        with self.assertRaises(ValueError):
            parse_frontmatter("---\nnot-a-key-value-pair\n---\nbody\n")

    def test_validate_prompt_rejects_missing_cli_or_hint(self) -> None:
        sample = (
            '---\ndescription: "test"\nargument-hint: "<wrong>"\n---\nno cli here\n'
        )
        with self.assertRaises(ValueError):
            validate_prompt_document(
                sample,
                expected_hint="<owner/repo>",
                expected_cli='repo-score run "$1"',
            )


class TestScoreAndResetPrompts(unittest.TestCase):
    """Validate run-score.md, score.md, and reset-retry.md prompt templates."""

    def test_run_score_prompt(self) -> None:
        path = PROMPTS_DIR / "run-score.md"
        self.assertTrue(path.is_file(), f"Missing prompt file: {path}")
        text = path.read_text(encoding="utf-8")

        meta, body = validate_prompt_document(
            text,
            expected_hint="<owner/repo>",
            expected_cli='repo-score run "$1"',
        )
        self.assertIn("score", meta["description"].lower())
        self.assertIn("/run-score <owner/repo>", body)
        self.assertIn("scorecard", body.lower())
        self.assertIn("improvement", body.lower())

    def test_score_prompt(self) -> None:
        path = PROMPTS_DIR / "score.md"
        self.assertTrue(path.is_file(), f"Missing prompt file: {path}")
        text = path.read_text(encoding="utf-8")

        meta, body = validate_prompt_document(
            text,
            expected_hint="<owner/repo>",
            expected_cli='repo-score show "$1"',
        )
        self.assertIn("score", meta["description"].lower())
        self.assertIn("/score <owner/repo>", body)
        self.assertIn("breakdown", body.lower())

    def test_reset_retry_prompt(self) -> None:
        path = PROMPTS_DIR / "reset-retry.md"
        self.assertTrue(path.is_file(), f"Missing prompt file: {path}")
        text = path.read_text(encoding="utf-8")

        meta, _ = validate_prompt_document(
            text,
            expected_hint="[bead-id]",
            expected_cli="bead-reset-retry",
        )
        self.assertIn("reset", meta["description"].lower())


class TestReadmeDocumentation(unittest.TestCase):
    """Validate README.md documents .env defaults and new slash commands."""

    def test_readme_documents_env_defaults_and_commands(self) -> None:
        self.assertTrue(README_PATH.is_file(), f"Missing README: {README_PATH}")
        readme = README_PATH.read_text(encoding="utf-8")

        self.assertIn("BEADS_DB", readme)
        self.assertIn("BEADS_PREFIX", readme)
        self.assertIn("/reset-retry", readme)
        self.assertIn("/run-score <owner/repo>", readme)
        self.assertIn("/score <owner/repo>", readme)


if __name__ == "__main__":
    unittest.main()
