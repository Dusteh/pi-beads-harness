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


if __name__ == "__main__":
    unittest.main()
