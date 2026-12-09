"""Prompt-contract tests for fail-fast forgejo-sync sync and forgejo_unreachable."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

TARGET_PROMPT_FILES: tuple[Path, ...] = (
    REPO_ROOT / "pi-agent" / "prompts" / "run-loop.md",
    REPO_ROOT / "pi-agent" / "prompts" / "plan-loop.md",
    REPO_ROOT / "pi-agent" / "prompts" / "plan-beads.md",
    REPO_ROOT / "pi-agent" / "prompts" / "work-bead.md",
    REPO_ROOT / "pi-agent" / "prompts" / "decompose-bead.md",
    REPO_ROOT / "pi-agent" / "prompts" / "reset-retry.md",
    REPO_ROOT / "pi-agent" / "prompts" / "audit-loop.md",
    REPO_ROOT / "pi-agent" / "prompts" / "analysis-point.md",
    REPO_ROOT / "pi-agent" / "agents" / "auditor.md",
    REPO_ROOT / "pi-agent" / "agents" / "hygiene.md",
)

RUN_LOOP_PROMPT_PATH = REPO_ROOT / "pi-agent" / "prompts" / "run-loop.md"

FORBIDDEN_PUSH_RE = re.compile(r"\bforgejo-sync\s+push\b")
FORBIDDEN_SUPPRESSION_RE = re.compile(r"\bforgejo-sync\b[^\n]*\|\|\s*true\b")
REQUIRED_SYNC_RE = re.compile(r"\bforgejo-sync\s+sync\b")
STOP_AND_ALERT_RE = re.compile(
    r"forgejo_unreachable[^\n]*(?:stop|alert|user|unreachable)"
    r"|(?:stop|alert)[^\n]*(?:user|human)[^\n]*forgejo"
    r"[^\n]*(?:unreachable|cannot be reached)",
    re.IGNORECASE,
)


def validate_forgejo_sync_prompt(text: str, *, name: str) -> None:
    """Validate that a prompt/agent doc uses fail-fast forgejo-sync sync."""
    if FORBIDDEN_PUSH_RE.search(text):
        raise ValueError(f"{name} must not use legacy 'forgejo-sync push'")
    if FORBIDDEN_SUPPRESSION_RE.search(text):
        raise ValueError(
            f"{name} must not suppress forgejo-sync errors with '|| true'"
        )
    if not REQUIRED_SYNC_RE.search(text):
        raise ValueError(f"{name} must reference 'forgejo-sync sync'")


def validate_run_loop_forgejo_unreachable(text: str) -> None:
    """Validate that run-loop.md documents forgejo_unreachable stop-and-alert."""
    if "forgejo_unreachable" not in text:
        raise ValueError(
            "run-loop.md must document the 'forgejo_unreachable' stop reason"
        )
    if not STOP_AND_ALERT_RE.search(text):
        raise ValueError(
            "run-loop.md must instruct agents to stop and alert the user when "
            "Forgejo cannot be reached"
        )


class TestForgejoSyncPromptValidators(unittest.TestCase):
    """Edge-case tests for the prompt-contract validators."""

    def test_rejects_legacy_forgejo_sync_push(self) -> None:
        with self.assertRaisesRegex(ValueError, "forgejo-sync push"):
            validate_forgejo_sync_prompt(
                "Run `forgejo-sync push` after updating bd.",
                name="sample.md",
            )

    def test_rejects_error_suppression_with_or_true(self) -> None:
        with self.assertRaisesRegex(ValueError, r"\|\| true"):
            validate_forgejo_sync_prompt(
                "Run `command -v forgejo-sync >/dev/null"
                " && forgejo-sync sync || true`.",
                name="sample.md",
            )

    def test_rejects_missing_forgejo_sync_sync(self) -> None:
        with self.assertRaisesRegex(ValueError, "forgejo-sync sync"):
            validate_forgejo_sync_prompt(
                "No sync command here.",
                name="sample.md",
            )

    def test_rejects_run_loop_missing_forgejo_unreachable(self) -> None:
        with self.assertRaisesRegex(ValueError, "forgejo_unreachable"):
            validate_run_loop_forgejo_unreachable(
                "Stop on orphaned_in_progress or dirty_worktree."
            )

    def test_rejects_run_loop_missing_alert_guidance(self) -> None:
        with self.assertRaisesRegex(ValueError, "alert the user"):
            validate_run_loop_forgejo_unreachable(
                "Possible reason: forgejo_unreachable."
            )


class TestForgejoSyncPromptContracts(unittest.TestCase):
    """Verify all target harness prompts and agents satisfy the sync contract."""

    def test_all_target_prompts_use_fail_fast_forgejo_sync_sync(self) -> None:
        for path in TARGET_PROMPT_FILES:
            with self.subTest(file=str(path.relative_to(REPO_ROOT))):
                self.assertTrue(path.is_file(), f"Missing target file: {path}")
                text = path.read_text(encoding="utf-8")
                validate_forgejo_sync_prompt(
                    text, name=str(path.relative_to(REPO_ROOT))
                )

    def test_run_loop_documents_forgejo_unreachable(self) -> None:
        text = RUN_LOOP_PROMPT_PATH.read_text(encoding="utf-8")
        validate_run_loop_forgejo_unreachable(text)


if __name__ == "__main__":
    unittest.main()
