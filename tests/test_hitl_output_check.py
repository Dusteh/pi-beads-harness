import json
import os
import subprocess
import sys
import tempfile
import unittest

TOOL = os.path.join(os.path.dirname(__file__), "..", "tools", "hitl_output_check.py")


def run(expected, actual, *extra, cmd=None):
    with tempfile.TemporaryDirectory() as d:
        ep = os.path.join(d, "expected.csv")
        ap = os.path.join(d, "actual.csv")
        with open(ep, "w") as f:
            f.write(expected)
        with open(ap, "w") as f:
            f.write(actual)
        c = cmd or "cat " + ap
        p = subprocess.run(
            [sys.executable, TOOL, "--expected", ep, "--actual-cmd", c, *extra],
            capture_output=True, text=True)
    out = json.loads(p.stdout) if p.stdout.strip() else None
    return p.returncode, out


EXP = "a,b,c\n1,2,3\n4,5,6\n"


class T(unittest.TestCase):
    def test_match(self):
        rc, o = run(EXP, EXP)
        self.assertEqual(rc, 0)
        self.assertTrue(o["ok"])
        self.assertEqual(o["missing_rows"], [])
        self.assertEqual(o["header_actual"], ["a", "b", "c"])

    def test_extra_column_header(self):
        rc, o = run(EXP, "a,b,c,d\n1,2,3,x\n4,5,6,y\n")
        self.assertEqual(rc, 3)
        self.assertFalse(o["ok"])
        self.assertEqual(o["header_actual"], ["a", "b", "c", "d"])

    def test_rewritten_value(self):
        rc, o = run(EXP, "a,b,c\n1,2,3\n4,5,7\n")
        self.assertEqual(rc, 3)
        self.assertEqual(o["missing_rows"], ["4,5,6"])

    def test_missing_row(self):
        rc, o = run(EXP, "a,b,c\n1,2,3\n")
        self.assertEqual(rc, 3)
        self.assertEqual(o["missing_rows"], ["4,5,6"])

    def test_order(self):
        swapped = "a,b,c\n4,5,6\n1,2,3\n"
        self.assertEqual(run(EXP, swapped)[0], 0)
        self.assertEqual(run(EXP, swapped, "--ordered")[0], 3)

    def test_extra_actual_rows(self):
        rc, o = run(EXP, EXP + "7,8,9\n")
        self.assertEqual(rc, 0)

    def test_excerpt(self):
        rc, o = run(EXP, EXP, "--excerpt", "1")
        self.assertEqual(len(o["excerpt"]), 1)

    def test_failing_command(self):
        rc, _ = run(EXP, EXP, cmd="exit 7")
        self.assertEqual(rc, 2)

    def test_timeout(self):
        rc, _ = run(EXP, EXP, "--timeout", "1", cmd="sleep 5")
        self.assertEqual(rc, 2)

    def test_missing_expected(self):
        p = subprocess.run([sys.executable, TOOL, "--expected", "/nope", "--actual-cmd", "true"],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 2)


if __name__ == "__main__":
    unittest.main()
