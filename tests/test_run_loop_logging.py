"""run-loop.sh: write_run_record persists per-subagent run records."""
import json
import os
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "lib", "run_loop_watch.sh")


def call(tmp, log_text, flag_text=None, make_log=True):
    log = os.path.join(tmp, "cycle.log")
    flag = os.path.join(tmp, "flag")
    if make_log:
        with open(log, "w") as fh:
            fh.write(log_text)
    if flag_text:
        with open(flag, "w") as fh:
            fh.write(flag_text)
    out = os.path.join(tmp, "runs")
    script = (
        'eval "$(sed -n "/^write_run_record() {/,/^}/p" "$SCRIPT")"\n'
        'write_run_record c1 bead-9 2026-01-01T00:00:00Z '
        '2026-01-01T00:05:00Z 7 "$LOG" "$FLAG"\n'
    )
    subprocess.run(["bash", "-c", script], check=True,
                   env={**os.environ, "SCRIPT": SCRIPT, "LOG": log, "FLAG": flag,
                        "RUN_RECORD_DIR": out})
    with open(os.path.join(out, "c1.json")) as fh:
        return json.load(fh)


class RunRecordTest(unittest.TestCase):
    def test_record_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            rec = call(tmp, "[10:00:00] -> bash ls\n[10:00:01] <- bash (ok): x\n"
                            "[10:00:02] -> read file.py\n", "idle (900s >= 900s)")
            self.assertEqual(rec["container"], "c1")
            self.assertEqual(rec["bead_id"], "bead-9")
            self.assertEqual(rec["start"], "2026-01-01T00:00:00Z")
            self.assertEqual(rec["end"], "2026-01-01T00:05:00Z")
            self.assertEqual(rec["exit_code"], 7)
            self.assertEqual(rec["last_tool_call"], "read file.py")
            self.assertTrue(rec["timeout"].startswith("idle"))
            self.assertTrue(rec["transcript"].endswith("cycle.log"))

    def test_missing_log_and_no_tool_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            rec = call(tmp, "", make_log=False)
            self.assertEqual(rec["last_tool_call"], "")
            self.assertEqual(rec["timeout"], "")


if __name__ == "__main__":
    unittest.main()
