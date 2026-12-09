import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest

TOOLS_LIB = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "tools", "lib")
)
if TOOLS_LIB not in sys.path:
    sys.path.insert(0, TOOLS_LIB)

import verify_preflight  # noqa: E402

SCRIPT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "tools", "bead_verify.sh")
)


class BeadVerifyPreflightTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.bin_dir = os.path.join(self.root, "bin")
        self.repo_dir = os.path.join(self.root, "repo")
        os.makedirs(self.bin_dir)
        os.makedirs(os.path.join(self.repo_dir, "src"))
        with open(os.path.join(self.repo_dir, "src", "app.py"), "w") as fh:
            fh.write("def add(a, b):\n    return a + b\n")

    def tearDown(self):
        self.tmp.cleanup()

    def _write_bd_stub(self, description):
        payload = json.dumps([{"id": "test-1", "description": description}])
        bd_path = os.path.join(self.bin_dir, "bd")
        with open(bd_path, "w") as fh:
            fh.write("#!/usr/bin/env bash\n")
            fh.write(f"cat <<'EOF'\n{payload}\nEOF\n")
        os.chmod(bd_path, os.stat(bd_path).st_mode | stat.S_IEXEC)

    def _run_verify(self, description):
        self._write_bd_stub(description)
        env = os.environ.copy()
        env["PATH"] = f"{self.bin_dir}:{env.get('PATH', '')}"
        return subprocess.run(
            ["bash", SCRIPT, "test-1", "--repo-dir", self.repo_dir],
            capture_output=True,
            text=True,
            env=env,
        )

    def test_valid_ruff_config_command_passes(self):
        desc = (
            "Target files:\n"
            "- src/app.py\n\n"
            'Verify: ruff check --select E,F,W,C901 '
            '--config "lint.mccabe.max-complexity=15" src/app.py\n'
        )
        res = self._run_verify(desc)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_valid_ruff_config_equals_in_compound_command_passes(self):
        desc = (
            "Target files:\n"
            "• src/app.py (logic)\n\n"
            "Verify: true && ruff check --select E,F,W,C901 "
            "--config=lint.mccabe.max-complexity=10 src/app.py\n"
        )
        res = self._run_verify(desc)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_rejects_max_complexity_equals_flag(self):
        marker = os.path.join(self.repo_dir, "ran.txt")
        desc = (
            "Target files:\n"
            "- src/app.py\n\n"
            f"Verify: touch {marker} && ruff check --select C901 "
            "--max-complexity=15 src/app.py\n"
        )
        res = self._run_verify(desc)
        self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
        self.assertIn("ERROR: [bead-verify]", res.stderr)
        self.assertIn('--config "lint.mccabe.max-complexity=15"', res.stderr)
        self.assertFalse(os.path.exists(marker))

    def test_rejects_max_complexity_space_separated_flag(self):
        desc = (
            "Target files:\n"
            "- src/app.py\n\n"
            "Verify: ruff check --select C901 --max-complexity 12 src/app.py\n"
        )
        res = self._run_verify(desc)
        self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
        self.assertIn("ERROR: [bead-verify]", res.stderr)
        self.assertIn('--config "lint.mccabe.max-complexity=12"', res.stderr)

    def test_rejects_python_m_ruff_max_complexity(self):
        desc = (
            "Target files:\n"
            "- src/app.py\n\n"
            "Verify: python3 -m ruff check --max-complexity=8 src/app.py\n"
        )
        res = self._run_verify(desc)
        self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
        self.assertIn("ERROR: [bead-verify]", res.stderr)
        self.assertIn('--config "lint.mccabe.max-complexity=8"', res.stderr)

    def test_rejects_directory_trailing_slash_with_target_files(self):
        desc = (
            "Target files:\n"
            "• src/app.py (module)\n\n"
            "Verify: ruff check --select E,F src/\n"
        )
        res = self._run_verify(desc)
        self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
        self.assertIn("ERROR: [bead-verify]", res.stderr)
        self.assertIn("Target files", res.stderr)

    def test_rejects_existing_directory_without_slash_with_target_files(self):
        desc = (
            "Target files:\n"
            "- `src/app.py`\n\n"
            "Verify: ruff check --select E,F src\n"
        )
        res = self._run_verify(desc)
        self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
        self.assertIn("ERROR: [bead-verify]", res.stderr)
        self.assertIn("Target files", res.stderr)

    def test_rejects_dot_directory_with_target_files(self):
        desc = (
            "Target files: src/app.py\n\n"
            "Verify: ruff check .\n"
        )
        res = self._run_verify(desc)
        self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
        self.assertIn("ERROR: [bead-verify]", res.stderr)
        self.assertIn("Target files", res.stderr)

    def test_allows_directory_ruff_when_no_specific_target_files(self):
        desc = (
            "Target files:\n"
            "- src/\n\n"
            "Verify: ruff check --select E,F src/\n"
        )
        res = self._run_verify(desc)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_non_ruff_verify_command_passes(self):
        desc = (
            "Target files:\n"
            "- src/app.py\n\n"
            'Verify: python3 -c "print(\'--max-complexity=15 src/\')"\n'
        )
        res = self._run_verify(desc)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("--max-complexity=15 src/", res.stdout)


class VerifyPreflightLibraryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo_dir = os.path.join(self.tmp.name, "repo")
        os.makedirs(os.path.join(self.repo_dir, "src"))
        with open(os.path.join(self.repo_dir, "src", "app.py"), "w") as fh:
            fh.write("def add(a, b):\n    return a + b\n")

    def tearDown(self):
        self.tmp.cleanup()

    def test_validate_description_accepts_valid_config_flag(self):
        desc = (
            "Target files:\n"
            "- src/app.py\n\n"
            'Verify: ruff check --select E,F,W,C90 '
            '--config "lint.mccabe.max-complexity=15" src/app.py\n'
        )
        errors = verify_preflight.validate_description(desc, self.repo_dir)
        self.assertEqual(errors, [])

    def test_validate_description_detects_max_complexity_equals_and_space(self):
        desc_eq = (
            "Target files:\n- src/app.py\n\n"
            "Verify: ruff check --select C901 --max-complexity=15 src/app.py\n"
        )
        errors_eq = verify_preflight.validate_description(desc_eq, self.repo_dir)
        self.assertEqual(len(errors_eq), 1)
        self.assertIn('--config "lint.mccabe.max-complexity=15"', errors_eq[0])

        desc_sp = (
            "Target files:\n- src/app.py\n\n"
            "Verify: python3 -m ruff check --max-complexity 12 src/app.py\n"
        )
        errors_sp = verify_preflight.validate_description(desc_sp, self.repo_dir)
        self.assertEqual(len(errors_sp), 1)
        self.assertIn('--config "lint.mccabe.max-complexity=12"', errors_sp[0])

    def test_validate_description_detects_directory_scoped_ruff(self):
        desc = (
            "Target files:\n- src/app.py\n\n"
            "Verify: ruff check --select E,F src\n"
        )
        errors = verify_preflight.validate_description(desc, self.repo_dir)
        self.assertEqual(len(errors), 1)
        self.assertIn("Directory-scoped 'ruff check' target 'src'", errors[0])

    def test_validate_description_allows_dir_ruff_without_specific_targets(self):
        desc = "Target files:\n- src/\n\nVerify: ruff check --select E,F src/\n"
        self.assertEqual(
            verify_preflight.validate_description(desc, self.repo_dir), []
        )

    def test_validate_description_ignores_non_ruff_and_missing_verify(self):
        desc_non_ruff = (
            "Target files:\n- src/app.py\n\n"
            'Verify: python3 -c "print(\'--max-complexity=15 src/\')"\n'
        )
        self.assertEqual(
            verify_preflight.validate_description(desc_non_ruff, self.repo_dir), []
        )
        self.assertEqual(
            verify_preflight.validate_description("Goal: docs only\n"), []
        )


class NormalizeVerifyDescriptionTest(unittest.TestCase):
    def test_rewrites_equals_and_space_flags_in_verify_only(self):
        desc = (
            "Goal:\n"
            "Replace --max-complexity=15 and --max-complexity 12 in docs.\n\n"
            "Target files:\n"
            "- src/app.py\n\n"
            "Verify: python3 -m unittest && ruff check --select=E,F,W,C90 "
            "--max-complexity=15 src/app.py && python3 -m ruff check "
            "--max-complexity 12 src/app.py\n\n"
            "Manual test (HITL): none (note --max-complexity=9)\n"
        )
        expected = (
            "Goal:\n"
            "Replace --max-complexity=15 and --max-complexity 12 in docs.\n\n"
            "Target files:\n"
            "- src/app.py\n\n"
            "Verify: python3 -m unittest && ruff check --select=E,F,W,C90 "
            '--config "lint.mccabe.max-complexity=15" src/app.py '
            "&& python3 -m ruff check "
            '--config "lint.mccabe.max-complexity=12" src/app.py\n\n'
            "Manual test (HITL): none (note --max-complexity=9)\n"
        )
        rewritten = verify_preflight.normalize_verify_description(desc)
        self.assertEqual(rewritten, expected)
        # Idempotent on second application
        self.assertEqual(
            verify_preflight.normalize_verify_description(rewritten), expected
        )

    def test_rewrites_multiline_verify_and_preserves_non_ruff_segments(self):
        desc = (
            "Goal: keep flake8 untouched\n\n"
            "Verify:\n"
            '  python3 -c "print(\'--max-complexity=15\')" && '
            "uv run ruff check --max-complexity=10 src/app.py\n"
        )
        expected = (
            "Goal: keep flake8 untouched\n\n"
            "Verify:\n"
            '  python3 -c "print(\'--max-complexity=15\')" && '
            'uv run ruff check --config "lint.mccabe.max-complexity=10" src/app.py\n'
        )
        self.assertEqual(
            verify_preflight.normalize_verify_description(desc), expected
        )

    def test_leaves_clean_or_empty_description_unchanged(self):
        clean = (
            'Verify: ruff check --config "lint.mccabe.max-complexity=15" a.py\n'
        )
        self.assertEqual(
            verify_preflight.normalize_verify_description(clean), clean
        )
        self.assertEqual(verify_preflight.normalize_verify_description(""), "")


class OpenBeadsAuditAndFixTest(unittest.TestCase):
    def test_audit_open_beads_detects_offenders_and_skips_closed_or_clean(self):
        issues = [
            {
                "id": "b-1",
                "title": "Bad flag",
                "status": "open",
                "description": (
                    "Target files:\n- a.py\n\n"
                    "Verify: ruff check --max-complexity=15 a.py\n"
                ),
            },
            {
                "id": "b-2",
                "title": "Dir scope",
                "status": "open",
                "description": (
                    "Target files:\n- src/a.py\n\n"
                    "Verify: ruff check src/\n"
                ),
            },
            {
                "id": "b-3",
                "title": "Clean",
                "status": "open",
                "description": (
                    "Target files:\n- a.py\n\n"
                    'Verify: ruff check --config "lint.mccabe.max-complexity=15" a.py\n'
                ),
            },
            {
                "id": "b-4",
                "title": "Closed bad",
                "status": "closed",
                "description": "Verify: ruff check --max-complexity=15 a.py\n",
            },
            {
                "id": "b-5",
                "title": "Epic without verify",
                "status": "open",
                "description": "Goal: epic\n",
            },
        ]
        snapshot = json.dumps(issues)
        findings = verify_preflight.audit_open_beads(issues)
        self.assertEqual([f["id"] for f in findings], ["b-1", "b-2"])
        self.assertTrue(findings[0]["fixable"])
        self.assertFalse(findings[1]["fixable"])
        self.assertEqual(json.dumps(issues), snapshot)

    def test_fix_open_beads_updates_only_fixable_open_beads_idempotently(self):
        issues = [
            {
                "id": "b-1",
                "status": "open",
                "description": (
                    "Goal: keep --max-complexity=99 in prose\n"
                    "Verify: ruff check --max-complexity 15 a.py\n"
                ),
            },
            {
                "id": "b-2",
                "status": "open",
                "description": (
                    "Target files:\n- src/a.py\n\nVerify: ruff check src/\n"
                ),
            },
            {
                "id": "b-3",
                "status": "closed",
                "description": "Verify: ruff check --max-complexity=15 a.py\n",
            },
        ]
        snapshot = json.dumps(issues)
        calls = []

        def updater(bead_id, new_desc):
            calls.append((bead_id, new_desc))

        updated = verify_preflight.fix_open_beads(issues, updater)
        self.assertEqual([u["id"] for u in updated], ["b-1"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "b-1")
        self.assertIn("keep --max-complexity=99 in prose", calls[0][1])
        self.assertIn(
            'Verify: ruff check --config "lint.mccabe.max-complexity=15" a.py',
            calls[0][1],
        )
        # Input issues were not mutated
        self.assertEqual(json.dumps(issues), snapshot)

        # Second pass on updated descriptions performs zero updates
        next_issues = [
            {**issues[0], "description": calls[0][1]},
            issues[1],
            issues[2],
        ]
        second_calls = []
        second_updated = verify_preflight.fix_open_beads(
            next_issues, lambda bid, d: second_calls.append((bid, d))
        )
        self.assertEqual(second_updated, [])
        self.assertEqual(second_calls, [])


if __name__ == "__main__":
    unittest.main()
