"""Pure Verify: preflight validation, open-bead audit, and flag migration."""

from __future__ import annotations

import os
import re
import shlex
from typing import Any, Callable

SECTION_RE = re.compile(r"^\s*(?:[A-Z][A-Za-z0-9 ()/_-]*:|#)")
TARGET_HEADER_RE = re.compile(r"^\s*Target files:[ \t]*(.*)$", re.IGNORECASE)
VERIFY_HEADER_RE = re.compile(r"^([ \t]*Verify:[ \t]*)(.*)$")
FENCE_OPEN_RE = re.compile(r"^\s*```[A-Za-z0-9_+-]*\s*$")
FENCE_CLOSE_RE = re.compile(r"^\s*```\s*$")
ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
MAX_COMPLEXITY_RE = re.compile(
    r"(?<!\S)--max-complexity(?:=([A-Za-z0-9_.-]*)|[ \t]+([0-9]+)|(?=[ \t]+-|[ \t]*$))"
)
DOUBLE_DASH_RE = re.compile(r"(?:^|[ \t])--(?=[ \t]|$)")

SHELL_SEPS = {"&&", "||", ";", "|", "&", "(", ")"}
VALUE_OPTS = frozenset({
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
})


def _strip_wrapping_backticks(cmd: str) -> str:
    cmd = cmd.strip()
    if len(cmd) >= 2 and cmd[0] == "`" and cmd[-1] == "`" and "`" not in cmd[1:-1]:
        return cmd[1:-1].strip()
    return cmd


def _collect_verify_lines(
    lines: list[str], start: int, in_fence: bool, parts: list[str]
) -> bool:
    for line in lines[start:]:
        if in_fence:
            if FENCE_CLOSE_RE.match(line):
                break
            parts.append(line.rstrip())
            continue
        stripped = line.strip()
        if not stripped:
            if parts:
                break
            continue
        if not parts and FENCE_OPEN_RE.match(stripped):
            in_fence = True
        elif SECTION_RE.match(line):
            break
        else:
            parts.append(stripped)
    return in_fence


def extract_verify_cmd(desc: str) -> str:
    """Extract the Verify: command string from a bead description."""
    if not desc:
        return ""
    lines = desc.splitlines()
    for idx, line in enumerate(lines):
        match = VERIFY_HEADER_RE.match(line)
        if not match:
            continue
        inline = match.group(2).strip()
        in_fence = bool(FENCE_OPEN_RE.match(inline))
        parts = [] if (in_fence or not inline) else [inline]
        in_fence = _collect_verify_lines(lines, idx + 1, in_fence, parts)
        cmd = "\n".join(parts).strip() if in_fence else " ".join(parts).strip()
        return _strip_wrapping_backticks(cmd)
    return ""


def _is_specific_target_file(tok: str, base_dir: str | None) -> bool:
    if not tok or tok.lower() in ("none", "n/a", "tbd"):
        return False
    if tok in (".", "..") or tok.endswith("/") or "*" in tok or "?" in tok:
        return False
    full = os.path.join(base_dir, tok) if base_dir else ""
    if base_dir and os.path.isdir(full):
        return False
    base = os.path.basename(tok)
    return (
        ("." in base and not base.startswith("."))
        or bool(base_dir and os.path.isfile(full))
        or "/" in tok
    )


def extract_target_files(desc: str, base_dir: str | None = None) -> list[str]:
    """Extract specific file paths listed under Target files: in a description."""
    collecting = False
    raw_items: list[str] = []
    for line in desc.splitlines():
        if not collecting:
            match = TARGET_HEADER_RE.match(line)
            if match:
                collecting = True
                inline = match.group(1).strip()
                if inline:
                    raw_items.extend(part.strip() for part in inline.split(","))
            continue
        if not line.strip():
            continue
        if SECTION_RE.match(line):
            break
        raw_items.append(line.strip())

    files: list[str] = []
    for item in raw_items:
        cleaned = re.sub(r"^(?:[-*•]+|\d+[.)])\s*", "", item).strip()
        if not cleaned:
            continue
        tok = cleaned.split()[0].strip("`'\",;:")
        if _is_specific_target_file(tok, base_dir):
            files.append(tok)
    return files


def split_commands(cmd: str) -> list[list[str]]:
    """Split a compound shell command string into tokenized command segments."""
    try:
        lexer = shlex.shlex(cmd, posix=True, punctuation_chars=";&|()")
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        tokens = cmd.split()
    segments: list[list[str]] = []
    cur: list[str] = []
    for tok in tokens:
        if tok in SHELL_SEPS:
            if cur:
                segments.append(cur)
                cur = []
        else:
            cur.append(tok)
    if cur:
        segments.append(cur)
    return segments


def extract_ruff_args(seg: list[str]) -> list[str] | None:
    """Return arguments after the ruff executable if seg invokes ruff, else None."""
    i = 0
    while i < len(seg) and ENV_ASSIGN_RE.match(seg[i]):
        i += 1
    if i >= len(seg):
        return None
    cmd = os.path.basename(seg[i])
    if cmd == "ruff":
        return list(seg[i + 1 :])
    if (
        cmd.startswith("python")
        and i + 2 < len(seg)
        and seg[i + 1 : i + 3] == ["-m", "ruff"]
    ):
        return list(seg[i + 3 :])
    if (
        cmd in ("uv", "poetry")
        and i + 2 < len(seg)
        and seg[i + 1] == "run"
        and os.path.basename(seg[i + 2]) == "ruff"
    ):
        return list(seg[i + 3 :])
    return None


def _check_max_complexity_flags(ruff_args: list[str]) -> list[str]:
    errors: list[str] = []
    for i, tok in enumerate(ruff_args):
        if tok == "--":
            break
        if tok.startswith("--max-complexity="):
            val = tok.split("=", 1)[1] or "15"
            errors.append(
                "ERROR: [bead-verify] Invalid ruff flag '--max-complexity' in Verify:. "
                f'Use --config "lint.mccabe.max-complexity={val}" instead.'
            )
        elif tok == "--max-complexity":
            val = (
                ruff_args[i + 1]
                if i + 1 < len(ruff_args) and not ruff_args[i + 1].startswith("-")
                else "15"
            )
            errors.append(
                "ERROR: [bead-verify] Invalid ruff flag '--max-complexity' in Verify:. "
                f'Use --config "lint.mccabe.max-complexity={val}" instead.'
            )
    return errors


def _extract_ruff_check_paths(ruff_args: list[str]) -> list[str]:
    paths: list[str] = []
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
    return paths


def check_ruff_args(
    ruff_args: list[str],
    target_files: list[str],
    base_dir: str | None = None,
) -> list[str]:
    """Validate ruff arguments and return a list of preflight error strings."""
    errors = _check_max_complexity_flags(ruff_args)
    if not target_files or not ruff_args or ruff_args[0] != "check":
        return errors

    for path in _extract_ruff_check_paths(ruff_args):
        is_dir = (
            path in (".", "..")
            or path.endswith("/")
            or bool(base_dir and os.path.isdir(os.path.join(base_dir, path)))
        )
        if is_dir:
            errors.append(
                f"ERROR: [bead-verify] Directory-scoped 'ruff check' target '{path}' "
                "is not allowed when Target files: lists specific files. "
                "Scope 'ruff check' to the Target files instead."
            )
    return errors


def validate_verify_cmd(
    verify_cmd: str,
    desc: str = "",
    base_dir: str | None = None,
) -> list[str]:
    """Validate a Verify: command string against preflight rules."""
    target_files = extract_target_files(desc, base_dir)
    errors: list[str] = []
    for segment in split_commands(verify_cmd):
        ruff_args = extract_ruff_args(segment)
        if ruff_args is not None:
            errors.extend(check_ruff_args(ruff_args, target_files, base_dir))
    return errors


def validate_description(desc: str, base_dir: str | None = None) -> list[str]:
    """Validate the Verify: section of a bead description."""
    verify_cmd = extract_verify_cmd(desc)
    if not verify_cmd:
        return []
    return validate_verify_cmd(verify_cmd, desc, base_dir)


def _split_shell_raw(cmd: str) -> list[tuple[str, bool]]:
    """Split shell command into (text, is_separator) chunks preserving exact spacing."""
    parts: list[tuple[str, bool]] = []
    buf: list[str] = []
    quote = ""
    i = 0
    n = len(cmd)
    while i < n:
        ch = cmd[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < n:
                buf.append(cmd[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            buf.append(cmd[i : i + 2])
            i += 2
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if cmd[i : i + 2] in ("&&", "||"):
            if buf:
                parts.append(("".join(buf), False))
                buf = []
            parts.append((cmd[i : i + 2], True))
            i += 2
            continue
        if ch in (";", "|", "&", "(", ")"):
            if buf:
                parts.append(("".join(buf), False))
                buf = []
            parts.append((ch, True))
            i += 1
            continue
        buf.append(ch)
        i += 1
    if buf:
        parts.append(("".join(buf), False))
    return parts


def _split_quoted_chunks(text: str) -> list[tuple[str, bool]]:
    """Split text into (chunk, is_quoted) tuples."""
    chunks: list[tuple[str, bool]] = []
    buf: list[str] = []
    quote = ""
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < n:
                buf.append(text[i + 1])
                i += 2
                continue
            if ch == quote:
                chunks.append(("".join(buf), True))
                buf = []
                quote = ""
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            buf.append(text[i : i + 2])
            i += 2
            continue
        if ch in ("'", '"'):
            if buf:
                chunks.append(("".join(buf), False))
                buf = []
            quote = ch
            buf.append(ch)
            i += 1
            continue
        buf.append(ch)
        i += 1
    if buf:
        chunks.append(("".join(buf), bool(quote)))
    return chunks


def _replace_max_complexity_match(match: re.Match[str]) -> str:
    val = match.group(1) or match.group(2) or "15"
    return f'--config "lint.mccabe.max-complexity={val}"'


def _rewrite_ruff_segment(raw_seg: str) -> str:
    segments = split_commands(raw_seg)
    if not segments or extract_ruff_args(segments[0]) is None:
        return raw_seg
    out: list[str] = []
    stopped = False
    for chunk, is_quoted in _split_quoted_chunks(raw_seg):
        if stopped or is_quoted:
            out.append(chunk)
            continue
        dd_match = DOUBLE_DASH_RE.search(chunk)
        if dd_match:
            head = chunk[: dd_match.start()]
            tail = chunk[dd_match.start() :]
            out.append(MAX_COMPLEXITY_RE.sub(_replace_max_complexity_match, head))
            out.append(tail)
            stopped = True
        else:
            out.append(MAX_COMPLEXITY_RE.sub(_replace_max_complexity_match, chunk))
    return "".join(out)


def _normalize_verify_cmd(cmd: str) -> str:
    return "".join(
        text if is_sep else _rewrite_ruff_segment(text)
        for text, is_sep in _split_shell_raw(cmd)
    )


def _split_line_ending(line: str) -> tuple[str, str]:
    if line.endswith("\r\n"):
        return line[:-2], "\r\n"
    if line.endswith("\n"):
        return line[:-1], "\n"
    return line, ""


def _normalize_indented(body: str, eol: str) -> str:
    indent_len = len(body) - len(body.lstrip(" \t"))
    return body[:indent_len] + _normalize_verify_cmd(body[indent_len:]) + eol


def normalize_verify_description(desc: str) -> str:
    """Rewrite deprecated Verify: flags without mutating unrelated lines."""
    if not desc:
        return desc
    in_verify = in_fence = seen_cmd = False
    out: list[str] = []
    for line in desc.splitlines(keepends=True):
        body, eol = _split_line_ending(line)
        if not in_verify:
            match = VERIFY_HEADER_RE.match(body)
            if not match:
                out.append(line)
                continue
            in_verify = True
            rest = match.group(2)
            if FENCE_OPEN_RE.match(rest.strip()):
                in_fence = seen_cmd = True
            elif rest.strip():
                seen_cmd = True
                line = match.group(1) + _normalize_verify_cmd(rest) + eol
            out.append(line)
            continue
        if in_fence:
            if FENCE_CLOSE_RE.match(body):
                in_fence = in_verify = seen_cmd = False
            else:
                line = _normalize_indented(body, eol)
            out.append(line)
            continue
        if not body.strip() or SECTION_RE.match(body):
            if seen_cmd or body.strip():
                in_verify = seen_cmd = False
            out.append(line)
        elif not seen_cmd and FENCE_OPEN_RE.match(body):
            in_fence = seen_cmd = True
            out.append(line)
        else:
            seen_cmd = True
            out.append(_normalize_indented(body, eol))
    return "".join(out)


def _is_open_issue(issue: dict[str, Any]) -> bool:
    status = str(issue.get("status") or "").strip().lower()
    return status != "closed"


def audit_open_beads(
    issues: list[dict[str, Any]],
    base_dir: str | None = None,
) -> list[dict[str, Any]]:
    """Return preflight findings for all open beads with invalid Verify: commands."""
    findings: list[dict[str, Any]] = []
    for issue in issues:
        if not _is_open_issue(issue):
            continue
        desc = str(issue.get("description") or "")
        errors = validate_description(desc, base_dir)
        if errors:
            findings.append({
                "id": str(issue.get("id") or ""),
                "title": str(issue.get("title") or ""),
                "errors": errors,
                "fixable": normalize_verify_description(desc) != desc,
            })
    return findings


def fix_open_beads(
    issues: list[dict[str, Any]],
    updater: Callable[[str, str], Any],
) -> list[dict[str, Any]]:
    """Apply deterministic Verify: rewrites to open beads via updater(id, new_desc)."""
    updated: list[dict[str, Any]] = []
    for issue in issues:
        if not _is_open_issue(issue):
            continue
        desc = str(issue.get("description") or "")
        new_desc = normalize_verify_description(desc)
        if new_desc != desc:
            bead_id = str(issue.get("id") or "")
            updater(bead_id, new_desc)
            updated.append({
                "id": bead_id,
                "old_description": desc,
                "new_description": new_desc,
                "remaining_errors": validate_description(new_desc),
            })
    return updated
