"""Shared helpers live in tools/lib/bead_common.sh and are sourced by bead_build.sh."""
import os
import subprocess
import tempfile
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

    def test_sync_forgejo_runs_bidirectional_sync_and_fails_fast(self):
        with tempfile.TemporaryDirectory() as td:
            fake = os.path.join(td, "forgejo-sync")
            with open(fake, "w") as fh:
                fh.write(
                    "#!/usr/bin/env bash\n"
                    'echo "ARGS:$*"\n'
                    'if [[ "${FAKE_FAIL:-0}" == "1" ]]; then\n'
                    '  echo "connection refused" >&2\n'
                    "  exit 1\n"
                    "fi\n"
                )
            os.chmod(fake, 0o755)
            base_env = {**os.environ, "PATH": td + os.pathsep + os.environ["PATH"]}

            # Success path: runs `forgejo-sync sync`
            p_ok = bash(f'source "{LIB}" && do_sync=true sync_forgejo', base_env)
            self.assertEqual(p_ok.returncode, 0, p_ok.stderr)
            self.assertIn("ARGS:sync", p_ok.stdout)

            # Disabled path: skips invocation and returns 0
            p_skip = bash(f'source "{LIB}" && do_sync=false sync_forgejo', base_env)
            self.assertEqual(p_skip.returncode, 0, p_skip.stderr)
            self.assertEqual(p_skip.stdout.strip(), "")

            # Failure path: fail-fast non-zero exit + Forgejo-unreachable error
            # on stderr
            p_fail = bash(
                f'set -e; source "{LIB}"; do_sync=true; sync_forgejo; echo AFTER',
                {**base_env, "FAKE_FAIL": "1"},
            )
            self.assertNotEqual(p_fail.returncode, 0)
            self.assertNotIn("AFTER", p_fail.stdout)
            self.assertIn("unreachable", p_fail.stderr.lower())


if __name__ == "__main__":
    unittest.main()
