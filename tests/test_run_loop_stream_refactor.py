import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "lib"))
import run_loop_stream as s  # noqa: E402


class StreamTests(unittest.TestCase):
    def test_subagent_summary(self):
        p = {"details": {"kind": "pi-subagent", "results": [{
            "agent": "a", "usage": {"turns": 2, "input": 3000},
            "messages": [{"role": "assistant", "content": [
                {"type": "toolCall", "name": "read", "arguments": "x"}]}]}]}}
        self.assertEqual(s.subagent_summary(p), "a t=2 ctx=3k read x")

    def test_subagent_summary_not_subagent(self):
        self.assertEqual(s.subagent_summary({"details": {"kind": "x"}}), "")

    def test_handle_event_end_resets(self):
        hb = s.Heartbeat()
        ev = {"type": "tool_execution_end", "toolName": "t", "result": "r"}
        self.assertEqual(s.handle_event(ev, "00", hb, "old"), "")


if __name__ == "__main__":
    unittest.main()
