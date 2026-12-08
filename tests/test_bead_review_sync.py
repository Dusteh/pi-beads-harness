"""bead-review / bead-hitl pass: root->epic sync must be skipped when the bead
branch already contains root, and still abort on conflict otherwise."""
import os
import subprocess
import tempfile
import unittest

TOOLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools")

FAKE_BD = r"""#!/usr/bin/env bash
if [[ "$1" == "label" && "$2" == "list" ]]; then
  echo 'needs-hitl needs-review'; exit 0
fi
if [[ "$1" == "show" ]]; then
  echo '[{"id":"b1","title":"t","description":"Repo: repo\nBase branch: epic/x"}]'
elif [[ "$1" == "comments" || "$1" == "dep" ]]; then echo '[]'; fi
exit 0
"""


def git(repo, *args):
    subprocess.run(
        ["git", "-C", repo, *args], check=True, capture_output=True, text=True
    )


def commit(repo, content, msg):
    with open(os.path.join(repo, "f.txt"), "w") as fh:
        fh.write(content)
    git(repo, "add", "f.txt")
    git(repo, "commit", "-qm", msg)


class SyncTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.remotes = os.path.join(tmp.name, "remotes")
        self.bare = os.path.join(self.remotes, "org", "repo.git")
        os.makedirs(os.path.dirname(self.bare), exist_ok=True)
        subprocess.run(
            ["git", "init", "-q", "--bare", "-b", "base", self.bare],
            check=True,
        )
        self.repo = os.path.join(tmp.name, "repo")
        os.mkdir(self.repo)
        bindir = os.path.join(tmp.name, "bin")
        os.mkdir(bindir)
        bd = os.path.join(bindir, "bd")
        with open(bd, "w") as fh:
            fh.write(FAKE_BD)
        os.chmod(bd, 0o755)
        self.env = {**os.environ, "PATH": bindir + os.pathsep + os.environ["PATH"],
                    "ROOT_BRANCH": "base", "GIT_AUTHOR_NAME": "t",
                    "GIT_AUTHOR_EMAIL": "t@t",
                    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
                    "GIT_REMOTE_BASE": f"file://{self.remotes}",
                    "GIT_ORG": "org"}
        r = self.repo
        git(r, "init", "-q", "-b", "base")
        git(r, "remote", "add", "origin", self.bare)
        commit(r, "a\n", "init")
        git(r, "checkout", "-qb", "epic/x")
        commit(r, "epic\n", "epic change")
        git(r, "checkout", "-q", "base")
        commit(r, "base\n", "base change")  # conflicts with epic

    def make_bead(self, merge_base):
        r = self.repo
        git(r, "checkout", "-qb", "bead/b1", "epic/x")
        if merge_base:
            subprocess.run(
                ["git", "-C", r, "merge", "-q", "--no-edit", "base"],
                env=self.env, capture_output=True,
            )
            commit(r, "resolved\n", "resolve")
        else:
            commit(r, "epic\nbead\n", "bead change")
        git(r, "push", "-q", "origin", "base", "epic/x", "bead/b1")
        git(r, "checkout", "-q", "epic/x")

    def run_pass(self, script):
        if script == "review":
            cmd = [
                "bash", os.path.join(TOOLS, "bead_review.sh"),
                "pass", "b1", self.repo, "epic/x", "ok",
            ]
        else:
            cmd = [
                "bash", os.path.join(TOOLS, "bead_hitl.sh"),
                "pass", "b1", "--no-sync",
            ]
        return subprocess.run(cmd, env=self.env, cwd=os.path.dirname(self.repo),
                              capture_output=True, text=True)

    def test_review_skips_sync_when_bead_contains_root(self):
        self.make_bead(True)
        p = self.run_pass("review")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        git(self.repo, "merge-base", "--is-ancestor", "base", "epic/x")

    def test_review_aborts_on_conflict_when_bead_lacks_root(self):
        self.make_bead(False)
        p = self.run_pass("review")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("merge conflict syncing", p.stderr)

    def test_hitl_skips_sync_when_bead_contains_root(self):
        self.make_bead(True)
        p = self.run_pass("hitl")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        git(self.bare, "merge-base", "--is-ancestor", "base", "epic/x")

    def test_hitl_aborts_on_conflict_when_bead_lacks_root(self):
        self.make_bead(False)
        p = self.run_pass("hitl")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("merge conflict syncing", p.stderr)


if __name__ == "__main__":
    unittest.main()
