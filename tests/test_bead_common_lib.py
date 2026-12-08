"""Shared helpers live in tools/lib/bead_common.sh and are sourced by bead_build.sh."""
import os
import subprocess
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
LIB = os.path.join(ROOT, "tools", "lib", "bead_common.sh")
BUILD = os.path.join(ROOT, "tools", "bead_build.sh")
FUNCS = ("sync_forgejo", "parse_bead_meta", "detect_root_branch")


def bash(script, env=None):
    return subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, env=env
    )


class CommonLibTest(unittest.TestCase):
    def test_lib_defines_helpers(self):
        for fn in FUNCS:
            p = bash(f'source "{LIB}" && declare -F {fn}')
            self.assertEqual(p.returncode, 0, f"{fn}: {p.stderr}")

    def test_build_no_longer_defines_helpers(self):
        with open(BUILD) as fh:
            src = fh.read()
        for fn in FUNCS:
            self.assertNotIn(f"\n{fn}() {{", src)
        self.assertIn("bead_common.sh", src)

    def test_root_branch_env_override_and_fallback(self):
        p = bash(f'source "{LIB}" && ROOT_BRANCH=foo detect_root_branch /nonexistent')
        self.assertEqual(p.stdout.strip(), "foo")
        env = {k: v for k, v in os.environ.items() if k != "ROOT_BRANCH"}
        p = bash(f'source "{LIB}" && detect_root_branch /nonexistent', env)
        self.assertEqual(p.stdout.strip(), "base")


if __name__ == "__main__":
    unittest.main()
