"""bead-build start: failure cleanup and missing blocked-bead parent fallback."""
import json
import os
import re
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


def push_branch(bare, base_branch, new_branch, marker):
    with tempfile.TemporaryDirectory() as tmp:
        for args in (
            ["clone", "-q", bare, tmp],
            ["-C", tmp, "checkout", "-q", "-b", new_branch, f"origin/{base_branch}"],
            ["-C", tmp, "-c", "user.name=t", "-c", "user.email=t@t",
             "commit", "-q", "--allow-empty", "-m", marker],
            ["-C", tmp, "push", "-q", "-u", "origin", new_branch],
        ):
            subprocess.run(["git", *args], check=True)


def git_rev(repo_dir, ref):
    return subprocess.check_output(
        ["git", "-C", repo_dir, "rev-parse", ref], text=True
    ).strip()


class BlockedParentFallbackTest(unittest.TestCase):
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
        self.env.pop("GIT_USER", None)
        self.env.pop("GIT_ORG", None)
        self.env.pop("ROOT_BRANCH", None)

    def run_start(self, bead_id, db):
        env = {**self.env, "FAKE_BD_DB": json.dumps(db)}
        cmd = ["bash", os.path.join(TOOLS, "bead_build.sh"), "start", bead_id]
        return subprocess.run(
            cmd, cwd=self.work, env=env, capture_output=True, text=True
        )

    def parse_header(self, stdout):
        m = re.search(
            r"bead=(\S+)\s+repo=(\S+)\s+branch=(\S+)\s+parent=(\S+)", stdout
        )
        self.assertIsNotNone(m, stdout)
        return m.group(1), m.group(2), m.group(3), m.group(4)

    def test_missing_blocked_bead_falls_back_to_epic_branch(self):
        bare = init_bare_remote(self.remotes, "org/app", branch="base")
        push_branch(bare, "base", "epic/ep1", "epic commit")
        db = {
            "show": {
                "bug1": {
                    "id": "bug1",
                    "issue_type": "bug",
                    "title": "fix",
                    "description": "Repo: org/app",
                },
                "ep1.1": {
                    "id": "ep1.1",
                    "issue_type": "task",
                    "parent": "ep1",
                    "title": "blocked",
                    "description": "Repo: org/app",
                },
            },
            "deps": {
                "bug1": [
                    {
                        "id": "ep1.1",
                        "issue_type": "task",
                        "status": "open",
                        "dependency_type": "blocks",
                    }
                ]
            },
        }
        proc = self.run_start("bug1", db)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        _, repo_dir, branch, parent = self.parse_header(proc.stdout)
        self.assertEqual(branch, "bead/bug1")
        self.assertEqual(parent, "epic/ep1")
        self.assertEqual(
            git_rev(repo_dir, "HEAD"), git_rev(repo_dir, "origin/epic/ep1")
        )

    def test_missing_blocked_bead_without_epic_falls_back_to_root_branch(self):
        init_bare_remote(self.remotes, "org/solo", branch="main")
        db = {
            "show": {
                "bug2": {
                    "id": "bug2",
                    "issue_type": "bug",
                    "title": "fix",
                    "description": "Repo: org/solo",
                },
                "solo1": {
                    "id": "solo1",
                    "issue_type": "task",
                    "title": "standalone",
                    "description": "Repo: org/solo",
                },
            },
            "deps": {
                "bug2": [
                    {
                        "id": "solo1",
                        "issue_type": "task",
                        "status": "open",
                        "dependency_type": "blocks",
                    }
                ]
            },
        }
        proc = self.run_start("bug2", db)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        _, repo_dir, branch, parent = self.parse_header(proc.stdout)
        self.assertEqual(branch, "bead/bug2")
        self.assertEqual(parent, "main")
        self.assertEqual(git_rev(repo_dir, "HEAD"), git_rev(repo_dir, "origin/main"))

    def test_existing_blocked_bead_branch_does_not_fallback(self):
        bare = init_bare_remote(self.remotes, "org/existing", branch="base")
        push_branch(bare, "base", "bead/ep1.1", "blocked bead commit")
        db = {
            "show": {
                "bug3": {
                    "id": "bug3",
                    "issue_type": "bug",
                    "title": "fix",
                    "description": "Repo: org/existing",
                },
                "ep1.1": {
                    "id": "ep1.1",
                    "issue_type": "task",
                    "parent": "ep1",
                    "title": "blocked",
                    "description": "Repo: org/existing",
                },
            },
            "deps": {
                "bug3": [
                    {
                        "id": "ep1.1",
                        "issue_type": "task",
                        "status": "open",
                        "dependency_type": "blocks",
                    }
                ]
            },
        }
        proc = self.run_start("bug3", db)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        _, repo_dir, branch, parent = self.parse_header(proc.stdout)
        self.assertEqual(branch, "bead/bug3")
        self.assertEqual(parent, "bead/ep1.1")
        self.assertEqual(
            git_rev(repo_dir, "HEAD"), git_rev(repo_dir, "origin/bead/ep1.1")
        )


if __name__ == "__main__":
    unittest.main()
