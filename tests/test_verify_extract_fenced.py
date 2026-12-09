"""Unit and CLI tests for centralized Verify: extraction and fence stripping."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
TOOLS_LIB = os.path.join(REPO_ROOT, "tools", "lib")
BEAD_META = os.path.join(TOOLS_LIB, "bead_meta.py")
BEAD_VERIFY = os.path.join(REPO_ROOT, "tools", "bead_verify.sh")

if TOOLS_LIB not in sys.path:
    sys.path.insert(0, TOOLS_LIB)

import verify_preflight  # noqa: E402


BD_STUB_PY = """#!/usr/bin/env python3
import json
import os
import sys

with open(os.environ["BD_STUB_STATE"], "r", encoding="utf-8") as fh:
    issues = json.load(fh)

args = sys.argv[1:]
if len(args) >= 2 and args[0] == "show":
    matched = [i for i in issues if i.get("id") == args[1]]
    print(json.dumps(matched))
    sys.exit(0)

sys.stderr.write(f"unsupported stub command: {args}\\n")
sys.exit(2)
"""


class ExtractVerifyCmdFencedTests(unittest.TestCase):
    """Unit tests for verify_preflight.extract_verify_cmd."""

    def test_plain_single_line(self) -> None:
        desc = (
            "Repo: llm_org/demo\n"
            "Verify: python3 -m unittest discover -s tests\n"
            "Manual test (HITL): none\n"
        )
        self.assertEqual(
            verify_preflight.extract_verify_cmd(desc),
            "python3 -m unittest discover -s tests",
        )

    def test_inline_single_backticks_stripped(self) -> None:
        desc = "Verify: `python3 -m unittest discover -s tests`\n"
        self.assertEqual(
            verify_preflight.extract_verify_cmd(desc),
            "python3 -m unittest discover -s tests",
        )

    def test_internal_backticks_not_stripped(self) -> None:
        desc = "Verify: `echo a` && `echo b`\n"
        self.assertEqual(
            verify_preflight.extract_verify_cmd(desc),
            "`echo a` && `echo b`",
        )

    def test_fenced_bash_block(self) -> None:
        desc = (
            "Repo: llm_org/demo\n"
            "Verify:\n"
            "```bash\n"
            "python3 -m unittest discover -s tests\n"
            "```\n"
            "Manual test (HITL): none\n"
        )
        self.assertEqual(
            verify_preflight.extract_verify_cmd(desc),
            "python3 -m unittest discover -s tests",
        )

    def test_fenced_sh_block_with_blank_lines_after_header(self) -> None:
        desc = (
            "Verify:\n"
            "\n"
            "```sh\n"
            "pytest -q\n"
            "```\n"
        )
        self.assertEqual(verify_preflight.extract_verify_cmd(desc), "pytest -q")

    def test_plain_fenced_block_without_language_tag(self) -> None:
        desc = (
            "Verify:\n"
            "```\n"
            "echo ok\n"
            "```\n"
        )
        self.assertEqual(verify_preflight.extract_verify_cmd(desc), "echo ok")

    def test_fence_on_same_line_as_verify_header(self) -> None:
        desc = (
            "Verify: ```bash\n"
            "echo inline-fence\n"
            "```\n"
        )
        self.assertEqual(verify_preflight.extract_verify_cmd(desc), "echo inline-fence")

    def test_multiline_command_inside_fence_preserves_newlines(self) -> None:
        desc = (
            "Verify:\n"
            "```bash\n"
            "set -e\n"
            "# comment inside fence should not break extraction\n"
            "echo step1\n"
            "echo step2\n"
            "```\n"
            "Manual test (HITL): none\n"
        )
        self.assertEqual(
            verify_preflight.extract_verify_cmd(desc),
            (
                "set -e\n"
                "# comment inside fence should not break extraction\n"
                "echo step1\n"
                "echo step2"
            ),
        )

    def test_blank_line_between_verify_and_plain_command(self) -> None:
        desc = (
            "Verify:\n"
            "\n"
            "python3 -m unittest\n"
            "\n"
            "Manual test (HITL): none\n"
        )
        self.assertEqual(
            verify_preflight.extract_verify_cmd(desc),
            "python3 -m unittest",
        )

    def test_empty_fenced_block_returns_empty(self) -> None:
        desc = (
            "Verify:\n"
            "```bash\n"
            "```\n"
            "Manual test (HITL): none\n"
        )
        self.assertEqual(verify_preflight.extract_verify_cmd(desc), "")

    def test_verify_followed_by_blank_line_and_next_section_returns_empty(self) -> None:
        desc = (
            "Verify:\n"
            "\n"
            "Manual test (HITL): none\n"
        )
        self.assertEqual(verify_preflight.extract_verify_cmd(desc), "")

    def test_normalize_verify_description_handles_fenced_block(self) -> None:
        desc = (
            "Target files:\n"
            "- foo.py\n"
            "Verify:\n"
            "\n"
            "```bash\n"
            "ruff check --max-complexity 15 foo.py\n"
            "```\n"
            "Manual test (HITL): none\n"
        )
        expected = (
            "Target files:\n"
            "- foo.py\n"
            "Verify:\n"
            "\n"
            "```bash\n"
            'ruff check --config "lint.mccabe.max-complexity=15" foo.py\n'
            "```\n"
            "Manual test (HITL): none\n"
        )
        self.assertEqual(verify_preflight.normalize_verify_description(desc), expected)


class BeadMetaVerifyExtractionTests(unittest.TestCase):
    """CLI tests verifying bead_meta.py delegates Verify: extraction."""

    def _parse_meta(self, desc: str) -> dict:
        env = os.environ.copy()
        env["SHOW_JSON"] = json.dumps([
            {"id": "demo-1", "title": "Demo", "description": desc}
        ])
        env["PARSE_BEAD_META_JSON"] = "1"
        proc = subprocess.run(
            [sys.executable, BEAD_META],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(proc.stdout)

    def test_bead_meta_extracts_fenced_multiline_verify(self) -> None:
        desc = (
            "Repo: llm_org/demo\n"
            "Verify:\n"
            "\n"
            "```bash\n"
            "echo one\n"
            "echo two\n"
            "```\n"
            "Manual test (HITL): none\n"
        )
        meta = self._parse_meta(desc)
        self.assertEqual(meta["repo"], "llm_org/demo")
        self.assertEqual(meta["verify_cmd"], "echo one\necho two")

    def test_bead_meta_strips_inline_backticks(self) -> None:
        desc = "Repo: llm_org/demo\nVerify: `pytest -q`\n"
        meta = self._parse_meta(desc)
        self.assertEqual(meta["verify_cmd"], "pytest -q")

    def test_bead_meta_empty_fence_returns_empty_verify(self) -> None:
        desc = "Repo: llm_org/demo\nVerify:\n```bash\n```\n"
        meta = self._parse_meta(desc)
        self.assertEqual(meta["verify_cmd"], "")


class BeadVerifyCliFencedTests(unittest.TestCase):
    """End-to-end CLI tests for bead_verify.sh with fenced and plain Verify: blocks."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.bin_dir = os.path.join(self.root, "bin")
        self.repo_dir = os.path.join(self.root, "repo")
        self.state_path = os.path.join(self.root, "issues.json")
        os.makedirs(self.bin_dir)
        os.makedirs(self.repo_dir)
        bd_path = os.path.join(self.bin_dir, "bd")
        with open(bd_path, "w", encoding="utf-8") as fh:
            fh.write(BD_STUB_PY)
        os.chmod(bd_path, os.stat(bd_path).st_mode | stat.S_IXUSR)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _run_verify(self, desc: str) -> subprocess.CompletedProcess[str]:
        issues = [{"id": "demo-1", "status": "open", "description": desc}]
        with open(self.state_path, "w", encoding="utf-8") as fh:
            json.dump(issues, fh)
        env = os.environ.copy()
        env["PATH"] = self.bin_dir + os.pathsep + env.get("PATH", "")
        env["BD_STUB_STATE"] = self.state_path
        return subprocess.run(
            ["bash", BEAD_VERIFY, "demo-1", "--repo-dir", self.repo_dir],
            env=env,
            capture_output=True,
            text=True,
        )

    def test_cli_runs_fenced_bash_verify(self) -> None:
        desc = (
            "Repo: llm_org/demo\n"
            "Verify:\n"
            "```bash\n"
            "echo FENCED_OK\n"
            "```\n"
        )
        res = self._run_verify(desc)
        self.assertEqual(res.returncode, 0, msg=res.stderr)
        self.assertIn("FENCED_OK", res.stdout)

    def test_cli_runs_multiline_fenced_verify(self) -> None:
        desc = (
            "Repo: llm_org/demo\n"
            "Verify:\n"
            "\n"
            "```sh\n"
            "echo LINE_ONE\n"
            "echo LINE_TWO\n"
            "```\n"
        )
        res = self._run_verify(desc)
        self.assertEqual(res.returncode, 0, msg=res.stderr)
        self.assertIn("LINE_ONE", res.stdout)
        self.assertIn("LINE_TWO", res.stdout)

    def test_cli_runs_inline_backtick_verify(self) -> None:
        desc = "Repo: llm_org/demo\nVerify: `echo BACKTICK_OK`\n"
        res = self._run_verify(desc)
        self.assertEqual(res.returncode, 0, msg=res.stderr)
        self.assertIn("BACKTICK_OK", res.stdout)

    def test_cli_runs_plain_verify(self) -> None:
        desc = "Repo: llm_org/demo\nVerify: echo PLAIN_OK\n"
        res = self._run_verify(desc)
        self.assertEqual(res.returncode, 0, msg=res.stderr)
        self.assertIn("PLAIN_OK", res.stdout)

    def test_cli_rejects_empty_fenced_verify(self) -> None:
        desc = (
            "Repo: llm_org/demo\n"
            "Verify:\n"
            "```bash\n"
            "```\n"
        )
        res = self._run_verify(desc)
        self.assertEqual(res.returncode, 2)
        self.assertIn("No 'Verify:'", res.stderr)


if __name__ == "__main__":
    unittest.main()
