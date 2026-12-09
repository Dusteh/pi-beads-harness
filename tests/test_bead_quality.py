import os
import subprocess
import tempfile
import unittest

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "tools", "bead_quality.sh")
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8899d69288fbc4b"


def git(repo, *args):
    subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True)


class BeadQualityDiffTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = self.tmp.name
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "t")
        with open(os.path.join(self.repo, "a.txt"), "w") as fh:
            fh.write("x\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "init")

    def tearDown(self):
        self.tmp.cleanup()

    def run_script(self, base):
        return subprocess.run(
            ["bash", SCRIPT, self.repo, base], capture_output=True, text=True
        )

    def test_diff_failure_exits_2(self):
        r = self.run_script(EMPTY_TREE)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("ERROR: git diff failed", r.stderr)
        self.assertNotIn("PASS", r.stdout)

    def test_valid_base_no_changes_passes(self):
        r = self.run_script("HEAD")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("PASS", r.stdout)


class BeadQualityAllModeTest(unittest.TestCase):
    def make_repo(self, big):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        repo = tmp.name
        git(repo, "init", "-q")
        git(repo, "config", "user.email", "t@example.com")
        git(repo, "config", "user.name", "t")
        with open(os.path.join(repo, "big.txt"), "w") as fh:
            fh.write("x\n" * (600 if big else 3))
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "init")
        return repo

    def run_args(self, *args):
        return subprocess.run(
            ["bash", SCRIPT, *args], capture_output=True, text=True
        )

    def test_all_flags_oversized_root_file(self):
        repo = self.make_repo(True)
        r = self.run_args("--all", repo)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("mode=all", r.stdout)
        self.assertIn("FAIL", r.stdout)

    def test_diff_mode_does_not_flag_root_file(self):
        repo = self.make_repo(True)
        r = self.run_args(repo, "HEAD")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_all_clean_repo_passes(self):
        repo = self.make_repo(False)
        r = self.run_args("--all", repo)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("mode=all", r.stdout)


LONG_FN = (
    "function f() {\n"
    + "".join(f"  console.log({i});\n" for i in range(100))
    + "}\n"
)


class BeadQualityTestFileLizardTest(unittest.TestCase):
    def make_repo(self, rel):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        repo = tmp.name
        git(repo, "init", "-q")
        git(repo, "config", "user.email", "t@example.com")
        git(repo, "config", "user.name", "t")
        path = os.path.join(repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(LONG_FN)
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "init")
        return repo

    def run_all(self, repo, **env):
        return subprocess.run(
            ["bash", SCRIPT, "--all", repo],
            capture_output=True,
            text=True,
            env={**os.environ, **env},
        )

    def test_test_file_violation_is_warning_only(self):
        r = self.run_all(self.make_repo("src/foo.test.ts"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("2b. Lizard (test files, non-blocking)", r.stdout)
        self.assertIn("WARN", r.stdout)

    def test_source_file_violation_fails(self):
        r = self.run_all(self.make_repo("src/foo.ts"))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_regex_override_changes_classification(self):
        repo = self.make_repo("src/foo.ts")
        r = self.run_all(repo, QUALITY_TEST_REGEX=r"foo\.ts$")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("WARN", r.stdout)
        repo2 = self.make_repo("src/foo.test.ts")
        r2 = self.run_all(repo2, QUALITY_TEST_REGEX=r"nomatch$")
        self.assertEqual(r2.returncode, 1, r2.stdout + r2.stderr)


class BeadQualityRuffOutputTest(unittest.TestCase):
    def make_repo(self, files):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        repo = tmp.name
        git(repo, "init", "-q")
        git(repo, "config", "user.email", "t@example.com")
        git(repo, "config", "user.name", "t")
        for rel, content in files.items():
            path = os.path.join(repo, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as fh:
                fh.write(content)
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "init")
        return repo

    def run_all(self, repo, **env):
        return subprocess.run(
            ["bash", SCRIPT, "--all", repo],
            capture_output=True,
            text=True,
            env={**os.environ, **env},
        )

    def test_gate_4a_prints_runnable_ruff_cmd_with_relative_paths(self):
        repo = self.make_repo(
            {
                "pkg/alpha.py": "def ok():\n    return 1\n",
                "src/beta.py": "def ok2():\n    return 2\n",
            }
        )
        r = self.run_all(repo, QUALITY_MAX_CCN="12")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        expected_cmd = (
            'ruff check --select E,F,W,C901 '
            '--config "lint.mccabe.max-complexity=12" '
            "pkg/alpha.py src/beta.py"
        )
        self.assertIn(expected_cmd, r.stdout)
        self.assertNotIn("--max-complexity", r.stdout)
        self.assertNotIn("(max-complexity=", r.stdout)
        cmd_lines = [
            line for line in r.stdout.splitlines() if "ruff check " in line
        ]
        self.assertEqual(len(cmd_lines), 1, r.stdout)
        self.assertNotIn(repo, cmd_lines[0])

    def test_gate_4a_failure_still_prints_runnable_ruff_cmd(self):
        repo = self.make_repo({"src/bad.py": "import os\n"})
        r = self.run_all(repo)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        expected_cmd = (
            'ruff check --select E,F,W,C901 '
            '--config "lint.mccabe.max-complexity=15" '
            "src/bad.py"
        )
        self.assertIn(expected_cmd, r.stdout)
        self.assertIn("FAIL: ruff reported lint/complexity issue(s)", r.stdout)
        self.assertNotIn("--max-complexity", r.stdout)
        self.assertNotIn("(max-complexity=", r.stdout)


if __name__ == "__main__":
    unittest.main()
