"""bead_hitl.sh must reuse helpers from lib/bead_common.sh."""
import os
import subprocess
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
