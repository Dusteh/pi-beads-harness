#!/usr/bin/env bash
set -euo pipefail

_bead_dir="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
# shellcheck source=lib/bead_workspace.sh disable=SC1091
source "${_bead_dir}/lib/bead_workspace.sh"

usage() {
  echo "Usage: bead-verify <bead-id> [--repo-dir <path>]"
}

if [[ $# -lt 1 || "$1" == "-h" || "$1" == "--help" ]]; then
  usage
  exit 0
fi

id=""
repo_dir_arg=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --repo-dir)
      if [[ $# -lt 2 ]]; then
        echo "ERROR: --repo-dir requires an argument" >&2
        exit 2
      fi
      repo_dir_arg="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      if [[ -z "$id" ]]; then
        id="$1"
      else
        echo "ERROR: unexpected argument '$1'" >&2
        usage >&2
        exit 2
      fi
      shift
      ;;
  esac
done

if [[ -z "$id" ]]; then
  usage >&2
  exit 2
fi

bd_json="$(bd show "$id" --json 2>/dev/null || true)"
meta="$(python3 -c '
import json, re, sys
s = sys.stdin.read()
i = s.find("[")
if i == -1:
    sys.exit(0)
items = json.loads(s[i:])
desc = (items[0].get("description") or "") if items else ""
mv = re.search(r"^Verify:\s*(.+)$", desc, re.MULTILINE)
mr = re.search(r"^Repo:\s*([A-Za-z0-9_.:/@-]+)", desc, re.MULTILINE)
print(mv.group(1).strip() if mv else "")
print(mr.group(1).rstrip("/") if mr else "")
' <<< "$bd_json")"

verify_cmd="$(sed -n '1p' <<< "$meta")"
repo_spec="$(sed -n '2p' <<< "$meta")"

if [[ -z "$verify_cmd" ]]; then
  echo "ERROR: No 'Verify:' line found in bead '$id'." >&2
  exit 2
fi

run_dir="$PWD"
if [[ -n "$repo_dir_arg" ]]; then
  if [[ ! -d "$repo_dir_arg" ]]; then
    echo "ERROR: --repo-dir '$repo_dir_arg' does not exist." >&2
    exit 2
  fi
  run_dir="$repo_dir_arg"
elif [[ -n "$repo_spec" ]]; then
  repo_name="$(basename "${repo_spec%.git}")"
  ws_dir="$(bead_ws_lookup build "$id" 2>/dev/null || bead_ws_lookup review "$id" 2>/dev/null || true)"
  if [[ -n "$ws_dir" && -d "${ws_dir}/${repo_name}/.git" ]]; then
    run_dir="${ws_dir}/${repo_name}"
  else
    toplevel="$(git rev-parse --show-toplevel 2>/dev/null || true)"
    if [[ -n "$toplevel" && "$(basename "$toplevel")" == "$repo_name" ]]; then
      run_dir="$toplevel"
    elif [[ -d "./${repo_name}/.git" ]]; then
      run_dir="./${repo_name}"
    fi
  fi
fi

preflight_rc=0
python3 - "$verify_cmd" "$run_dir" 3<<< "$bd_json" <<'PY' || preflight_rc=$?
import json
import os
import re
import shlex
import sys

verify_cmd = sys.argv[1]
run_dir = sys.argv[2]
with os.fdopen(3, "r", encoding="utf-8") as fh:
    raw_json = fh.read()

desc = ""
idx = raw_json.find("[")
if idx != -1:
    try:
        items = json.loads(raw_json[idx:])
        desc = (items[0].get("description") or "") if items else ""
    except json.JSONDecodeError:
        desc = ""


def extract_target_files(text, base_dir):
    section_re = re.compile(r"^\s*(?:[A-Z][A-Za-z0-9 ()/_-]*:|#)")
    header_re = re.compile(r"^\s*Target files:[ \t]*(.*)$", re.IGNORECASE)
    collecting = False
    raw_items = []
    for line in text.splitlines():
        if not collecting:
            m = header_re.match(line)
            if m:
                collecting = True
                inline = m.group(1).strip()
                if inline:
                    raw_items.extend(part.strip() for part in inline.split(","))
            continue
        if not line.strip():
            continue
        if section_re.match(line):
            break
        raw_items.append(line.strip())

    files = []
    for item in raw_items:
        cleaned = re.sub(r"^(?:[-*•]+|\d+[.)])\s*", "", item).strip()
        if not cleaned:
            continue
        tok = cleaned.split()[0].strip("`'\",;:")
        if not tok or tok.lower() in ("none", "n/a", "tbd"):
            continue
        if tok in (".", "..") or tok.endswith("/") or "*" in tok or "?" in tok:
            continue
        full = os.path.join(base_dir, tok)
        if os.path.isdir(full):
            continue
        base = os.path.basename(tok)
        if (
            ("." in base and not base.startswith("."))
            or os.path.isfile(full)
            or "/" in tok
        ):
            files.append(tok)
    return files


def split_commands(cmd):
    try:
        lexer = shlex.shlex(cmd, posix=True, punctuation_chars=";&|()")
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        tokens = cmd.split()
    seps = {"&&", "||", ";", "|", "&", "(", ")"}
    segments = []
    cur = []
    for tok in tokens:
        if tok in seps:
            if cur:
                segments.append(cur)
                cur = []
        else:
            cur.append(tok)
    if cur:
        segments.append(cur)
    return segments


def extract_ruff_args(seg):
    env_re = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
    i = 0
    while i < len(seg) and env_re.match(seg[i]):
        i += 1
    if i >= len(seg):
        return None
    cmd = os.path.basename(seg[i])
    if cmd == "ruff":
        return seg[i + 1 :]
    if cmd.startswith("python") and i + 2 < len(seg) and seg[i + 1] == "-m" and seg[i + 2] == "ruff":
        return seg[i + 3 :]
    if cmd in ("uv", "poetry") and i + 2 < len(seg) and seg[i + 1] == "run" and os.path.basename(seg[i + 2]) == "ruff":
        return seg[i + 3 :]
    return None


VALUE_OPTS = {
    "-c", "--config",
    "-o", "--output-file",
    "--select", "--extend-select",
    "--ignore", "--extend-ignore",
    "--fixable", "--unfixable",
    "--extend-fixable", "--extend-safe-fixes", "--extend-unsafe-fixes",
    "--per-file-ignores", "--extend-per-file-ignores",
    "--exclude", "--extend-exclude",
    "--target-version", "--line-length",
    "--output-format", "--cache-dir",
    "--stdin-filename", "--rule",
}


def check_ruff_args(ruff_args, target_files, base_dir):
    for i, tok in enumerate(ruff_args):
        if tok == "--":
            break
        if tok.startswith("--max-complexity="):
            val = tok.split("=", 1)[1] or "15"
            print(
                f"ERROR: [bead-verify] Invalid ruff flag '--max-complexity' in Verify:. "
                f'Use --config "lint.mccabe.max-complexity={val}" instead.',
                file=sys.stderr,
            )
            sys.exit(2)
        if tok == "--max-complexity":
            val = (
                ruff_args[i + 1]
                if i + 1 < len(ruff_args) and not ruff_args[i + 1].startswith("-")
                else "15"
            )
            print(
                f"ERROR: [bead-verify] Invalid ruff flag '--max-complexity' in Verify:. "
                f'Use --config "lint.mccabe.max-complexity={val}" instead.',
                file=sys.stderr,
            )
            sys.exit(2)

    if not target_files or not ruff_args or ruff_args[0] != "check":
        return

    paths = []
    i = 1
    after_dd = False
    while i < len(ruff_args):
        tok = ruff_args[i]
        if after_dd:
            paths.append(tok)
            i += 1
            continue
        if tok == "--":
            after_dd = True
            i += 1
            continue
        if tok in VALUE_OPTS:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        paths.append(tok)
        i += 1

    for p in paths:
        if p in (".", "..") or p.endswith("/") or os.path.isdir(os.path.join(base_dir, p)):
            print(
                f"ERROR: [bead-verify] Directory-scoped 'ruff check' target '{p}' is not allowed "
                f"when Target files: lists specific files. Scope 'ruff check' to the Target files instead.",
                file=sys.stderr,
            )
            sys.exit(2)


target_files = extract_target_files(desc, run_dir)
for segment in split_commands(verify_cmd):
    ruff_args = extract_ruff_args(segment)
    if ruff_args is not None:
        check_ruff_args(ruff_args, target_files, run_dir)
PY
if [[ "$preflight_rc" -ne 0 ]]; then
  exit "$preflight_rc"
fi

echo "=== [bead-verify] $id (cwd=$run_dir): $verify_cmd ==="
if [[ "$verify_cmd" == *gradle* ]]; then
  out_log="$(mktemp)"
  trap 'rm -f "$out_log"' EXIT
  set +e
  (cd "$run_dir" && bash -lc "$verify_cmd") 2>&1 | tee "$out_log"
  rc="${PIPESTATUS[0]}"
  set -e
  if [[ "$rc" -eq 0 ]] && grep -qE 'Task :.*test UP-TO-DATE' "$out_log"; then
    echo "WARNING: [bead-verify] Gradle reported test task UP-TO-DATE (tests may not have executed). Add --rerun-tasks or cleanTest to Verify:." >&2
  fi
  exit "$rc"
fi
(cd "$run_dir" && bash -lc "$verify_cmd")
