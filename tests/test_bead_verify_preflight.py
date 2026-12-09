import json
import os
import stat
import subprocess
import tempfile
import unittest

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


if __name__ == "__main__":
    unittest.main()
