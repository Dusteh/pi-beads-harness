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


FAKE_FORGEJO_SYNC = "#!/usr/bin/env bash\nexit 0\n"


def init_bare_remote(remotes_dir, repo_spec, branch="base"):
    bare = os.path.join(remotes_dir, f"{repo_spec}.git")
    os.makedirs(os.path.dirname(bare), exist_ok=True)
    subprocess.run(["git", "init", "-q", "--bare", "-b", branch, bare], check=True)
    with tempfile.TemporaryDirectory() as seed:
        steps = (
            ["init", "-q", "-b", branch],
            ["commit", "-q", "--allow-empty", "-m", "initial"],
            ["remote", "add", "origin", bare],
            ["push", "-q", "-u", "origin", branch],
        )
        for args in steps:
            subprocess.run(
                ["git", "-C", seed, "-c", "user.name=t", "-c", "user.email=t@t", *args],
                check=True,
            )
    return bare


class StartFailureTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        bindir = os.path.join(self.tmp, "bin")
        self.work = os.path.join(self.tmp, "work")
        self.ws_root = os.path.join(self.tmp, "ws-root")
        self.remotes = os.path.join(self.tmp, "remotes")
        for d in (bindir, self.work, self.ws_root, self.remotes):
            os.mkdir(d)
        for name, content in (("bd", FAKE_BD), ("forgejo-sync", FAKE_FORGEJO_SYNC)):
            path = os.path.join(bindir, name)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(content)
            os.chmod(path, 0o755)
        self.log = os.path.join(self.tmp, "bd.log")
        self.env = {
            **os.environ,
            "PATH": bindir + os.pathsep + os.environ["PATH"],
            "BD_LOG": self.log,
            "BEAD_WS_ROOT": self.ws_root,
            "GIT_REMOTE_BASE": f"file://{self.remotes}",
        }
        self.env.pop("GIT_USER", None)
        self.env.pop("GIT_ORG", None)

    def run_start(self, repo):
        env = {**self.env, "FAKE_REPO": repo}
        cmd = ["bash", os.path.join(TOOLS, "bead_build.sh"), "start", "b1"]
        proc = subprocess.run(
            cmd, cwd=self.work, env=env, capture_output=True, text=True
        )
        with open(self.log, encoding="utf-8") as fh:
            return proc, fh.read().splitlines()

    def test_failure_clears_in_progress_and_comments(self):
        proc, calls = self.run_start("org/no-such-repo")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("label add b1 in-progress", calls)
        self.assertIn("label remove b1 in-progress", calls)
        self.assertTrue(
            any(c.startswith("comment b1 BLOCKED: start failed:") for c in calls),
            calls,
        )

    def test_success_keeps_in_progress(self):
        init_bare_remote(self.remotes, "org/good", branch="base")
        proc, calls = self.run_start("org/good")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("label remove b1 in-progress", calls)
        self.assertFalse(any("BLOCKED" in c for c in calls))
        self.assertIn(f"repo={self.ws_root}/", proc.stdout)


if __name__ == "__main__":
    unittest.main()
