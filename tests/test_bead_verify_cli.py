import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SCRIPT = os.path.join(REPO_ROOT, "tools", "bead_verify.sh")
TOOLS_LIB = os.path.join(REPO_ROOT, "tools", "lib")


BD_STUB_PY = """#!/usr/bin/env python3
import json
import os
import sys

state_path = os.environ["BD_STUB_STATE"]
log_path = os.environ["BD_STUB_LOG"]

with open(state_path, "r", encoding="utf-8") as fh:
    issues = json.load(fh)

args = sys.argv[1:]
if not args:
    sys.exit(2)

cmd = args[0]
if cmd == "list":
    if "--status=open" in args:
        out = [i for i in issues if i.get("status", "open") != "closed"]
    else:
        out = issues
    print(json.dumps(out))
    sys.exit(0)

if cmd == "show" and len(args) >= 2:
    bead_id = args[1]
    matched = [i for i in issues if i.get("id") == bead_id]
    print(json.dumps(matched))
    sys.exit(0)

if cmd == "update" and len(args) >= 2:
    bead_id = args[1]
    if "--description" not in args:
        sys.exit(2)
    idx = args.index("--description")
    if idx + 1 >= len(args):
        sys.exit(2)
    new_desc = args[idx + 1]
    updated = False
    for issue in issues:
        if issue.get("id") == bead_id:
            issue["description"] = new_desc
            updated = True
    if not updated:
        sys.exit(1)
    with open(state_path, "w", encoding="utf-8") as fh:
        json.dump(issues, fh)
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"id": bead_id, "description": new_desc}) + "\\n")
    sys.exit(0)

sys.stderr.write(f"unsupported stub command: {args}\\n")
sys.exit(2)
"""


class BeadVerifyCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.bin_dir = os.path.join(self.root, "bin")
        self.repo_dir = os.path.join(self.root, "repo")
        self.state_path = os.path.join(self.root, "issues.json")
        self.log_path = os.path.join(self.root, "updates.jsonl")
        os.makedirs(self.bin_dir)
        os.makedirs(os.path.join(self.repo_dir, "src"))
        with open(
            os.path.join(self.repo_dir, "src", "app.py"), "w", encoding="utf-8"
        ) as fh:
            fh.write("def add(a, b):\n    return a + b\n")
        bd_path = os.path.join(self.bin_dir, "bd")
        with open(bd_path, "w", encoding="utf-8") as fh:
            fh.write(BD_STUB_PY)
        os.chmod(bd_path, os.stat(bd_path).st_mode | stat.S_IEXEC)

    def tearDown(self):
        self.tmp.cleanup()

    def _set_issues(self, issues):
        with open(self.state_path, "w", encoding="utf-8") as fh:
            json.dump(issues, fh)
        if os.path.exists(self.log_path):
            os.remove(self.log_path)

    def _read_updates(self):
        if not os.path.exists(self.log_path):
            return []
        with open(self.log_path, "r", encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def _run_cli(self, *args, script_path=SCRIPT):
        env = os.environ.copy()
        env["PATH"] = f"{self.bin_dir}:{env.get('PATH', '')}"
        env["BD_STUB_STATE"] = self.state_path
        env["BD_STUB_LOG"] = self.log_path
        return subprocess.run(
            ["bash", script_path, *args],
            capture_output=True,
            text=True,
            env=env,
        )

    def test_check_open_clean_exits_0(self):
        self._set_issues([
            {
                "id": "b-1",
                "status": "open",
                "title": "Valid bead",
                "description": (
                    "Target files:\n- src/app.py\n\n"
                    'Verify: ruff check --config "lint.mccabe.max-complexity=15" '
                    "src/app.py\n"
                ),
            },
            {
                "id": "b-closed",
                "status": "closed",
                "title": "Closed legacy bead",
                "description": "Verify: ruff check --max-complexity 15 src/app.py\n",
            },
        ])
        res = self._run_cli("--check-open")
        self.assertEqual(res.returncode, 0, msg=res.stdout + res.stderr)

    def test_check_open_invalid_exits_2_and_reports_ids_and_reasons(self):
        self._set_issues([
            {
                "id": "b-ok",
                "status": "open",
                "title": "Clean",
                "description": "Verify: true\n",
            },
            {
                "id": "b-flag",
                "status": "open",
                "title": "Bad ruff flag",
                "description": (
                    "Verify: ruff check --select=C901 "
                    "--max-complexity 15 src/app.py\n"
                ),
            },
            {
                "id": "b-dir",
                "status": "open",
                "title": "Dir scoped ruff",
                "description": (
                    "Target files:\n- src/app.py\n\n"
                    "Verify: ruff check .\n"
                ),
            },
        ])
        res = self._run_cli("--check-open")
        combined = res.stdout + res.stderr
        self.assertEqual(res.returncode, 2, msg=combined)
        self.assertIn("b-flag", combined)
        self.assertIn("--max-complexity", combined)
        self.assertIn("b-dir", combined)
        self.assertIn("Directory-scoped", combined)
        self.assertNotIn("b-ok", combined)

    def test_fix_open_rewrites_fixable_beads_via_bd_update(self):
        self._set_issues([
            {
                "id": "b-fix",
                "status": "open",
                "title": "Fixable ruff flag",
                "description": (
                    "Goal:\nKeep --max-complexity 15 in prose untouched.\n\n"
                    "Target files:\n- src/app.py\n\n"
                    "Verify: ruff check --select=C901 --max-complexity 15 src/app.py\n"
                ),
            },
            {
                "id": "b-clean",
                "status": "open",
                "title": "Already valid",
                "description": "Verify: true\n",
            },
            {
                "id": "b-closed",
                "status": "closed",
                "title": "Closed bead",
                "description": "Verify: ruff check --max-complexity 12 src/app.py\n",
            },
        ])
        res = self._run_cli("--fix-open")
        self.assertEqual(res.returncode, 0, msg=res.stdout + res.stderr)
        self.assertIn("b-fix", res.stdout)
        self.assertNotIn("b-clean", res.stdout)
        self.assertNotIn("b-closed", res.stdout)

        updates = self._read_updates()
        self.assertEqual(len(updates), 1)
        self.assertEqual(updates[0]["id"], "b-fix")
        self.assertIn(
            "Verify: ruff check --select=C901 "
            '--config "lint.mccabe.max-complexity=15" src/app.py',
            updates[0]["description"],
        )
        self.assertIn(
            "Keep --max-complexity 15 in prose untouched.",
            updates[0]["description"],
        )

        check_res = self._run_cli("--check-open")
        self.assertEqual(
            check_res.returncode, 0, msg=check_res.stdout + check_res.stderr
        )

    def test_fix_open_no_changes_exits_0_without_updates(self):
        self._set_issues([
            {
                "id": "b-1",
                "status": "open",
                "title": "Clean",
                "description": "Verify: true\n",
            },
        ])
        res = self._run_cli("--fix-open")
        self.assertEqual(res.returncode, 0, msg=res.stdout + res.stderr)
        self.assertEqual(self._read_updates(), [])

    def test_fix_open_does_not_update_unfixable_bead(self):
        self._set_issues([
            {
                "id": "b-dir",
                "status": "open",
                "title": "Dir scoped ruff",
                "description": (
                    "Target files:\n- src/app.py\n\n"
                    "Verify: ruff check .\n"
                ),
            },
        ])
        res = self._run_cli("--fix-open")
        self.assertEqual(res.returncode, 0, msg=res.stdout + res.stderr)
        self.assertEqual(self._read_updates(), [])

    def test_single_bead_preflight_valid_exits_0(self):
        self._set_issues([
            {
                "id": "b-1",
                "status": "open",
                "title": "Valid",
                "description": "Target files:\n- src/app.py\n\nVerify: true\n",
            },
        ])
        res = self._run_cli("b-1", "--repo-dir", self.repo_dir)
        self.assertEqual(res.returncode, 0, msg=res.stdout + res.stderr)

    def test_single_bead_preflight_invalid_flag_exits_2(self):
        self._set_issues([
            {
                "id": "b-1",
                "status": "open",
                "title": "Invalid flag",
                "description": "Verify: ruff check --max-complexity=15 src/app.py\n",
            },
        ])
        res = self._run_cli("b-1", "--repo-dir", self.repo_dir)
        self.assertEqual(res.returncode, 2, msg=res.stdout + res.stderr)
        self.assertIn("--max-complexity", res.stderr)
        self.assertIn('--config "lint.mccabe.max-complexity=15"', res.stderr)

    def test_single_bead_preflight_directory_scope_exits_2(self):
        self._set_issues([
            {
                "id": "b-1",
                "status": "open",
                "title": "Dir scoped",
                "description": "Target files:\n- src/app.py\n\nVerify: ruff check .\n",
            },
        ])
        res = self._run_cli("b-1", "--repo-dir", self.repo_dir)
        self.assertEqual(res.returncode, 2, msg=res.stdout + res.stderr)
        self.assertIn("Directory-scoped", res.stderr)

    def test_conflicting_cli_flags_exit_2(self):
        self._set_issues([])
        res_both = self._run_cli("--check-open", "--fix-open")
        self.assertEqual(res_both.returncode, 2, msg=res_both.stdout + res_both.stderr)
        res_with_id = self._run_cli("--check-open", "b-1")
        self.assertEqual(
            res_with_id.returncode, 2, msg=res_with_id.stdout + res_with_id.stderr
        )

    def test_installed_layout_resolves_lib_relative_to_script_dir(self):
        install_bin = os.path.join(self.root, "installed_bin")
        install_lib = os.path.join(install_bin, "lib")
        os.makedirs(install_lib)
        installed_script = os.path.join(install_bin, "bead-verify")
        shutil.copy2(SCRIPT, installed_script)
        for name in ("bead_workspace.sh", "verify_preflight.py"):
            shutil.copy2(os.path.join(TOOLS_LIB, name), os.path.join(install_lib, name))

        self._set_issues([
            {
                "id": "b-bad",
                "status": "open",
                "title": "Bad",
                "description": "Verify: ruff check --max-complexity 10 src/app.py\n",
            },
        ])
        res = self._run_cli("--check-open", script_path=installed_script)
        combined = res.stdout + res.stderr
        self.assertEqual(res.returncode, 2, msg=combined)
        self.assertIn("b-bad", combined)


if __name__ == "__main__":
    unittest.main()
