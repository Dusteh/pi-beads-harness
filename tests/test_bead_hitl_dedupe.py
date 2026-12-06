"""bead_hitl.sh must reuse helpers from lib/bead_common.sh."""
import json
import os
import subprocess
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
LIB = os.path.join(ROOT, "tools", "lib", "bead_common.sh")
HITL = os.path.join(ROOT, "tools", "bead_hitl.sh")


class HitlDedupeTest(unittest.TestCase):
    def test_hitl_sources_common_and_drops_local_defs(self):
        src = open(HITL).read()
        self.assertIn("bead_common.sh", src)
        for fn in ("sync_forgejo", "detect_root_branch"):
            self.assertNotIn(f"\n{fn}() {{", src)

    def test_hitl_has_no_inline_meta_python(self):
        src = open(HITL).read()
        self.assertNotIn("import json, os, re, sys", src)
        self.assertIn("parse_bead_meta", src)

    def test_parse_bead_meta_json_fields(self):
        show = json.dumps([{
            "id": "x-1.2", "title": "T", "parent": "x-1",
            "description": "Repo: o/r\nTarget files: a.py, b.py\nVerify: make t",
        }])
        with tempfile.TemporaryDirectory() as d:
            bd = os.path.join(d, "bd")
            with open(bd, "w") as fh:
                fh.write("#!/usr/bin/env bash\n"
                         "case \"$1\" in show) echo \"$SHOW\";;"
                         " *) echo '[]';; esac\n")
            os.chmod(bd, 0o755)
            env = dict(os.environ, SHOW=show,
                       PATH=d + os.pathsep + os.environ["PATH"])
            p = subprocess.run(
                ["bash", "-c", f'source "{LIB}" && PARSE_BEAD_META_JSON=1 '
                 "parse_bead_meta x-1.2 '[]'"],
                capture_output=True, text=True, env=env, check=False)
        meta = json.loads(p.stdout)
        self.assertEqual(meta["repo"], "o/r")
        self.assertEqual(meta["parent_branch"], "epic/x-1")
        self.assertEqual(meta["parent_epic"], "x-1")
        self.assertEqual(meta["target_files"], "a.py, b.py")
        self.assertEqual(meta["verify_cmd"], "make t")
        self.assertEqual(meta["title"], "T")

    def test_parse_bead_meta_fails_on_missing_bead(self):
        p = subprocess.run(
            ["bash", "-c", f'bd(){{ echo "[]"; }}; source "{LIB}"; '
             "parse_bead_meta nope '[]'"],
            capture_output=True, text=True, check=False)
        self.assertNotEqual(p.returncode, 0)

    def test_sync_forgejo_honors_no_sync(self):
        script = (
            'd=$(mktemp -d); printf "#!/bin/sh\\necho CALLED\\n" > $d/forgejo-sync; '
            f'chmod +x $d/forgejo-sync; PATH=$d:$PATH; source "{LIB}"; '
            "do_sync=false; sync_forgejo; echo ---; do_sync=true; sync_forgejo"
        )
        p = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
        self.assertEqual(p.stdout.split("---")[0].strip(), "")
        self.assertIn("CALLED", p.stdout.split("---")[1])


if __name__ == "__main__":
    unittest.main()
