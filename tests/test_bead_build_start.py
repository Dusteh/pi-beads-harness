"""bead-build start: any failure must clear in-progress and file a BLOCKED comment."""
import os
import subprocess
import tempfile
import unittest

TOOLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools")

FAKE_BD = r"""#!/usr/bin/env bash
echo "$*" >> "$BD_LOG"
if [[ "$1" == "show" && "$*" == *--json* ]]; then
  echo "[{\"id\":\"b1\",\"title\":\"t\",\"description\":\"Repo: $FAKE_REPO\"}]"
elif [[ "$1" == "dep" ]]; then echo '[]'; fi
exit 0
"""


class StartFailureTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        bindir = os.path.join(self.tmp, "bin")
        os.mkdir(bindir)
        with open(os.path.join(bindir, "bd"), "w") as fh:
            fh.write(FAKE_BD)
        os.chmod(os.path.join(bindir, "bd"), 0o755)
        self.log = os.path.join(self.tmp, "bd.log")
        self.work = os.path.join(self.tmp, "work")
        os.mkdir(self.work)
        self.env = {**os.environ, "PATH": bindir + os.pathsep + os.environ["PATH"],
                    "BD_LOG": self.log}
        self.env.pop("GIT_USER", None)

    def run_start(self, repo):
        self.env["FAKE_REPO"] = repo
        cmd = ["bash", os.path.join(TOOLS, "bead_build.sh"), "start", "b1"]
        proc = subprocess.run(
            cmd, cwd=self.work, env=self.env, capture_output=True, text=True
        )
        with open(self.log) as fh:
            return proc, fh.read().splitlines()

    def test_failure_clears_in_progress_and_comments(self):
        proc, calls = self.run_start("no-such-repo")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("label add b1 in-progress", calls)
        self.assertIn("label remove b1 in-progress", calls)
        self.assertTrue(
            any(c.startswith("comment b1 BLOCKED: start failed:") for c in calls),
            calls,
        )

    def test_success_keeps_in_progress(self):
        repo = os.path.join(self.work, "good")
        os.mkdir(repo)
        steps = (
            ["init", "-q", "-b", "base"],
            ["commit", "-q", "--allow-empty", "-m", "i"],
        )
        for args in steps:
            subprocess.run(
                ["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", *args],
                check=True,
            )
        proc, calls = self.run_start("good")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("label remove b1 in-progress", calls)
        self.assertFalse(any("BLOCKED" in c for c in calls))


if __name__ == "__main__":
    unittest.main()
