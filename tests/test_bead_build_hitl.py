import os
import subprocess
import tempfile
import unittest

SCRIPT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "tools", "bead_build.sh")
)

BD_STUB = r'''#!/usr/bin/env bash
echo "bd $*" >> "$STUB_LOG"
case "$1 $2" in
  "label list") cat "$STUB_LABELS" ;;
  "label add") echo "$4" >> "$STUB_LABELS" ;;
  "label remove") : ;;
esac
exit 0
'''


class Env:
    def __init__(self, labels):
        self.td = tempfile.TemporaryDirectory()
        d = self.td.name
        self.repo = os.path.join(d, "repo")
        bindir = os.path.join(d, "bin")
        os.makedirs(bindir)
        subprocess.run(["git", "init", "-q", "-b", "bead/x-1", self.repo], check=True)
        for k, v in (("user.email", "a@b"), ("user.name", "t")):
            subprocess.run(["git", "-C", self.repo, "config", k, v], check=True)
        with open(os.path.join(self.repo, "README"), "w") as f:
            f.write("r\n")
        subprocess.run(["git", "-C", self.repo, "add", "."], check=True)
        subprocess.run(["git", "-C", self.repo, "commit", "-qm", "init"], check=True)
        self.base = subprocess.run(["git", "-C", self.repo, "rev-parse", "HEAD"],
                                   capture_output=True, text=True).stdout.strip()
        with open(os.path.join(self.repo, "new.txt"), "w") as f:
            f.write("change\n")
        self.expected = os.path.join(d, "expected.csv")
        with open(self.expected, "w") as f:
            f.write("a,b\n1,2\n")
        self.actual = os.path.join(d, "actual.csv")
        self.log = os.path.join(d, "log")
        self.labels = os.path.join(d, "labels")
        with open(self.labels, "w") as f:
            f.write("\n".join(labels) + "\n")
        bd = os.path.join(bindir, "bd")
        with open(bd, "w") as f:
            f.write(BD_STUB)
        os.chmod(bd, 0o755)
        self.env = dict(os.environ, PATH=bindir + os.pathsep + os.environ["PATH"],
                        STUB_LOG=self.log, STUB_LABELS=self.labels)

    def set_actual(self, text):
        with open(self.actual, "w") as f:
            f.write(text)

    def submit(self, *extra):
        return subprocess.run(
            ["bash", SCRIPT, "submit", "x-1", self.repo, "epic/x", "sum",
             *extra, "--", "new.txt"],
            capture_output=True, text=True, env=self.env)

    def head(self):
        return subprocess.run(["git", "-C", self.repo, "rev-parse", "HEAD"],
                              capture_output=True, text=True).stdout.strip()

    def logtext(self):
        if not os.path.exists(self.log):
            return ""
        with open(self.log) as f:
            return f.read()


class T(unittest.TestCase):
    def make(self, labels):
        e = Env(labels)
        self.addCleanup(e.td.cleanup)
        return e

    def test_missing_flags_refused(self):
        e = self.make(["in-progress", "hitl-required"])
        p = e.submit()
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertEqual(e.head(), e.base)
        self.assertNotIn("comment", e.logtext())

    def test_mismatch_refused(self):
        e = self.make(["in-progress", "hitl-required"])
        e.set_actual("a,b,c\n1,2,3\n")
        p = e.submit("--expected", e.expected, "--actual-cmd", "cat " + e.actual)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('"ok": false', p.stdout + p.stderr)
        self.assertEqual(e.head(), e.base)
        self.assertNotIn("label add", e.logtext())
        self.assertNotIn("comment", e.logtext())

    def test_match_records_lines(self):
        e = self.make(["in-progress", "hitl-required"])
        e.set_actual("a,b\n1,2\n3,4\n")
        cmd = "cat " + e.actual
        p = e.submit("--expected", e.expected, "--actual-cmd", cmd)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotEqual(e.head(), e.base)
        log = e.logtext()
        self.assertIn("HITL-EXPECTED: " + e.expected, log)
        self.assertIn("HITL-ACTUAL-CMD: " + cmd, log)

    def test_non_hitl_unchanged(self):
        e = self.make(["in-progress"])
        p = e.submit()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn("HITL-EXPECTED", e.logtext())
        self.assertNotEqual(e.head(), e.base)


if __name__ == "__main__":
    unittest.main()
