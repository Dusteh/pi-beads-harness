"""Unit tests for fresh ephemeral cloning in bead_hitl.sh
and workspace cleanup in bead_reset_retry.sh.
"""

import json
import os
import subprocess
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
TOOLS = os.path.join(ROOT, "tools")
BEAD_HITL = os.path.join(TOOLS, "bead_hitl.sh")
BEAD_RESET = os.path.join(TOOLS, "bead_reset_retry.sh")
WS_LIB = os.path.join(TOOLS, "lib", "bead_workspace.sh")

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
if args[:1] == ["comments"]:
    print("[]")
    sys.exit(0)
if args[:2] == ["label", "list"] and len(args) >= 3:
    bid = args[2]
    for b in beads:
        if b.get("id") == bid:
            for lbl in b.get("labels") or []:
                print(lbl)
    sys.exit(0)
if args[:2] in (["label", "remove"], ["label", "add"]):
    sys.exit(0)
if args[:1] in (["comment"], ["close"]):
    sys.exit(0)
sys.exit(0)
"""


def git(repo, *args):
    return subprocess.run(
        [
            "git",
            "-C",
            repo,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
    )


def create_bare_repo(bare_path, base_files, extra_branches=None):
    os.makedirs(os.path.dirname(bare_path), exist_ok=True)
    subprocess.run(
        ["git", "init", "-q", "--bare", "-b", "base", bare_path],
        check=True,
    )
    with tempfile.TemporaryDirectory() as seed:
        subprocess.run(["git", "clone", "-q", bare_path, seed], check=True)
        for rel_path, content in base_files.items():
            full = os.path.join(seed, rel_path)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w", encoding="utf-8") as fh:
                fh.write(content)
        git(seed, "add", ".")
        git(seed, "commit", "-q", "-m", "initial")
        git(seed, "push", "-q", "-u", "origin", "base")

        for branch_name, branch_files in (extra_branches or {}).items():
            git(seed, "checkout", "-q", "-b", branch_name)
            for rel_path, content in branch_files.items():
                full = os.path.join(seed, rel_path)
                os.makedirs(os.path.dirname(full), exist_ok=True)
                with open(full, "w", encoding="utf-8") as fh:
                    fh.write(content)
            if branch_files:
                git(seed, "add", ".")
                git(seed, "commit", "-q", "-m", f"update {branch_name}")
            git(seed, "push", "-q", "-u", "origin", branch_name)


class _WorkspaceTestBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name

        self.bindir = os.path.join(self.tmp, "bin")
        os.mkdir(self.bindir)
        bd_path = os.path.join(self.bindir, "bd")
        with open(bd_path, "w", encoding="utf-8") as fh:
            fh.write(FAKE_BD)
        os.chmod(bd_path, 0o755)

        self.log = os.path.join(self.tmp, "bd.log")
        self.state = os.path.join(self.tmp, "bd_state.json")
        self.work = os.path.join(self.tmp, "work")
        os.mkdir(self.work)

    def write_state(self, beads):
        with open(self.state, "w", encoding="utf-8") as fh:
            json.dump(beads, fh)

    def read_bd_log(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as fh:
            return fh.read().splitlines()

    def base_env(self, extra=None):
        env = {
            **os.environ,
            "PATH": self.bindir + os.pathsep + os.environ["PATH"],
            "BD_LOG": self.log,
            "BD_STATE": self.state,
            "do_sync": "false",
        }
        env.pop("GIT_ORG", None)
        env.pop("GIT_USER", None)
        if extra:
            env.update(extra)
        return env


class BeadHitlFreshCloneTest(_WorkspaceTestBase):
    def setUp(self):
        super().setUp()
        self.remotes = os.path.join(self.tmp, "remotes")
        self.hitl_tmp = os.path.join(self.tmp, "hitl_tmp")
        os.mkdir(self.hitl_tmp)
        self.bare = os.path.join(self.remotes, "owner", "myrepo.git")

    def run_hitl(self, *args):
        if os.path.exists(self.log):
            os.remove(self.log)
        env = self.base_env(
            {
                "GIT_REMOTE_BASE": f"file://{self.remotes}",
                "TMPDIR": self.hitl_tmp,
            }
        )
        proc = subprocess.run(
            ["bash", BEAD_HITL, *args],
            check=False,
            cwd=self.work,
            env=env,
            capture_output=True,
            text=True,
        )
        return proc, self.read_bd_log()

    def test_hitl_pass_always_fresh_clones_and_never_reuses_local_repo(self):
        create_bare_repo(
            self.bare,
            {"README.md": "hello\n"},
            extra_branches={
                "epic/ep1": {},
                "bead/ep1.i.1": {"feature.txt": "from-origin\n"},
            },
        )

        # Create a stale/dirty local checkout in work/myrepo that must NOT be reused.
        local_repo = os.path.join(self.work, "myrepo")
        os.mkdir(local_repo)
        git(local_repo, "init", "-q", "-b", "base")
        with open(os.path.join(local_repo, "README.md"), "w", encoding="utf-8") as fh:
            fh.write("stale-local\n")
        git(local_repo, "add", "README.md")
        git(local_repo, "commit", "-q", "-m", "local init")
        dirty_file = os.path.join(local_repo, "dirty.txt")
        with open(dirty_file, "w", encoding="utf-8") as fh:
            fh.write("uncommitted\n")
        local_head_before = git(local_repo, "rev-parse", "HEAD").stdout.strip()

        self.write_state(
            [
                {
                    "id": "ep1.i.1",
                    "title": "feature task",
                    "description": "Repo: owner/myrepo\n",
                    "parent": "ep1",
                    "labels": ["needs-hitl"],
                }
            ]
        )

        proc, calls = self.run_hitl("pass", "ep1.i.1", "--no-sync", "looks good")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("close ep1.i.1", calls)

        # Verify origin epic/ep1 received the merge and origin bead/ep1.i.1 was deleted.
        show_feature = git(self.bare, "show", "epic/ep1:feature.txt").stdout
        self.assertEqual(show_feature, "from-origin\n")
        refs = git(
            self.bare, "for-each-ref", "--format=%(refname:short)"
        ).stdout.splitlines()
        self.assertNotIn("bead/ep1.i.1", refs)

        # Verify local checkout was completely untouched.
        self.assertEqual(
            git(local_repo, "rev-parse", "HEAD").stdout.strip(),
            local_head_before,
        )
        self.assertEqual(
            git(local_repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(),
            "base",
        )
        self.assertTrue(os.path.exists(dirty_file))

        # Verify TMP_CLONE_DIR was cleaned up on exit trap.
        self.assertEqual(os.listdir(self.hitl_tmp), [])

    def test_hitl_pass_cleans_up_tmp_clone_dir_on_failure(self):
        create_bare_repo(
            self.bare,
            {"README.md": "hello\n"},
            extra_branches={"epic/ep1": {}},
        )
        self.write_state(
            [
                {
                    "id": "ep1.i.2",
                    "title": "missing branch task",
                    "description": "Repo: owner/myrepo\n",
                    "parent": "ep1",
                    "labels": ["needs-hitl"],
                }
            ]
        )

        proc, _ = self.run_hitl("pass", "ep1.i.2", "--no-sync")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("does not exist", proc.stderr)
        # Even on failure, exit trap must remove TMP_CLONE_DIR.
        self.assertEqual(os.listdir(self.hitl_tmp), [])

    def test_hitl_pass_fails_cleanly_on_unresolvable_repo_spec(self):
        self.write_state(
            [
                {
                    "id": "ep1.i.3",
                    "title": "missing repo spec",
                    "description": "Goal: nothing\n",
                    "parent": "ep1",
                    "labels": ["needs-hitl"],
                }
            ]
        )

        proc, _ = self.run_hitl("pass", "ep1.i.3", "--no-sync")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("cannot resolve Repo", proc.stderr)
        self.assertEqual(os.listdir(self.hitl_tmp), [])


class BeadResetRetryWorkspaceTest(_WorkspaceTestBase):
    def setUp(self):
        super().setUp()
        self.ws_root = os.path.join(self.tmp, "ws_root")
        os.mkdir(self.ws_root)

    def create_ephemeral_ws(self, bead_id):
        env = self.base_env({"BEAD_WS_ROOT": self.ws_root})
        proc = subprocess.run(
            ["bash", "-c", f'source "{WS_LIB}" && bead_ws_create build "{bead_id}"'],
            check=True,
            env=env,
            capture_output=True,
            text=True,
        )
        ws_dir = proc.stdout.strip()
        with open(os.path.join(ws_dir, "orphan.txt"), "w", encoding="utf-8") as fh:
            fh.write("dirty\n")
        return ws_dir

    def run_reset(self, *args):
        if os.path.exists(self.log):
            os.remove(self.log)
        env = self.base_env({"BEAD_WS_ROOT": self.ws_root})
        proc = subprocess.run(
            ["bash", BEAD_RESET, *args],
            check=False,
            cwd=self.work,
            env=env,
            capture_output=True,
            text=True,
        )
        return proc, self.read_bd_log()

    def test_reset_retry_cleans_orphaned_ephemeral_workspace_without_local_repo(self):
        ws_dir = self.create_ephemeral_ws("ep2.i.1")
        state_file = os.path.join(self.ws_root, ".bead-ws-state-build-ep2.i.1")
        self.assertTrue(os.path.isdir(ws_dir))
        self.assertTrue(os.path.isfile(state_file))

        self.write_state(
            [
                {
                    "id": "ep2.i.1",
                    "title": "ephemeral only",
                    "description": "Repo: owner/myrepo\n",
                    "parent": "ep2",
                    "labels": ["in-progress"],
                }
            ]
        )

        proc, calls = self.run_reset("ep2.i.1")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(os.path.exists(ws_dir))
        self.assertFalse(os.path.exists(state_file))
        self.assertIn("label remove ep2.i.1 in-progress", calls)

    def test_reset_retry_cleans_both_ephemeral_workspace_and_legacy_local_repo(self):
        ws_dir = self.create_ephemeral_ws("ep2.i.2")
        state_file = os.path.join(self.ws_root, ".bead-ws-state-build-ep2.i.2")

        local_repo = os.path.join(self.work, "myrepo")
        os.mkdir(local_repo)
        git(local_repo, "init", "-q", "-b", "base")
        with open(os.path.join(local_repo, "hello.txt"), "w", encoding="utf-8") as fh:
            fh.write("clean\n")
        git(local_repo, "add", "hello.txt")
        git(local_repo, "commit", "-q", "-m", "init")
        git(local_repo, "checkout", "-q", "-b", "epic/ep2")
        git(local_repo, "checkout", "-q", "-b", "bead/ep2.i.2")
        with open(os.path.join(local_repo, "hello.txt"), "w", encoding="utf-8") as fh:
            fh.write("dirty\n")

        self.write_state(
            [
                {
                    "id": "ep2.i.2",
                    "title": "both ephemeral and legacy",
                    "description": "Repo: owner/myrepo\n",
                    "parent": "ep2",
                    "labels": ["in-progress"],
                }
            ]
        )

        proc, calls = self.run_reset("ep2.i.2")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(os.path.exists(ws_dir))
        self.assertFalse(os.path.exists(state_file))
        self.assertEqual(
            git(local_repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(),
            "epic/ep2",
        )
        self.assertEqual(git(local_repo, "status", "--porcelain").stdout.strip(), "")
        self.assertIn("label remove ep2.i.2 in-progress", calls)

    def test_reset_retry_succeeds_when_neither_workspace_nor_local_repo_exists(self):
        self.write_state(
            [
                {
                    "id": "ep2.i.3",
                    "title": "no workspace left",
                    "description": "Repo: owner/myrepo\n",
                    "parent": "ep2",
                    "labels": ["in-progress"],
                }
            ]
        )

        proc, calls = self.run_reset("ep2.i.3")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("label remove ep2.i.3 in-progress", calls)

    def test_reset_retry_refuses_unsafe_workspace_state_file(self):
        outside_dir = os.path.join(self.tmp, "outside_dir")
        os.mkdir(outside_dir)
        state_file = os.path.join(self.ws_root, ".bead-ws-state-build-ep2.i.4")
        with open(state_file, "w", encoding="utf-8") as fh:
            fh.write(outside_dir + "\n")

        self.write_state(
            [
                {
                    "id": "ep2.i.4",
                    "title": "unsafe state file",
                    "description": "Repo: owner/myrepo\n",
                    "parent": "ep2",
                    "labels": ["in-progress"],
                }
            ]
        )

        proc, calls = self.run_reset("ep2.i.4")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("unsafe workspace path", proc.stderr)
        self.assertTrue(os.path.isdir(outside_dir))
        self.assertNotIn("label remove ep2.i.4 in-progress", calls)


if __name__ == "__main__":
    unittest.main()
