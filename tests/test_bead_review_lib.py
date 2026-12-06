"""bead_review.sh sources shared lib.

It delegates hitl/fail to lib/bead_review_cmds.sh.
"""
import os
import subprocess
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
TOOL = os.path.join(ROOT, "tools", "bead_review.sh")
CMDS = os.path.join(ROOT, "tools", "lib", "bead_review_cmds.sh")


class ReviewSplitTest(unittest.TestCase):
    def test_review_under_500_lines_and_sources_libs(self):
        src = open(TOOL).read()
        self.assertLess(src.count("\n"), 500)
        self.assertIn("lib/bead_common.sh", src)
        self.assertIn("lib/bead_review_cmds.sh", src)
        self.assertNotIn("\nsync_forgejo() {", src)
        self.assertNotIn("\ndetect_root_branch() {", src)

    def test_cmds_lib_defines_functions(self):
        for fn in ("cmd_hitl", "cmd_fail"):
            p = subprocess.run(["bash", "-c", f'source "{CMDS}" && declare -F {fn}'],
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)

    def test_fail_usage_error_still_works(self):
        p = subprocess.run(["bash", TOOL, "fail"], capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0)


if __name__ == "__main__":
    unittest.main()
