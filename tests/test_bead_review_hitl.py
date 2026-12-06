import json
import os
import subprocess
import tempfile
import unittest

SCRIPT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "tools", "bead_review.sh")
)

BD_STUB = r'''#!/usr/bin/env bash
echo "bd $*" >> "$STUB_LOG"
case "$1 $2" in
  "label list") echo "$STUB_LABELS" ;;
  "show "*) echo '[{"description":"Manual test (HITL): run it"}]' ;;
  "comments "*) cat "$STUB_COMMENTS" ;;
  "comment "*) printf '%s\n' "$3" > "$STUB_POSTED" ;;
esac
exit 0
'''
FS_STUB = r'''#!/usr/bin/env bash
echo "forgejo-sync $*" >> "$STUB_LOG"
exit 0
'''


class Env:
    def __init__(self, comment, actual_rows="a,b\n1,2\n3,4\n"):
        self.td = tempfile.TemporaryDirectory()
        d = self.td.name
        self.repo = os.path.join(d, "repo")
        os.makedirs(self.repo)
        bindir = os.path.join(d, "bin")
        os.makedirs(bindir)
        self.expected = os.path.join(d, "expected.csv")
        with open(self.expected, "w") as f:
            f.write("a,b\n1,2\n")
        with open(os.path.join(self.repo, "out.csv"), "w") as f:
            f.write(actual_rows)
        self.log = os.path.join(d, "log")
        self.posted = os.path.join(d, "posted")
        comments = os.path.join(d, "comments.json")
        text = "READY FOR REVIEW: x\n" + comment.format(exp=self.expected)
        with open(comments, "w") as f:
            json.dump([{"text": text}], f)
        for name, body in (("bd", BD_STUB), ("forgejo-sync", FS_STUB)):
            p = os.path.join(bindir, name)
            with open(p, "w") as f:
                f.write(body)
            os.chmod(p, 0o755)
        self.env = dict(os.environ, PATH=bindir + os.pathsep + os.environ["PATH"],
                        STUB_LOG=self.log, STUB_COMMENTS=comments,
                        STUB_POSTED=self.posted,
                        STUB_LABELS="hitl-required")

    def run(self, *extra, findings="ok"):
        return subprocess.run(
            ["bash", SCRIPT, "hitl", "x-1", self.repo, "epic/x", findings, *extra],
            capture_output=True, text=True, env=self.env)

    @staticmethod
    def _read(path):
        if not os.path.exists(path):
            return ""
        with open(path) as f:
            return f.read()

    def logtext(self):
        return self._read(self.log)

    def posted_text(self):
        return self._read(self.posted)


GOOD = "HITL-EXPECTED: {exp}\nHITL-ACTUAL-CMD: cat out.csv\n"


class ReviewHitlTest(unittest.TestCase):
    def test_mismatch_refused(self):
        e = Env(GOOD, actual_rows="a,b,c\n1,2,3\n")
        r = e.run()
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertEqual(e.posted_text(), "")
        self.assertNotIn("label add", e.logtext())
        self.assertNotIn("label remove", e.logtext())

    def test_missing_lines_refused(self):
        e = Env("no hitl lines here\n")
        r = e.run()
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertEqual(e.posted_text(), "")
        self.assertNotIn("label add", e.logtext())

    def test_force_warns(self):
        e = Env(GOOD, actual_rows="zzz\n")
        r = e.run("--force")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("⚠ FORCED: output check bypassed", e.posted_text())
        self.assertIn("label add x-1 needs-hitl", e.logtext())

    def test_success_excerpt_and_attach_dedup(self):
        e = Env(GOOD)
        r = e.run("--attach", e.expected)
        self.assertEqual(r.returncode, 0, r.stderr)
        p = e.posted_text()
        self.assertIn("#### Actual output excerpt (re-run by reviewer)", p)
        self.assertIn("cat out.csv", p)
        self.assertIn("3,4", p)
        self.assertIn("Expected rows matched 1/1", p)
        attaches = [
            ln for ln in e.logtext().splitlines()
            if ln.startswith("forgejo-sync attach")
        ]
        self.assertEqual(len(attaches), 1)
        self.assertEqual(attaches[0].count("expected.csv"), 1)

    def test_success_auto_attaches(self):
        e = Env(GOOD)
        r = e.run()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("expected.csv", e.logtext())

    def test_missing_tooling_bypass(self):
        e = Env("no lines\n")
        r = e.run(findings="BLOCKED: MISSING TOOLING (foo)")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Actual output excerpt", e.posted_text())


if __name__ == "__main__":
    unittest.main()
