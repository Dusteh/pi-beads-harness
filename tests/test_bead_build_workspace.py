"""Unit tests for ephemeral workspace & sibling provisioning
in bead-build and bead-verify."""

import json
import os
import re
import subprocess
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
BEAD_BUILD = os.path.join(ROOT, "tools", "bead_build.sh")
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
    echo '[]'
    ;;
  list)
    echo '[]'
    ;;
  comments)
    echo ""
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
  comment)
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


def create_bare_repo(bare_path, files, default_branch="base"):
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


class BeadBuildWorkspaceTest(unittest.TestCase):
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

        self.bd_log = os.path.join(self.tmp, "bd.log")
        self.bd_labels = os.path.join(self.tmp, "bd.labels")
        self.bd_show_json = os.path.join(self.tmp, "bd.show.json")
        open(self.bd_log, "w", encoding="utf-8").close()
        open(self.bd_labels, "w", encoding="utf-8").close()

        self.env = {
            **os.environ,
            "PATH": self.bin_dir + os.pathsep + os.environ["PATH"],
            "BEAD_WS_ROOT": self.ws_root,
            "BD_LOG": self.bd_log,
            "BD_LABELS": self.bd_labels,
            "BD_SHOW_JSON": self.bd_show_json,
            "GIT_REMOTE_BASE": f"file://{self.remotes_dir}",
        }
        self.env.pop("GIT_ORG", None)
        self.env.pop("GIT_USER", None)

    def write_bead_meta(self, bead_id, repo_spec, verify_cmd):
        payload = [
            {
                "id": bead_id,
                "title": f"Test {bead_id}",
                "description": f"Repo: {repo_spec}\nVerify: {verify_cmd}\n",
            }
        ]
        with open(self.bd_show_json, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)

    def test_start_verify_with_sibling_and_submit_lifecycle(self):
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
        )
        self.write_bead_meta(
            bead_id,
            "org/app",
            (
                "test -f ../sibling/SIBLING_MARKER "
                '&& grep -q "from-sibling" ../sibling/SIBLING_MARKER'
            ),
        )

        # 1. bead-build start creates isolated workspace + clones app & sibling
        p_start = subprocess.run(
            ["bash", BEAD_BUILD, "start", bead_id],
            check=False,
            cwd=self.work_dir,
            env=self.env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p_start.returncode, 0, p_start.stdout + p_start.stderr)

        m_repo = re.search(r"repo=(\S+)", p_start.stdout)
        m_parent = re.search(r"parent=(\S+)", p_start.stdout)
        self.assertIsNotNone(m_repo, p_start.stdout)
        self.assertIsNotNone(m_parent, p_start.stdout)
        repo_dir = m_repo.group(1)
        parent_branch = m_parent.group(1)

        ws_dir = os.path.dirname(repo_dir)
        self.assertEqual(os.path.dirname(ws_dir), os.path.realpath(self.ws_root))
        self.assertTrue(os.path.basename(ws_dir).startswith(f"bead-ws-build-{bead_id}-"))
        self.assertEqual(os.path.basename(repo_dir), "app")
        self.assertTrue(
            os.path.isfile(os.path.join(ws_dir, "sibling", "SIBLING_MARKER"))
        )
        # Work dir itself stays clean (no ./app clone created in cwd).
        self.assertFalse(os.path.exists(os.path.join(self.work_dir, "app")))

        # 2. bead-verify auto-resolves <ws>/app without --repo-dir and sees ../sibling
        p_verify = subprocess.run(
            ["bash", BEAD_VERIFY, bead_id],
            check=False,
            cwd=self.work_dir,
            env=self.env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p_verify.returncode, 0, p_verify.stdout + p_verify.stderr)
        self.assertIn(f"cwd={repo_dir}", p_verify.stdout)

        # 3. Make a change in <ws>/app and submit; pushes to bare origin
        #    and deletes workspace
        with open(os.path.join(repo_dir, "feature.txt"), "w", encoding="utf-8") as fh:
            fh.write("implemented\n")
        git_run(repo_dir, "config", "user.name", "Builder")
        git_run(repo_dir, "config", "user.email", "builder@example.com")

        p_submit = subprocess.run(
            [
                "bash",
                BEAD_BUILD,
                "submit",
                bead_id,
                repo_dir,
                parent_branch,
                "Add feature",
                "--tests",
                "sibling check",
                "--",
                "feature.txt",
            ],
            check=False,
            cwd=self.work_dir,
            env=self.env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p_submit.returncode, 0, p_submit.stdout + p_submit.stderr)

        # Verify commit was pushed to bare origin on bead/<id>
        p_show = subprocess.run(
            [
                "git",
                "--git-dir",
                app_bare,
                "show",
                f"refs/heads/bead/{bead_id}:feature.txt",
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p_show.returncode, 0, p_show.stderr)
        self.assertEqual(p_show.stdout, "implemented\n")

        # Ephemeral workspace must be deleted immediately after push
        self.assertFalse(os.path.exists(ws_dir), f"workspace not cleaned up: {ws_dir}")
        self.assertEqual(os.listdir(self.ws_root), [])

    def test_start_failure_cleans_up_ephemeral_workspace(self):
        bead_id = "ep-2.1"
        app_bare = os.path.join(self.remotes_dir, "org", "broken-app.git")
        create_bare_repo(
            app_bare,
            {
                "README.md": "app\n",
                ".pi-harness.json": json.dumps(
                    {"sibling_repos": ["org/does-not-exist"]}
                ),
            },
        )
        self.write_bead_meta(bead_id, "org/broken-app", "true")

        p_start = subprocess.run(
            ["bash", BEAD_BUILD, "start", bead_id],
            check=False,
            cwd=self.work_dir,
            env=self.env,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(p_start.returncode, 0)
        # Ephemeral workspace & state file must be cleaned up on failure
        self.assertEqual(os.listdir(self.ws_root), [])

        with open(self.bd_log, encoding="utf-8") as fh:
            calls = fh.read().splitlines()
        self.assertIn(f"label remove {bead_id} in-progress", calls)
        self.assertTrue(
            any(
                c.startswith(f"comment {bead_id} BLOCKED: start failed:")
                for c in calls
            ),
            calls,
        )

    def test_verify_falls_back_to_local_repo_when_no_workspace(self):
        bead_id = "ep-3.1"
        local_repo = os.path.join(self.work_dir, "local-app")
        os.makedirs(local_repo)
        git_run(local_repo, "init", "-q", "-b", "base")
        marker_path = os.path.join(local_repo, "LOCAL_MARKER")
        with open(marker_path, "w", encoding="utf-8") as fh:
            fh.write("ok\n")
        git_run(local_repo, "add", ".")
        git_run(local_repo, "commit", "-q", "-m", "init")

        self.write_bead_meta(bead_id, "org/local-app", "test -f LOCAL_MARKER")

        p_verify = subprocess.run(
            ["bash", BEAD_VERIFY, bead_id],
            check=False,
            cwd=self.work_dir,
            env=self.env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p_verify.returncode, 0, p_verify.stdout + p_verify.stderr)
        self.assertIn("cwd=./local-app", p_verify.stdout)


if __name__ == "__main__":
    unittest.main()
