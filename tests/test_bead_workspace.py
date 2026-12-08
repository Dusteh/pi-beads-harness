"""Unit tests for tools/lib/bead_workspace.sh (sourced via bead_common.sh)."""

import json
import os
import stat
import subprocess
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
COMMON_LIB = os.path.join(ROOT, "tools", "lib", "bead_common.sh")
WS_LIB = os.path.join(ROOT, "tools", "lib", "bead_workspace.sh")


def run_bash(script, env=None, cwd=None):
    return subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script],
        check=False,
        capture_output=True,
        text=True,
        env=env,
        cwd=cwd,
    )


def git_run(repo_dir, *args):
    subprocess.run(
        [
            "git",
            "-C",
            repo_dir,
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


def create_bare_repo(bare_path, default_branch="base", extra_branches=None):
    """Create a local bare git repo with an initial commit
    and optional extra branches.
    """
    os.makedirs(os.path.dirname(bare_path), exist_ok=True)
    subprocess.run(
        ["git", "init", "-q", "--bare", "-b", default_branch, bare_path],
        check=True,
    )
    with tempfile.TemporaryDirectory() as seed_dir:
        subprocess.run(
            ["git", "clone", "-q", bare_path, seed_dir],
            check=True,
        )
        with open(os.path.join(seed_dir, "README.md"), "w") as fh:
            fh.write(f"default:{default_branch}\n")
        git_run(seed_dir, "add", "README.md")
        git_run(seed_dir, "commit", "-q", "-m", "initial")
        git_run(seed_dir, "push", "-q", "-u", "origin", default_branch)
        for branch_name, marker in (extra_branches or {}).items():
            git_run(seed_dir, "checkout", "-q", "-b", branch_name)
            with open(os.path.join(seed_dir, "BRANCH_MARKER"), "w") as fh:
                fh.write(f"{marker}\n")
            git_run(seed_dir, "add", "BRANCH_MARKER")
            git_run(seed_dir, "commit", "-q", "-m", f"commit on {branch_name}")
            git_run(seed_dir, "push", "-q", "-u", "origin", branch_name)
            git_run(seed_dir, "checkout", "-q", default_branch)


class WorkspaceLifecycleTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.ws_root = os.path.join(self.tmp, "ws-root")
        os.makedirs(self.ws_root)
        self.env = {**os.environ, "BEAD_WS_ROOT": self.ws_root}

    def test_common_lib_exposes_workspace_functions(self):
        for fn in (
            "bead_ws_create",
            "bead_ws_lookup",
            "bead_ws_cleanup",
            "bead_ws_clone_siblings",
        ):
            proc = run_bash(f'source "{COMMON_LIB}" && declare -F {fn}', env=self.env)
            self.assertEqual(proc.returncode, 0, f"{fn}: {proc.stderr}")

    def test_create_lookup_and_cleanup_per_phase(self):
        p_build = run_bash(
            f'source "{WS_LIB}" && bead_ws_create build gm-9oy.i.1', env=self.env
        )
        self.assertEqual(p_build.returncode, 0, p_build.stderr)
        build_dir = p_build.stdout.strip()
        self.assertTrue(os.path.isdir(build_dir), build_dir)
        self.assertEqual(os.path.dirname(build_dir), os.path.realpath(self.ws_root))
        self.assertTrue(
            os.path.basename(build_dir).startswith("bead-ws-build-gm-9oy.i.1-")
        )

        p_review = run_bash(
            f'source "{WS_LIB}" && bead_ws_create review gm-9oy.i.1', env=self.env
        )
        self.assertEqual(p_review.returncode, 0, p_review.stderr)
        review_dir = p_review.stdout.strip()
        self.assertNotEqual(build_dir, review_dir)

        p_lookup = run_bash(
            f'source "{WS_LIB}" && bead_ws_lookup build gm-9oy.i.1', env=self.env
        )
        self.assertEqual(p_lookup.returncode, 0, p_lookup.stderr)
        self.assertEqual(p_lookup.stdout.strip(), build_dir)

        p_clean = run_bash(
            f'source "{WS_LIB}" && bead_ws_cleanup build gm-9oy.i.1', env=self.env
        )
        self.assertEqual(p_clean.returncode, 0, p_clean.stderr)
        self.assertFalse(os.path.exists(build_dir))
        # Review phase workspace must remain intact.
        self.assertTrue(os.path.isdir(review_dir))

        p_lookup_after = run_bash(
            f'source "{WS_LIB}" && bead_ws_lookup build gm-9oy.i.1', env=self.env
        )
        self.assertNotEqual(p_lookup_after.returncode, 0)

        # Cleanup is idempotent when no state file exists.
        p_clean_again = run_bash(
            f'source "{WS_LIB}" && bead_ws_cleanup build gm-9oy.i.1', env=self.env
        )
        self.assertEqual(p_clean_again.returncode, 0, p_clean_again.stderr)

    def test_rejects_invalid_phase_or_id(self):
        for cmd in (
            "bead_ws_create ../bad gm-1",
            "bead_ws_create build ../escape",
            "bead_ws_create build a/b",
            "bead_ws_lookup '' gm-1",
            "bead_ws_cleanup build '..'",
        ):
            proc = run_bash(f'source "{WS_LIB}" && {cmd}', env=self.env)
            self.assertNotEqual(proc.returncode, 0, f"expected failure for: {cmd}")

    def test_cleanup_refuses_path_outside_root(self):
        sentinel = os.path.join(self.tmp, "do-not-delete")
        os.makedirs(sentinel)
        sentinel_file = os.path.join(sentinel, "keep.txt")
        with open(sentinel_file, "w") as fh:
            fh.write("important\n")

        # Create a workspace first to locate the state file, then tamper with it.
        p = run_bash(f'source "{WS_LIB}" && bead_ws_create build gm-safe', env=self.env)
        self.assertEqual(p.returncode, 0, p.stderr)
        state_files = [
            os.path.join(self.ws_root, f)
            for f in os.listdir(self.ws_root)
            if "gm-safe" in f and os.path.isfile(os.path.join(self.ws_root, f))
        ]
        self.assertEqual(len(state_files), 1, os.listdir(self.ws_root))
        with open(state_files[0], "w") as fh:
            fh.write(sentinel + "\n")

        p_clean = run_bash(
            f'source "{WS_LIB}" && bead_ws_cleanup build gm-safe', env=self.env
        )
        self.assertNotEqual(p_clean.returncode, 0)
        self.assertTrue(os.path.isfile(sentinel_file))

    def test_cleanup_refuses_wrong_prefix_and_symlink_escape(self):
        # 1. Directory inside ws_root without matching bead-ws-<phase>-<id>- prefix
        other_dir = os.path.join(self.ws_root, "not-a-ws-dir")
        os.makedirs(other_dir)
        p = run_bash(f'source "{WS_LIB}" && bead_ws_create build gm-pref', env=self.env)
        self.assertEqual(p.returncode, 0, p.stderr)
        state_file = next(
            os.path.join(self.ws_root, f)
            for f in os.listdir(self.ws_root)
            if "gm-pref" in f and os.path.isfile(os.path.join(self.ws_root, f))
        )
        with open(state_file, "w") as fh:
            fh.write(other_dir + "\n")
        p_clean = run_bash(
            f'source "{WS_LIB}" && bead_ws_cleanup build gm-pref', env=self.env
        )
        self.assertNotEqual(p_clean.returncode, 0)
        self.assertTrue(os.path.isdir(other_dir))

        # 2. Symlink inside ws_root with matching prefix pointing outside ws_root
        outside = os.path.join(self.tmp, "outside-target")
        os.makedirs(outside)
        symlink_ws = os.path.join(self.ws_root, "bead-ws-build-gm-pref-SYMLNK")
        os.symlink(outside, symlink_ws)
        with open(state_file, "w") as fh:
            fh.write(symlink_ws + "\n")
        p_clean2 = run_bash(
            f'source "{WS_LIB}" && bead_ws_cleanup build gm-pref', env=self.env
        )
        self.assertNotEqual(p_clean2.returncode, 0)
        self.assertTrue(os.path.isdir(outside))

    def test_refuses_slash_as_ws_root(self):
        env = {**os.environ, "BEAD_WS_ROOT": "/"}
        p = run_bash(f'source "{WS_LIB}" && bead_ws_create build gm-root', env=env)
        self.assertNotEqual(p.returncode, 0)


class SiblingCloneTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.remote_root = os.path.join(self.tmp, "remotes")
        self.ws_root = os.path.join(self.tmp, "ws-root")
        os.makedirs(self.ws_root)

        # Bare repos under remotes/org/<name>.git
        self.primary_bare = os.path.join(self.remote_root, "org", "primary.git")
        self.sib_epic_bare = os.path.join(self.remote_root, "org", "sib-epic.git")
        self.sib_default_bare = os.path.join(self.remote_root, "org", "sib-default.git")
        self.sib_auto_bare = os.path.join(self.remote_root, "org", "sib-auto.git")

        create_bare_repo(self.primary_bare, default_branch="base")
        create_bare_repo(
            self.sib_epic_bare,
            default_branch="main",
            extra_branches={"epic/ep-1": "on-epic-branch"},
        )
        create_bare_repo(self.sib_default_bare, default_branch="main")
        create_bare_repo(
            self.sib_auto_bare,
            default_branch="base",
            extra_branches={"epic/ep-1": "auto-epic"},
        )

        # Fake bd binary in PATH returning configurable JSON for `bd list`
        self.bindir = os.path.join(self.tmp, "bin")
        os.makedirs(self.bindir)
        self.bd_list_json_path = os.path.join(self.tmp, "bd_list.json")
        with open(self.bd_list_json_path, "w") as fh:
            fh.write("[]\n")
        bd_path = os.path.join(self.bindir, "bd")
        with open(bd_path, "w") as fh:
            fh.write(
                "#!/usr/bin/env bash\n"
                'if [[ "$1" == "list" ]]; then\n'
                f'  cat "{self.bd_list_json_path}"\n'
                "  exit 0\n"
                "fi\n"
                "echo '[]'\n"
            )
        os.chmod(bd_path, os.stat(bd_path).st_mode | stat.S_IXUSR)

        self.env = {
            **os.environ,
            "BEAD_WS_ROOT": self.ws_root,
            "GIT_REMOTE_BASE": f"file://{self.remote_root}",
            "PATH": self.bindir + os.pathsep + os.environ["PATH"],
        }
        self.env.pop("GIT_ORG", None)
        self.env.pop("GIT_USER", None)

    def _prepare_ws(self, harness_cfg=None):
        p = run_bash(f'source "{WS_LIB}" && bead_ws_create build ep-1.1', env=self.env)
        self.assertEqual(p.returncode, 0, p.stderr)
        ws_dir = p.stdout.strip()
        primary_dir = os.path.join(ws_dir, "primary")
        subprocess.run(
            ["git", "clone", "-q", self.primary_bare, primary_dir], check=True
        )
        if harness_cfg is not None:
            cfg_path = os.path.join(primary_dir, ".pi-harness.json")
            with open(cfg_path, "w") as fh:
                if isinstance(harness_cfg, str):
                    fh.write(harness_cfg)
                else:
                    json.dump(harness_cfg, fh)
        return ws_dir, primary_dir

    def _branch_of(self, repo_dir):
        res = subprocess.run(
            ["git", "-C", repo_dir, "rev-parse", "--abbrev-ref", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        )
        return res.stdout.strip()

    def test_declarative_sibling_repos_and_branch_selection(self):
        ws_dir, primary_dir = self._prepare_ws(
            harness_cfg={
                "sibling_repos": [
                    "org/primary",  # primary should be skipped
                    "org/sib-epic",
                    "org/sib-default",
                    "org/sib-epic",  # duplicate should be skipped
                ]
            }
        )
        p = run_bash(
            f'source "{WS_LIB}" && '
            f'bead_ws_clone_siblings "{ws_dir}" "{primary_dir}" ep-1.1 ep-1',
            env=self.env,
        )
        self.assertEqual(p.returncode, 0, p.stderr)

        sib_epic_dir = os.path.join(ws_dir, "sib-epic")
        sib_default_dir = os.path.join(ws_dir, "sib-default")
        self.assertTrue(os.path.isdir(os.path.join(sib_epic_dir, ".git")))
        self.assertTrue(os.path.isdir(os.path.join(sib_default_dir, ".git")))
        # Sibling with origin/epic/ep-1 checks out epic/ep-1
        self.assertEqual(self._branch_of(sib_epic_dir), "epic/ep-1")
        with open(os.path.join(sib_epic_dir, "BRANCH_MARKER")) as fh:
            self.assertEqual(fh.read().strip(), "on-epic-branch")
        # Sibling without origin/epic/ep-1 stays on default branch (main)
        self.assertEqual(self._branch_of(sib_default_dir), "main")

    def test_epic_auto_discovered_siblings_and_dedup_with_declarative(self):
        with open(self.bd_list_json_path, "w") as fh:
            json.dump(
                [
                    {"id": "ep-1.1", "description": "Repo: org/primary\nGoal: primary"},
                    {"id": "ep-1.2", "description": "Repo: org/sib-auto\nGoal: auto"},
                    {
                        "id": "ep-1.3",
                        "description": "Repo: org/sib-default\nGoal: overlap",
                    },
                ],
                fh,
            )
        ws_dir, primary_dir = self._prepare_ws(
            harness_cfg={"sibling_repos": ["org/sib-default"]}
        )
        p = run_bash(
            f'source "{WS_LIB}" && '
            f'bead_ws_clone_siblings "{ws_dir}" "{primary_dir}" ep-1.1 ep-1',
            env=self.env,
        )
        self.assertEqual(p.returncode, 0, p.stderr)

        sib_auto_dir = os.path.join(ws_dir, "sib-auto")
        sib_default_dir = os.path.join(ws_dir, "sib-default")
        self.assertTrue(os.path.isdir(os.path.join(sib_auto_dir, ".git")))
        self.assertTrue(os.path.isdir(os.path.join(sib_default_dir, ".git")))
        self.assertEqual(self._branch_of(sib_auto_dir), "epic/ep-1")
        self.assertEqual(self._branch_of(sib_default_dir), "main")

    def test_invalid_harness_json_fails(self):
        ws_dir, primary_dir = self._prepare_ws(harness_cfg="{not-valid-json")
        p = run_bash(
            f'source "{WS_LIB}" && '
            f'bead_ws_clone_siblings "{ws_dir}" "{primary_dir}" ep-1.1 ep-1',
            env=self.env,
        )
        self.assertNotEqual(p.returncode, 0)

    def test_unresolvable_sibling_repo_fails(self):
        ws_dir, primary_dir = self._prepare_ws(
            harness_cfg={"sibling_repos": ["bare-name-without-org"]}
        )
        p = run_bash(
            f'source "{WS_LIB}" && '
            f'bead_ws_clone_siblings "{ws_dir}" "{primary_dir}" ep-1.1 ep-1',
            env=self.env,
        )
        self.assertNotEqual(p.returncode, 0)

    def test_target_dir_matches_helper_success_and_failure(self):
        real_root = os.path.realpath(self.ws_root)
        valid_dir = os.path.join(real_root, "bead-ws-build-gm-1-ABC123")
        os.makedirs(valid_dir)
        p_ok = run_bash(
            f'source "{WS_LIB}" && '
            f'_bead_ws_target_dir_matches "{real_root}" '
            f'"bead-ws-build-gm-1-" "{valid_dir}"',
            env=self.env,
        )
        self.assertEqual(p_ok.returncode, 0, p_ok.stderr)

        regular_file = os.path.join(real_root, "bead-ws-build-gm-1-FILE")
        with open(regular_file, "w") as fh:
            fh.write("not a dir\n")
        p_file = run_bash(
            f'source "{WS_LIB}" && '
            f'_bead_ws_target_dir_matches "{real_root}" '
            f'"bead-ws-build-gm-1-" "{regular_file}"',
            env=self.env,
        )
        self.assertNotEqual(p_file.returncode, 0)

    def test_read_harness_siblings_and_dedup_helpers(self):
        cfg_path = os.path.join(self.tmp, "valid-harness.json")
        with open(cfg_path, "w") as fh:
            json.dump(
                {
                    "sibling_repos": [
                        {
                            "repo": "org/sib-epic",
                            "dir": "custom-sib",
                            "branch": "epic/ep-1",
                        },
                        "org/sib-default",
                    ]
                },
                fh,
            )
        p_read = run_bash(
            f'source "{WS_LIB}" && _bead_ws_read_harness_siblings "{cfg_path}"',
            env=self.env,
        )
        self.assertEqual(p_read.returncode, 0, p_read.stderr)
        self.assertEqual(
            p_read.stdout.splitlines(),
            ["org/sib-epic\tcustom-sib\tepic/ep-1", "org/sib-default\t\t"],
        )

        # Invalid schema: sibling_repos must be a JSON array
        bad_cfg = os.path.join(self.tmp, "bad-harness.json")
        with open(bad_cfg, "w") as fh:
            json.dump({"sibling_repos": "not-a-list"}, fh)
        p_bad = run_bash(
            f'source "{WS_LIB}" && _bead_ws_read_harness_siblings "{bad_cfg}"',
            env=self.env,
        )
        self.assertNotEqual(p_bad.returncode, 0)

        # Dedup helper keeps first occurrence per basename
        dedup_in = (
            "org/sib-default\t\t\n"
            "org/sib-default.git\t\t\n"
            "org/sib-epic\tcustom-sib\tepic/ep-1\n"
        )
        p_dedup = run_bash(
            f'source "{WS_LIB}" && printf %s "{dedup_in}" | _bead_ws_dedup_siblings',
            env=self.env,
        )
        self.assertEqual(p_dedup.returncode, 0, p_dedup.stderr)
        self.assertEqual(
            p_dedup.stdout.splitlines(),
            ["org/sib-default\t\t", "org/sib-epic\tcustom-sib\tepic/ep-1"],
        )

    def test_checkout_sibling_branch_helper_success_and_missing_branch(self):
        clone_dir = os.path.join(self.tmp, "sib-checkout-test")
        subprocess.run(
            ["git", "clone", "-q", self.sib_epic_bare, clone_dir], check=True
        )
        p_ok = run_bash(
            f'source "{WS_LIB}" && '
            f'_bead_ws_checkout_sibling_branch "{clone_dir}" "" "epic/ep-1"',
            env=self.env,
        )
        self.assertEqual(p_ok.returncode, 0, p_ok.stderr)
        self.assertEqual(self._branch_of(clone_dir), "epic/ep-1")

        p_missing = run_bash(
            f'source "{WS_LIB}" && '
            f'_bead_ws_checkout_sibling_branch "{clone_dir}" "" "no-such-branch"',
            env=self.env,
        )
        self.assertNotEqual(p_missing.returncode, 0)


if __name__ == "__main__":
    unittest.main()
