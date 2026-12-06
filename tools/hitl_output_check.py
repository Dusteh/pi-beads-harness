#!/usr/bin/env python3
"""hitl-output-check: compare raw artifact output to an expected fixture.

Exit codes: 0 match, 3 mismatch, 2 usage/command failure.
"""
import argparse
import csv
import json
import os
import subprocess
import sys


def fail(msg):
    print(json.dumps({"ok": False, "error": msg}))
    sys.exit(2)


def delimiter(path, first_line):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".tsv":
        return "\t"
    if ext == ".csv":
        return ","
    try:
        return csv.Sniffer().sniff(first_line, delimiters=",\t;|").delimiter
    except csv.Error:
        return None


def split_header(line, delim):
    if delim is None:
        return line
    return next(csv.reader([line], delimiter=delim), [])


def lines_of(text):
    return [ln for ln in text.splitlines() if ln.strip() != ""]


def compare(expected_text, actual_text, path, ordered, excerpt_n):
    exp = lines_of(expected_text)
    act = lines_of(actual_text)
    delim = delimiter(path, exp[0]) if exp else None
    h_exp = split_header(exp[0], delim) if exp else []
    h_act = split_header(act[0], delim) if act else []
    exp_rows, act_rows = exp[1:], act[1:]
    if ordered:
        pos, missing = 0, []
        for r in exp_rows:
            try:
                pos = act_rows.index(r, pos) + 1
            except ValueError:
                missing.append(r)
    else:
        missing = [r for r in exp_rows if r not in set(act_rows)]
    return {
        "ok": h_exp == h_act and not missing,
        "header_expected": h_exp,
        "header_actual": h_act,
        "missing_rows": missing,
        "matched": len(exp_rows) - len(missing),
        "total": len(exp_rows),
        "excerpt": act_rows[:excerpt_n],
    }


def main(argv=None):
    ap = argparse.ArgumentParser(prog="hitl-output-check")
    ap.add_argument("--expected", required=True)
    ap.add_argument("--actual-cmd", required=True)
    ap.add_argument("--cwd")
    ap.add_argument("--ordered", action="store_true")
    ap.add_argument("--excerpt", type=int, default=5)
    ap.add_argument("--timeout", type=int, default=600)
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        sys.exit(2 if e.code else 0)
    try:
        with open(a.expected, encoding="utf-8", newline="") as f:
            expected = f.read()
    except OSError as e:
        fail("cannot read expected: %s" % e)
    try:
        p = subprocess.run(a.actual_cmd, shell=True, cwd=a.cwd, capture_output=True,
                           text=True, timeout=a.timeout)
    except subprocess.TimeoutExpired:
        fail("actual-cmd timed out after %ss" % a.timeout)
    except OSError as e:
        fail("actual-cmd failed: %s" % e)
    if p.returncode != 0:
        fail("actual-cmd exited %d: %s" % (p.returncode, p.stderr.strip()[-500:]))
    res = compare(expected, p.stdout, a.expected, a.ordered, a.excerpt)
    print(json.dumps(res))
    sys.exit(0 if res["ok"] else 3)


if __name__ == "__main__":
    main()
