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


if __name__ == "__main__":
    unittest.main()
