"""parse_bead_meta accepts optional comments JSON (parent= wins over Base branch)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
LIB = os.path.join(ROOT, "tools", "lib", "bead_common.sh")
REVIEW = os.path.join(ROOT, "tools", "bead_review.sh")
BEAD_META = os.path.join(ROOT, "tools", "lib", "bead_meta.py")

sys.path.insert(0, os.path.join(ROOT, "tools", "lib"))
import bead_meta  # noqa: E402

SHOW = json.dumps([{"id": "x-1.2", "description": "Repo: o/r\nBase branch: epic/x-1",
                    "issue_type": "task"}])


def run(comments_arg):
    with tempfile.TemporaryDirectory() as d:
        bd = os.path.join(d, "bd")
        with open(bd, "w") as fh:
            fh.write("#!/usr/bin/env bash\n"
                     "case \"$1\" in show) echo \"$SHOW\";; *) echo '[]';; esac\n")
        os.chmod(bd, 0o755)
        env = dict(os.environ, PATH=d + os.pathsep + os.environ["PATH"], SHOW=SHOW)
        arg = f"'{comments_arg}'" if comments_arg is not None else ""
        return subprocess.run(
            ["bash", "-c", f'source "{LIB}" && parse_bead_meta x-1.2 {arg}'],
            capture_output=True, text=True, env=env, check=False)


class ParseMetaCommentsTest(unittest.TestCase):
    def test_comment_parent_overrides_base_branch(self):
        text = "READY FOR REVIEW: branch=bead/x-1.2 parent=bead/x-9 | s"
        c = json.dumps([{"text": text}])
        self.assertEqual(run(c).stdout.split(), ["o/r", "bead/x-9"])

    def test_without_comments_uses_base_branch(self):
        self.assertEqual(run(None).stdout.split(), ["o/r", "epic/x-1"])

    def test_invalid_comments_fall_back(self):
        self.assertEqual(run("garbage").stdout.split(), ["o/r", "epic/x-1"])

    def test_review_reuses_helper(self):
        with open(REVIEW) as fh:
            src = fh.read()
        self.assertIn("parse_bead_meta", src)
        self.assertNotIn("def load_arr", src)


def run_meta_json(item, deps_up):
    env = dict(
        os.environ,
        SHOW_JSON=json.dumps([item]),
        DEPS_UP_JSON=json.dumps(deps_up),
        PARSE_BEAD_META_JSON="1",
        HAS_COMMENTS="0",
    )
    res = subprocess.run(
        [sys.executable, BEAD_META],
        capture_output=True, text=True, env=env, check=True,
    )
    return json.loads(res.stdout)


class BlockerParentHarnessTest(unittest.TestCase):
    DEPS = [{
        "id": "proj-42",
        "dependency_type": "blocks",
        "issue_type": "task",
        "status": "open",
        "labels": [],
    }]

    def test_harness_labeled_bug_skips_blocker_parent(self):
        item = {
            "id": "h-1",
            "issue_type": "bug",
            "labels": ["harness"],
            "description": "Repo: llm_org/pi-beads-harness",
        }
        meta = run_meta_json(item, self.DEPS)
        self.assertEqual(meta["parent_branch"], "")

    def test_non_harness_bug_resolves_blocker_parent(self):
        item = {
            "id": "p-1",
            "issue_type": "bug",
            "labels": ["urgent"],
            "description": "Repo: o/r",
        }
        meta = run_meta_json(item, self.DEPS)
        self.assertEqual(meta["parent_branch"], "bead/proj-42")

    def test_bug_with_none_labels_resolves_blocker_parent(self):
        item = {
            "id": "p-2",
            "issue_type": "bug",
            "labels": None,
            "description": "Repo: o/r",
        }
        meta = run_meta_json(item, self.DEPS)
        self.assertEqual(meta["parent_branch"], "bead/proj-42")


class IsActiveBlockerDepTest(unittest.TestCase):
    def _dep(self, **overrides):
        base = {
            "id": "proj-42",
            "dependency_type": "blocks",
            "issue_type": "task",
            "status": "open",
            "labels": [],
        }
        return {**base, **overrides}

    def test_active_blocks_dep_returns_true(self):
        self.assertTrue(bead_meta._is_active_blocker_dep(self._dep()))

    def test_empty_dep_type_returns_true(self):
        self.assertTrue(
            bead_meta._is_active_blocker_dep(self._dep(dependency_type=""))
        )

    def test_none_labels_returns_true(self):
        self.assertTrue(
            bead_meta._is_active_blocker_dep(self._dep(labels=None))
        )

    def test_non_blocks_dep_type_returns_false(self):
        self.assertFalse(
            bead_meta._is_active_blocker_dep(
                self._dep(dependency_type="parent-child")
            )
        )

    def test_epic_dep_returns_false(self):
        self.assertFalse(
            bead_meta._is_active_blocker_dep(self._dep(issue_type="epic"))
        )

    def test_closed_dep_returns_false(self):
        self.assertFalse(
            bead_meta._is_active_blocker_dep(self._dep(status="closed"))
        )

    def test_decomposed_parent_label_returns_false(self):
        self.assertFalse(
            bead_meta._is_active_blocker_dep(
                self._dep(labels=["decomposed-parent"])
            )
        )

    def test_missing_id_returns_false(self):
        self.assertFalse(
            bead_meta._is_active_blocker_dep(self._dep(id=""))
        )

    def test_blocker_parent_skips_inactive_deps_and_picks_first_active(self):
        item = {
            "id": "p-3",
            "issue_type": "bug",
            "labels": [],
            "description": "Repo: o/r",
        }
        deps = [
            self._dep(id="non-blocks", dependency_type="related"),
            self._dep(id="epic-1", issue_type="epic"),
            self._dep(id="closed-1", status="closed"),
            self._dep(id="decomp-1", labels=["decomposed-parent"]),
            self._dep(id=""),
            self._dep(id="active-1"),
        ]
        meta = run_meta_json(item, deps)
        self.assertEqual(meta["parent_branch"], "bead/active-1")

    def test_blocker_parent_returns_empty_when_no_active_deps(self):
        item = {
            "id": "p-4",
            "issue_type": "bug",
            "labels": [],
            "description": "Repo: o/r",
        }
        deps = [
            self._dep(id="non-blocks", dependency_type="related"),
            self._dep(id="epic-1", issue_type="epic"),
            self._dep(id="closed-1", status="closed"),
            self._dep(id="decomp-1", labels=["decomposed-parent"]),
        ]
        meta = run_meta_json(item, deps)
        self.assertEqual(meta["parent_branch"], "")


if __name__ == "__main__":
    unittest.main()
