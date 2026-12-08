"""Tests for tools/bead_reset_retry.sh (bead-reset-retry)."""
import json
import os
import subprocess
import tempfile
import unittest

TOOLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools")
SCRIPT = os.path.join(TOOLS, "bead_reset_retry.sh")

FAKE_BD = r"""#!/usr/bin/env python3
import json
import os
import sys

log_path = os.environ["BD_LOG"]
with open(log_path, "a", encoding="utf-8") as fh:
    fh.write(" ".join(sys.argv[1:]) + "\n")

with open(os.environ["BD_STATE"], encoding="utf-8") as fh:
    beads = json.load(fh)

args = sys.argv[1:]
if args[:1] == ["list"] and "--label" in args and "in-progress" in args:
    out = [b for b in beads if "in-progress" in (b.get("labels") or [])]
    print(json.dumps(out))
    sys.exit(0)
if args[:1] == ["show"] and len(args) >= 2:
    bid = args[1]
    out = [b for b in beads if b.get("id") == bid]
    print(json.dumps(out))
    sys.exit(0)
if args[:1] == ["dep"]:
    print("[]")
    sys.exit(0)
if args[:2] == ["label", "remove"]:
    sys.exit(0)
sys.exit(0)
"""


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
        text=True,
    )


class BeadResetRetryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name

        bindir = os.path.join(self.tmp, "bin")
        os.mkdir(bindir)
        bd_path = os.path.join(bindir, "bd")
        with open(bd_path, "w", encoding="utf-8") as fh:
            fh.write(FAKE_BD)
        os.chmod(bd_path, 0o755)

        self.log = os.path.join(self.tmp, "bd.log")
        self.state = os.path.join(self.tmp, "bd_state.json")
        self.work = os.path.join(self.tmp, "work")
        os.mkdir(self.work)

        self.repo = os.path.join(self.work, "myrepo")
        os.mkdir(self.repo)
        git(self.repo, "init", "-q", "-b", "base")
        tracked = os.path.join(self.repo, "hello.txt")
        with open(tracked, "w", encoding="utf-8") as fh:
            fh.write("clean\n")
        git(self.repo, "add", "hello.txt")
        git(self.repo, "commit", "-q", "-m", "init")

        self.env = {
            **os.environ,
            "PATH": bindir + os.pathsep + os.environ["PATH"],
            "BD_LOG": self.log,
            "BD_STATE": self.state,
            "do_sync": "false",
        }

    def write_state(self, beads):
        with open(self.state, "w", encoding="utf-8") as fh:
            json.dump(beads, fh)

    def run_reset(self, *args):
        if os.path.exists(self.log):
            os.remove(self.log)
        proc = subprocess.run(
            ["bash", SCRIPT, *args],
            check=False,
            cwd=self.work,
            env=self.env,
            capture_output=True,
            text=True,
        )
        calls = []
        if os.path.exists(self.log):
            with open(self.log, encoding="utf-8") as fh:
                calls = fh.read().splitlines()
        return proc, calls

    def branches(self):
        out = git(self.repo, "branch", "--format=%(refname:short)").stdout
        return set(out.splitlines())

    def current_branch(self):
        return git(self.repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()

    def test_auto_detect_sole_in_progress_resets_dirty_tree_branch_and_label(self):
        git(self.repo, "checkout", "-q", "-b", "epic/ep1")
        git(self.repo, "checkout", "-q", "-b", "bead/ep1.i.1")
        with open(os.path.join(self.repo, "hello.txt"), "w", encoding="utf-8") as fh:
            fh.write("dirty\n")
        untracked = os.path.join(self.repo, "untracked.txt")
        with open(untracked, "w", encoding="utf-8") as fh:
            fh.write("junk\n")

        self.write_state([
            {
                "id": "ep1.i.1",
                "title": "task 1",
                "description": "Repo: owner/myrepo\n",
                "parent": "ep1",
                "labels": ["in-progress"],
            }
        ])

        proc, calls = self.run_reset()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.current_branch(), "epic/ep1")
        self.assertNotIn("bead/ep1.i.1", self.branches())
        self.assertIn("epic/ep1", self.branches())
        self.assertIn("base", self.branches())
        self.assertEqual(git(self.repo, "status", "--porcelain").stdout.strip(), "")
        with open(os.path.join(self.repo, "hello.txt"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "clean\n")
        self.assertFalse(os.path.exists(os.path.join(self.repo, "untracked.txt")))
        self.assertIn("label remove ep1.i.1 in-progress", calls)

    def test_explicit_bead_id_resets_target_among_multiple_in_progress(self):
        git(self.repo, "checkout", "-q", "-b", "bead/t1")
        with open(os.path.join(self.repo, "hello.txt"), "w", encoding="utf-8") as fh:
            fh.write("wip\n")

        self.write_state([
            {
                "id": "t1",
                "title": "standalone 1",
                "description": "Repo: owner/myrepo\n",
                "labels": ["in-progress"],
            },
            {
                "id": "t2",
                "title": "standalone 2",
                "description": "Repo: owner/myrepo\n",
                "labels": ["in-progress"],
            },
        ])

        proc, calls = self.run_reset("t1")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.current_branch(), "base")
        self.assertNotIn("bead/t1", self.branches())
        self.assertIn("base", self.branches())
        self.assertEqual(git(self.repo, "status", "--porcelain").stdout.strip(), "")
        self.assertIn("label remove t1 in-progress", calls)
        self.assertNotIn("label remove t2 in-progress", calls)

    def test_succeeds_when_local_bead_branch_absent(self):
        untracked = os.path.join(self.repo, "untracked.tmp")
        with open(untracked, "w", encoding="utf-8") as fh:
            fh.write("temp\n")
        self.write_state([
            {
                "id": "t1",
                "title": "no branch yet",
                "description": "Repo: owner/myrepo\n",
                "labels": ["in-progress"],
            }
        ])

        proc, calls = self.run_reset("t1")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.current_branch(), "base")
        self.assertFalse(os.path.exists(os.path.join(self.repo, "untracked.tmp")))
        self.assertIn("label remove t1 in-progress", calls)

    def test_fails_loudly_when_zero_in_progress_beads(self):
        self.write_state([])
        proc, calls = self.run_reset()
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("in-progress", proc.stderr.lower())
        self.assertFalse(any(c.startswith("label remove") for c in calls))

    def test_fails_loudly_when_multiple_in_progress_beads_without_id(self):
        self.write_state([
            {
                "id": "b1",
                "title": "one",
                "description": "Repo: myrepo\n",
                "labels": ["in-progress"],
            },
            {
                "id": "b2",
                "title": "two",
                "description": "Repo: myrepo\n",
                "labels": ["in-progress"],
            },
        ])
        proc, calls = self.run_reset()
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("b1", proc.stderr)
        self.assertIn("b2", proc.stderr)
        self.assertFalse(any(c.startswith("label remove") for c in calls))

    def test_refuses_bead_not_labeled_in_progress(self):
        git(self.repo, "checkout", "-q", "-b", "bead/t1")
        with open(os.path.join(self.repo, "hello.txt"), "w", encoding="utf-8") as fh:
            fh.write("keep-me\n")
        self.write_state([
            {
                "id": "t1",
                "title": "already submitted",
                "description": "Repo: owner/myrepo\n",
                "labels": ["needs-review"],
            }
        ])

        proc, calls = self.run_reset("t1")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("in-progress", proc.stderr.lower())
        self.assertEqual(self.current_branch(), "bead/t1")
        self.assertIn("bead/t1", self.branches())
        with open(os.path.join(self.repo, "hello.txt"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "keep-me\n")
        self.assertFalse(any(c.startswith("label remove") for c in calls))

    def test_refuses_protected_branch_names(self):
        git(self.repo, "branch", "main")
        git(self.repo, "branch", "epic/ep1")
        for protected in ("base", "main", "epic/ep1"):
            self.write_state([
                {
                    "id": protected,
                    "title": "protected",
                    "description": "Repo: owner/myrepo\n",
                    "labels": ["in-progress"],
                }
            ])
            proc, calls = self.run_reset(protected)
            self.assertNotEqual(proc.returncode, 0, f"should refuse {protected}")
            self.assertIn(protected, self.branches())
            self.assertFalse(any(c.startswith("label remove") for c in calls))


if __name__ == "__main__":
    unittest.main()
