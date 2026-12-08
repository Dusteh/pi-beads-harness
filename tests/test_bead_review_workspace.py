"""Unit tests for fresh ephemeral workspace, sibling cloning,
and cleanup in bead-review."""

import json
import os
import re
import subprocess
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
BEAD_REVIEW = os.path.join(ROOT, "tools", "bead_review.sh")
BEAD_VERIFY = os.path.join(ROOT, "tools", "bead_verify.sh")

FAKE_BD = r"""#!/usr/bin/env bash
set -euo pipefail
echo "$*" >> "$BD_LOG"
case "${1:-}" in
  show)
    if [[ "$*" == *--json* ]]; then
      cat "$BD_SHOW_JSON"
    else
      echo "bead-show-stub"
    fi
    ;;
  dep)
    if [[ -n "${BD_DEP_JSON:-}" && -f "$BD_DEP_JSON" ]]; then
      cat "$BD_DEP_JSON"
    else
      echo '[]'
    fi
    ;;
  list)
    echo '[]'
    ;;
  comments)
    if [[ "$*" == *--json* ]]; then
      echo '[]'
    else
      echo ""
    fi
    ;;
  label)
    case "${2:-}" in
      list)
        if [[ -f "$BD_LABELS" ]]; then
          cat "$BD_LABELS"
        fi
        ;;
      add)
        echo "${4:-}" >> "$BD_LABELS"
        ;;
      remove)
        if [[ -f "$BD_LABELS" ]]; then
          grep -vxF "${4:-}" "$BD_LABELS" > "${BD_LABELS}.tmp" || true
          mv -f "${BD_LABELS}.tmp" "$BD_LABELS"
        fi
        ;;
    esac
    ;;
  comment|close)
    ;;
esac
exit 0
"""


def git_run(repo_dir, *args):
    return subprocess.run(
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


def create_bare_repo(bare_path, files, default_branch="base", extra_branches=None):
    os.makedirs(os.path.dirname(bare_path), exist_ok=True)
    subprocess.run(
        ["git", "init", "-q", "--bare", "-b", default_branch, bare_path],
        check=True,
    )
    with tempfile.TemporaryDirectory() as seed:
        subprocess.run(["git", "clone", "-q", bare_path, seed], check=True)
        for rel_path, content in files.items():
            full = os.path.join(seed, rel_path)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w", encoding="utf-8") as fh:
                fh.write(content)
        git_run(seed, "add", ".")
        git_run(seed, "commit", "-q", "-m", "initial")
        git_run(seed, "push", "-q", "-u", "origin", default_branch)

        for branch_name, branch_files in (extra_branches or {}).items():
            git_run(seed, "checkout", "-q", "-b", branch_name)
            for rel_path, content in branch_files.items():
                full = os.path.join(seed, rel_path)
                os.makedirs(os.path.dirname(full), exist_ok=True)
                with open(full, "w", encoding="utf-8") as fh:
                    fh.write(content)
            if branch_files:
                git_run(seed, "add", ".")
                git_run(seed, "commit", "-q", "-m", f"update {branch_name}")
            git_run(seed, "push", "-q", "-u", "origin", branch_name)


class BeadReviewWorkspaceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name

        self.ws_root = os.path.join(self.tmp, "ws-root")
        self.work_dir = os.path.join(self.tmp, "work")
        self.remotes_dir = os.path.join(self.tmp, "remotes")
        self.bin_dir = os.path.join(self.tmp, "bin")
        for d in (self.ws_root, self.work_dir, self.remotes_dir, self.bin_dir):
            os.makedirs(d)

        bd_path = os.path.join(self.bin_dir, "bd")
        with open(bd_path, "w", encoding="utf-8") as fh:
            fh.write(FAKE_BD)
        os.chmod(bd_path, 0o755)

        bv_path = os.path.join(self.bin_dir, "bead-verify")
        with open(bv_path, "w", encoding="utf-8") as fh:
            fh.write(f'#!/usr/bin/env bash\nexec bash "{BEAD_VERIFY}" "$@"\n')
        os.chmod(bv_path, 0o755)

        self.bd_log = os.path.join(self.tmp, "bd.log")
        self.bd_labels = os.path.join(self.tmp, "bd.labels")
        self.bd_show_json = os.path.join(self.tmp, "bd.show.json")
        self.bd_dep_json = os.path.join(self.tmp, "bd.dep.json")
        open(self.bd_log, "w", encoding="utf-8").close()
        with open(self.bd_labels, "w", encoding="utf-8") as fh:
            fh.write("needs-review\n")
        with open(self.bd_dep_json, "w", encoding="utf-8") as fh:
            fh.write("[]\n")

        self.env = {
            **os.environ,
            "PATH": self.bin_dir + os.pathsep + os.environ["PATH"],
            "BEAD_WS_ROOT": self.ws_root,
            "BD_LOG": self.bd_log,
            "BD_LABELS": self.bd_labels,
            "BD_SHOW_JSON": self.bd_show_json,
            "BD_DEP_JSON": self.bd_dep_json,
            "GIT_REMOTE_BASE": f"file://{self.remotes_dir}",
            "GIT_AUTHOR_NAME": "Reviewer",
            "GIT_AUTHOR_EMAIL": "reviewer@example.com",
            "GIT_COMMITTER_NAME": "Reviewer",
            "GIT_COMMITTER_EMAIL": "reviewer@example.com",
        }
        self.env.pop("GIT_ORG", None)
        self.env.pop("GIT_USER", None)

    def write_bead_meta(
        self, bead_id, repo_spec, verify_cmd, parent_branch="epic/ep-1", hitl="none"
    ):
        payload = [
            {
                "id": bead_id,
                "title": f"Test {bead_id}",
                "description": (
                    f"Repo: {repo_spec}\n"
                    f"Base branch: {parent_branch}\n"
                    f"Verify: {verify_cmd}\n"
                    f"Manual test (HITL): {hitl}\n"
                ),
            }
        ]
        with open(self.bd_show_json, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)

    def run_review(self, *args, cwd=None):
        return subprocess.run(
            ["bash", BEAD_REVIEW, *args],
            check=False,
            cwd=cwd or self.work_dir,
            env=self.env,
            capture_output=True,
            text=True,
        )

    def parse_start_repo(self, stdout):
        m = re.search(r"repo=(\S+)", stdout)
        self.assertIsNotNone(m, stdout)
        return m.group(1)

    def test_start_ignores_stale_local_dir_clones_sibling_and_pass_cleans_up(self):
        bead_id = "ep-1.1"
        sibling_bare = os.path.join(self.remotes_dir, "org", "sibling.git")
        app_bare = os.path.join(self.remotes_dir, "org", "app.git")

        create_bare_repo(sibling_bare, {"SIBLING_MARKER": "from-sibling\n"})
        create_bare_repo(
            app_bare,
            {
                "README.md": "app\n",
                ".pi-harness.json": json.dumps({"sibling_repos": ["org/sibling"]}),
            },
            extra_branches={
                "epic/ep-1": {},
                f"bead/{bead_id}": {"feature.txt": "fresh-from-origin\n"},
            },
        )

        # Create a stale local clone in work_dir/app that must be ignored
        stale_dir = os.path.join(self.work_dir, "app")
        subprocess.run(["git", "clone", "-q", app_bare, stale_dir], check=True)
        with open(os.path.join(stale_dir, "STALE_MARKER"), "w", encoding="utf-8") as fh:
            fh.write("stale-local\n")

        self.write_bead_meta(
            bead_id,
            "org/app",
            (
                "test ! -e STALE_MARKER "
                '&& grep -q "fresh-from-origin" feature.txt '
                '&& grep -q "from-sibling" ../sibling/SIBLING_MARKER'
            ),
        )

        p_start = self.run_review("start", bead_id)
        self.assertEqual(p_start.returncode, 0, p_start.stdout + p_start.stderr)
        self.assertIn("VERIFY PASSED (exit=0)", p_start.stdout)

        repo_dir = self.parse_start_repo(p_start.stdout)
        ws_dir = os.path.dirname(repo_dir)
        self.assertEqual(os.path.dirname(ws_dir), os.path.realpath(self.ws_root))
        self.assertTrue(os.path.basename(ws_dir).startswith(f"bead-ws-review-{bead_id}-"))
        self.assertEqual(os.path.basename(repo_dir), "app")
        self.assertNotEqual(os.path.realpath(repo_dir), os.path.realpath(stale_dir))
        self.assertTrue(
            os.path.isfile(os.path.join(ws_dir, "sibling", "SIBLING_MARKER"))
        )
        self.assertFalse(os.path.exists(os.path.join(repo_dir, "STALE_MARKER")))
        self.assertTrue(os.path.isfile(os.path.join(stale_dir, "STALE_MARKER")))

        p_pass = self.run_review("pass", bead_id, repo_dir, "epic/ep-1", "LGTM")
        self.assertEqual(p_pass.returncode, 0, p_pass.stdout + p_pass.stderr)

        p_show = subprocess.run(
            ["git", "--git-dir", app_bare, "show", "refs/heads/epic/ep-1:feature.txt"],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p_show.returncode, 0, p_show.stderr)
        self.assertEqual(p_show.stdout, "fresh-from-origin\n")

        self.assertFalse(os.path.exists(ws_dir), f"workspace not cleaned up: {ws_dir}")
        self.assertEqual(os.listdir(self.ws_root), [])

    def test_hitl_cleans_up_review_workspace(self):
        bead_id = "ep-1.2"
        app_bare = os.path.join(self.remotes_dir, "org", "app-hitl.git")
        create_bare_repo(
            app_bare,
            {"README.md": "app\n"},
            extra_branches={
                "epic/ep-1": {},
                f"bead/{bead_id}": {"ui.txt": "ready\n"},
            },
        )
        self.write_bead_meta(
            bead_id,
            "org/app-hitl",
            "test -f ui.txt",
            hitl="Verify ui.txt looks right",
        )

        p_start = self.run_review("start", bead_id)
        self.assertEqual(p_start.returncode, 0, p_start.stdout + p_start.stderr)
        repo_dir = self.parse_start_repo(p_start.stdout)
        ws_dir = os.path.dirname(repo_dir)
        self.assertTrue(os.path.isdir(ws_dir))

        p_hitl = self.run_review(
            "hitl",
            bead_id,
            repo_dir,
            "epic/ep-1",
            "Needs manual check",
            "--steps",
            "1. Inspect ui.txt",
        )
        self.assertEqual(p_hitl.returncode, 0, p_hitl.stdout + p_hitl.stderr)
        self.assertFalse(
            os.path.exists(ws_dir), f"workspace not cleaned up on hitl: {ws_dir}"
        )
        self.assertEqual(os.listdir(self.ws_root), [])

    def test_fail_cleans_up_review_workspace(self):
        bead_id = "ep-1.3"
        app_bare = os.path.join(self.remotes_dir, "org", "app-fail.git")
        create_bare_repo(
            app_bare,
            {"README.md": "app\n"},
            extra_branches={
                "epic/ep-1": {},
                f"bead/{bead_id}": {"buggy.txt": "bad\n"},
            },
        )
        self.write_bead_meta(bead_id, "org/app-fail", "test -f buggy.txt")
        with open(self.bd_dep_json, "w", encoding="utf-8") as fh:
            json.dump([{"id": bead_id, "dependency_type": "blocks"}], fh)

        p_start = self.run_review("start", bead_id)
        self.assertEqual(p_start.returncode, 0, p_start.stdout + p_start.stderr)
        repo_dir = self.parse_start_repo(p_start.stdout)
        ws_dir = os.path.dirname(repo_dir)
        self.assertTrue(os.path.isdir(ws_dir))

        p_fail = self.run_review("fail", bead_id, repo_dir, "Broken behavior", "bug-1")
        self.assertEqual(p_fail.returncode, 0, p_fail.stdout + p_fail.stderr)
        self.assertFalse(
            os.path.exists(ws_dir), f"workspace not cleaned up on fail: {ws_dir}"
        )
        self.assertEqual(os.listdir(self.ws_root), [])

    def test_start_failure_cleans_up_workspace_on_missing_branch(self):
        bead_id = "ep-1.4"
        app_bare = os.path.join(self.remotes_dir, "org", "app-missing.git")
        create_bare_repo(app_bare, {"README.md": "app\n"})
        self.write_bead_meta(bead_id, "org/app-missing", "true", parent_branch="base")

        p_start = self.run_review("start", bead_id)
        self.assertNotEqual(p_start.returncode, 0)
        self.assertIn("PROTOCOL VIOLATION", p_start.stdout + p_start.stderr)
        self.assertEqual(os.listdir(self.ws_root), [])


if __name__ == "__main__":
    unittest.main()
