"""bead-build start: preserve explicit BLOCKED: failure reasons in bd comments."""
import json
import os
import subprocess
import tempfile
import unittest

TOOLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools")

FAKE_BD_JSON = r"""#!/usr/bin/env python3
import json, os, sys

with open(os.environ["BD_LOG"], "a", encoding="utf-8") as fh:
    fh.write(" ".join(sys.argv[1:]) + "\n")

db = json.loads(os.environ["FAKE_BD_DB"])
args = sys.argv[1:]
if len(args) >= 2 and args[0] == "show" and "--json" in args:
    item = db.get("show", {}).get(args[1])
    print(json.dumps([item] if item else []))
elif len(args) >= 3 and args[0] == "dep" and args[1] == "list":
    print(json.dumps(db.get("deps", {}).get(args[2], [])))
"""

FAKE_FORGEJO_SYNC = "#!/usr/bin/env bash\nexit 0\n"


def git(cwd, *args):
    subprocess.run(
        ["git", "-C", cwd, "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
    )


def init_bare_with_conflict(remotes_dir, repo_spec, epic_branch):
    """Create a bare repo where origin/base and origin/<epic_branch> conflict."""
    bare = os.path.join(remotes_dir, f"{repo_spec}.git")
    os.makedirs(os.path.dirname(bare), exist_ok=True)
    subprocess.run(["git", "init", "-q", "--bare", "-b", "base", bare], check=True)
    with tempfile.TemporaryDirectory() as seed:
        git(seed, "init", "-q", "-b", "base")
        conflict_file = os.path.join(seed, "conflict.txt")
        with open(conflict_file, "w", encoding="utf-8") as fh:
            fh.write("initial\n")
        git(seed, "add", "conflict.txt")
        git(seed, "commit", "-q", "-m", "initial")
        git(seed, "remote", "add", "origin", bare)
        git(seed, "push", "-q", "-u", "origin", "base")

        git(seed, "checkout", "-q", "-b", epic_branch)
        with open(conflict_file, "w", encoding="utf-8") as fh:
            fh.write("epic change\n")
        git(seed, "commit", "-q", "-am", "epic edit")
        git(seed, "push", "-q", "-u", "origin", epic_branch)

        git(seed, "checkout", "-q", "base")
        with open(conflict_file, "w", encoding="utf-8") as fh:
            fh.write("base change\n")
        git(seed, "commit", "-q", "-am", "base edit")
        git(seed, "push", "-q", "origin", "base")
    return bare


def init_bare_clean_diverge(remotes_dir, repo_spec, epic_branch):
    """Create a bare repo where origin/base and origin/<epic_branch> merge cleanly."""
    bare = os.path.join(remotes_dir, f"{repo_spec}.git")
    os.makedirs(os.path.dirname(bare), exist_ok=True)
    subprocess.run(["git", "init", "-q", "--bare", "-b", "base", bare], check=True)
    with tempfile.TemporaryDirectory() as seed:
        git(seed, "init", "-q", "-b", "base")
        with open(os.path.join(seed, "base.txt"), "w", encoding="utf-8") as fh:
            fh.write("initial\n")
        git(seed, "add", "base.txt")
        git(seed, "commit", "-q", "-m", "initial")
        git(seed, "remote", "add", "origin", bare)
        git(seed, "push", "-q", "-u", "origin", "base")

        git(seed, "checkout", "-q", "-b", epic_branch)
        with open(os.path.join(seed, "epic.txt"), "w", encoding="utf-8") as fh:
            fh.write("epic file\n")
        git(seed, "add", "epic.txt")
        git(seed, "commit", "-q", "-m", "epic edit")
        git(seed, "push", "-q", "-u", "origin", epic_branch)

        git(seed, "checkout", "-q", "base")
        with open(os.path.join(seed, "base.txt"), "w", encoding="utf-8") as fh:
            fh.write("base update\n")
        git(seed, "commit", "-q", "-am", "base edit")
        git(seed, "push", "-q", "origin", "base")
    return bare


class StartBlockReasonTest(unittest.TestCase):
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
        bins = (("bd", FAKE_BD_JSON), ("forgejo-sync", FAKE_FORGEJO_SYNC))
        for name, content in bins:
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
        for key in ("GIT_USER", "GIT_ORG", "ROOT_BRANCH"):
            self.env.pop(key, None)

    def run_start(self, bead_id, db):
        env = {**self.env, "FAKE_BD_DB": json.dumps(db)}
        cmd = ["bash", os.path.join(TOOLS, "bead_build.sh"), "start", bead_id]
        proc = subprocess.run(
            cmd, cwd=self.work, env=env, capture_output=True, text=True
        )
        with open(self.log, encoding="utf-8") as fh:
            calls = fh.read().splitlines()
        return proc, calls

    def test_merge_conflict_posts_descriptive_blocked_comment(self):
        init_bare_with_conflict(self.remotes, "org/app", "epic/ep1")
        db = {
            "show": {
                "ep1.1": {
                    "id": "ep1.1",
                    "issue_type": "task",
                    "parent": "ep1",
                    "title": "child task",
                    "description": "Repo: org/app",
                }
            },
            "deps": {"ep1.1": []},
        }
        proc, calls = self.run_start("ep1.1", db)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("label remove ep1.1 in-progress", calls)
        self.assertEqual(os.listdir(self.ws_root), [])

        comments = [c for c in calls if c.startswith("comment ep1.1 ")]
        self.assertEqual(len(comments), 1, calls)
        self.assertIn(
            "BLOCKED: merge conflict syncing origin/base into epic/ep1",
            comments[0],
        )
        self.assertNotIn("start failed:", comments[0])

    def test_clean_epic_sync_succeeds_without_blocked_comment(self):
        init_bare_clean_diverge(self.remotes, "org/clean-app", "epic/ep2")
        db = {
            "show": {
                "ep2.1": {
                    "id": "ep2.1",
                    "issue_type": "task",
                    "parent": "ep2",
                    "title": "clean child task",
                    "description": "Repo: org/clean-app",
                }
            },
            "deps": {"ep2.1": []},
        }
        proc, calls = self.run_start("ep2.1", db)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("label add ep2.1 in-progress", calls)
        self.assertNotIn("label remove ep2.1 in-progress", calls)
        self.assertFalse(any("BLOCKED" in c for c in calls), calls)

    def test_unexpected_error_falls_back_to_start_failed_comment(self):
        db = {
            "show": {
                "b3": {
                    "id": "b3",
                    "issue_type": "task",
                    "title": "missing repo",
                    "description": "Repo: org/no-such-repo",
                }
            },
            "deps": {"b3": []},
        }
        proc, calls = self.run_start("b3", db)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("label remove b3 in-progress", calls)

        comments = [c for c in calls if c.startswith("comment b3 ")]
        self.assertEqual(len(comments), 1, calls)
        self.assertTrue(
            comments[0].startswith("comment b3 BLOCKED: start failed: exit "),
            comments[0],
        )


if __name__ == "__main__":
    unittest.main()
