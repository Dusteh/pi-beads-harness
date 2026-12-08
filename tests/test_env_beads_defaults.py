"""Tests for .env defaults and CLI override precedence for BEADS_DB and BEADS_PREFIX."""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DOCKER_STUB = """#!/usr/bin/env bash
set -euo pipefail
printf '%s\\n' "$*" >> "${DOCKER_LOG:?}"
last_arg="${!#:-}"
if [[ "$last_arg" == *"bugs={bugs}"* ]]; then
  echo "bugs=[] revs=[] tasks=[] chores=[]"
fi
exit 0
"""


def _make_workspace(
    tmp: str,
    script_name: str,
    dotenv_text: str | None = None,
) -> tuple[str, str, str]:
    """Create a temp copy of script_name with stub docker in PATH and optional .env."""
    work_dir = os.path.join(tmp, "repo")
    os.makedirs(work_dir, exist_ok=True)
    src_script = os.path.join(REPO_ROOT, script_name)
    dst_script = os.path.join(work_dir, script_name)
    shutil.copy2(src_script, dst_script)

    if script_name == "run-loop.sh":
        os.symlink(os.path.join(REPO_ROOT, "lib"), os.path.join(work_dir, "lib"))
        os.symlink(
            os.path.join(REPO_ROOT, "pi-agent"),
            os.path.join(work_dir, "pi-agent"),
        )

    if dotenv_text is not None:
        with open(os.path.join(work_dir, ".env"), "w", encoding="utf-8") as fh:
            fh.write(dotenv_text)

    bin_dir = os.path.join(tmp, "bin")
    os.makedirs(bin_dir, exist_ok=True)
    docker_bin = os.path.join(bin_dir, "docker")
    with open(docker_bin, "w", encoding="utf-8") as fh:
        fh.write(DOCKER_STUB)
    exec_bits = stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
    os.chmod(docker_bin, os.stat(docker_bin).st_mode | exec_bits)

    docker_log = os.path.join(tmp, "docker.log")
    return dst_script, bin_dir, docker_log


def _run_script(
    script_path: str,
    bin_dir: str,
    docker_log: str,
    args: tuple[str, ...] | list[str],
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("BEADS_DB", "BEADS_PREFIX")
    }
    env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
    env["DOCKER_LOG"] = docker_log
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["bash", script_path, *args],
        check=False,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


def _read_docker_log(docker_log: str) -> str:
    if not os.path.exists(docker_log):
        return ""
    with open(docker_log, encoding="utf-8") as fh:
        return fh.read()


class EnvExampleTest(unittest.TestCase):
    def test_env_example_declares_beads_db_and_prefix(self) -> None:
        with open(os.path.join(REPO_ROOT, ".env.example"), encoding="utf-8") as fh:
            content = fh.read()
        self.assertRegex(content, r"(?m)^BEADS_DB=")
        self.assertRegex(content, r"(?m)^BEADS_PREFIX=")


class BeadsDefaultsTestMixin:
    SCRIPT_NAME: str = ""
    BASE_ARGS: tuple[str, ...] = ()

    def test_dotenv_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script, bin_dir, docker_log = _make_workspace(
                tmp,
                self.SCRIPT_NAME,
                'BEADS_DB="proj_db"\nBEADS_PREFIX=\'pr\'\n',
            )
            res = _run_script(script, bin_dir, docker_log, self.BASE_ARGS)
            self.assertEqual(
                res.returncode, 0, f"stdout={res.stdout}\nstderr={res.stderr}"
            )
            log = _read_docker_log(docker_log)
            self.assertIn("-e BEADS_DB=proj_db", log)
            self.assertIn("-e BEADS_PREFIX=pr", log)

    def test_env_overrides_dotenv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script, bin_dir, docker_log = _make_workspace(
                tmp,
                self.SCRIPT_NAME,
                "BEADS_DB=file_db\nBEADS_PREFIX=file_px\n",
            )
            res = _run_script(
                script,
                bin_dir,
                docker_log,
                self.BASE_ARGS,
                extra_env={"BEADS_DB": "env_db", "BEADS_PREFIX": "env_px"},
            )
            self.assertEqual(
                res.returncode, 0, f"stdout={res.stdout}\nstderr={res.stderr}"
            )
            log = _read_docker_log(docker_log)
            self.assertIn("-e BEADS_DB=env_db", log)
            self.assertIn("-e BEADS_PREFIX=env_px", log)

    def test_cli_overrides_env_and_dotenv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script, bin_dir, docker_log = _make_workspace(
                tmp,
                self.SCRIPT_NAME,
                "BEADS_DB=file_db\nBEADS_PREFIX=file_px\n",
            )
            res = _run_script(
                script,
                bin_dir,
                docker_log,
                [*self.BASE_ARGS, "--db", "cli_db", "--prefix", "cli_px"],
                extra_env={"BEADS_DB": "env_db", "BEADS_PREFIX": "env_px"},
            )
            self.assertEqual(
                res.returncode, 0, f"stdout={res.stdout}\nstderr={res.stderr}"
            )
            log = _read_docker_log(docker_log)
            self.assertIn("-e BEADS_DB=cli_db", log)
            self.assertIn("-e BEADS_PREFIX=cli_px", log)

    def test_fails_loudly_when_both_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script, bin_dir, docker_log = _make_workspace(
                tmp, self.SCRIPT_NAME, dotenv_text=None
            )
            res = _run_script(script, bin_dir, docker_log, self.BASE_ARGS)
            self.assertNotEqual(res.returncode, 0)
            self.assertIn(".env", res.stderr)
            self.assertIn("--db", res.stderr)
            self.assertIn("--prefix", res.stderr)
            self.assertFalse(
                os.path.exists(docker_log),
                "docker should not be invoked when config is missing",
            )

    def test_fails_loudly_when_dotenv_values_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script, bin_dir, docker_log = _make_workspace(
                tmp,
                self.SCRIPT_NAME,
                "BEADS_DB=\nBEADS_PREFIX=\n",
            )
            res = _run_script(script, bin_dir, docker_log, self.BASE_ARGS)
            self.assertNotEqual(res.returncode, 0)
            self.assertIn(".env", res.stderr)
            self.assertIn("--db", res.stderr)
            self.assertIn("--prefix", res.stderr)
            self.assertFalse(
                os.path.exists(docker_log),
                "docker should not be invoked when values are empty",
            )

    def test_fails_loudly_when_prefix_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script, bin_dir, docker_log = _make_workspace(
                tmp,
                self.SCRIPT_NAME,
                "BEADS_DB=only_db\n",
            )
            res = _run_script(script, bin_dir, docker_log, self.BASE_ARGS)
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("BEADS_PREFIX", res.stderr)
            self.assertIn(".env", res.stderr)
            self.assertIn("--prefix", res.stderr)
            self.assertFalse(os.path.exists(docker_log))

    def test_fails_loudly_when_db_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script, bin_dir, docker_log = _make_workspace(
                tmp,
                self.SCRIPT_NAME,
                "BEADS_PREFIX=only_px\n",
            )
            res = _run_script(script, bin_dir, docker_log, self.BASE_ARGS)
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("BEADS_DB", res.stderr)
            self.assertIn(".env", res.stderr)
            self.assertIn("--db", res.stderr)
            self.assertFalse(os.path.exists(docker_log))

    def test_help_works_without_config_and_mentions_dotenv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script, bin_dir, docker_log = _make_workspace(
                tmp, self.SCRIPT_NAME, dotenv_text=None
            )
            res = _run_script(script, bin_dir, docker_log, ["--help"])
            self.assertEqual(res.returncode, 0, f"stderr={res.stderr}")
            self.assertIn(".env", res.stdout)
            self.assertIn("BEADS_DB", res.stdout)
            self.assertIn("BEADS_PREFIX", res.stdout)
            self.assertFalse(os.path.exists(docker_log))


class RunAgentDefaultsTest(BeadsDefaultsTestMixin, unittest.TestCase):
    SCRIPT_NAME = "run-agent.sh"
    BASE_ARGS = ()


class RunLoopDefaultsTest(BeadsDefaultsTestMixin, unittest.TestCase):
    SCRIPT_NAME = "run-loop.sh"
    BASE_ARGS = ("--max", "1")


if __name__ == "__main__":
    unittest.main()
