"""parse_bead_meta accepts optional comments JSON (parent= wins over Base branch)."""
import json
import os
import subprocess
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
LIB = os.path.join(ROOT, "tools", "lib", "bead_common.sh")
REVIEW = os.path.join(ROOT, "tools", "bead_review.sh")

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


if __name__ == "__main__":
    unittest.main()
