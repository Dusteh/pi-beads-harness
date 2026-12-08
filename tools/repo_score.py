#!/usr/bin/env python3
"""repo-score: deterministic codebase quality grader & persistent score store."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DEFAULT_STORE_DIR = "/home/agent/.pi/agent/scores"
DEFAULT_GIT_REMOTE_BASE = "http://forgejo:3000"

SLUG_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
SECTION_RE = re.compile(r"^---\s+(?P<title>.+?)\s+---$")

CATEGORY_ORDER = ("file_size", "complexity", "duplication", "lint", "tests")
CATEGORY_RULES: Mapping[str, Mapping[str, int]] = {
    "file_size": {"max_deduction": 15, "per_offender": 5, "min_fail": 10},
    "complexity": {"max_deduction": 20, "per_offender": 5, "min_fail": 15},
    "duplication": {"max_deduction": 15, "per_offender": 15, "min_fail": 15},
    "lint": {"max_deduction": 20, "per_offender": 3, "min_fail": 10},
    "tests": {"max_deduction": 30, "per_offender": 30, "min_fail": 30},
}


@dataclass(frozen=True)
class CategoryResult:
    status: str  # "pass" | "fail" | "skip"
    offenders: tuple[str, ...] = ()


def default_store_dir() -> str:
    return os.environ.get("SCORE_STORE_DIR") or DEFAULT_STORE_DIR


def validate_slug(slug: str) -> tuple[str, str]:
    if not SLUG_RE.match(slug):
        raise ValueError(
            f"Invalid repo slug '{slug}'. Expected '<owner>/<repo>'."
        )
    owner, repo = slug.split("/", 1)
    if owner in {".", ".."} or repo in {".", ".."}:
        raise ValueError(f"Invalid repo slug '{slug}'.")
    return owner, repo


def store_path_for(slug: str, store_dir: str | Path) -> Path:
    owner, repo = validate_slug(slug)
    return Path(store_dir) / f"{owner}__{repo}.json"


def grade_for_score(score: int) -> str:
    if score >= 90:
        return "A"
    if score >= 80:
        return "B"
    if score >= 70:
        return "C"
    if score >= 60:
        return "D"
    return "F"


def _deduction_for(name: str, result: CategoryResult) -> int:
    if result.status != "fail":
        return 0
    rule = CATEGORY_RULES[name]
    if result.offenders:
        raw = len(result.offenders) * rule["per_offender"]
    else:
        raw = rule["min_fail"]
    return min(rule["max_deduction"], max(0, raw))


def compute_score(
    categories: Mapping[str, CategoryResult],
) -> tuple[int, str, dict[str, dict[str, Any]]]:
    breakdown: dict[str, dict[str, Any]] = {}
    total_deduction = 0
    for name in CATEGORY_ORDER:
        res = categories.get(name, CategoryResult("skip", ()))
        deduction = _deduction_for(name, res)
        total_deduction += deduction
        breakdown[name] = {
            "status": res.status,
            "deduction": deduction,
            "offenders": list(res.offenders),
        }
    score = max(0, min(100, 100 - total_deduction))
    return score, grade_for_score(score), breakdown


def _section_to_category(title: str) -> str | None:
    if title.startswith("1. File Size"):
        return "file_size"
    if title.startswith("2. Lizard Complexity"):
        return "complexity"
    if title.startswith("3. jscpd"):
        return "duplication"
    if title.startswith(("4a. Ruff", "4b. ShellCheck")):
        return "lint"
    return None


def _parse_section_lines(
    cat: str, lines: list[str]
) -> tuple[str, list[str]]:
    status = "pass"
    offenders: list[str] = []
    for raw in lines:
        stripped = raw.strip()
        if not stripped:
            continue
        if stripped.startswith("SKIP:"):
            status = "skip"
            continue
        if stripped.startswith("PASS"):
            continue
        if stripped.startswith("FAIL:"):
            status = "fail"
            detail = stripped.removeprefix("FAIL:").strip()
            if cat in {"file_size", "duplication"} and detail:
                offenders.append(detail)
            continue
        if cat in {"complexity", "lint"} and not stripped.startswith(
            "=== [bead-quality]"
        ):
            offenders.append(stripped)
    if status == "fail" and not offenders:
        offenders.append(f"{cat} threshold exceeded")
    return status, offenders


def parse_quality_output(output: str) -> dict[str, CategoryResult]:
    sections: list[tuple[str, list[str]]] = []
    current_cat: str | None = None
    current_lines: list[str] = []

    for line in output.splitlines():
        m = SECTION_RE.match(line.strip())
        if m:
            if current_cat is not None:
                sections.append((current_cat, current_lines))
            current_cat = _section_to_category(m.group("title"))
            current_lines = []
        elif current_cat is not None:
            current_lines.append(line)
    if current_cat is not None:
        sections.append((current_cat, current_lines))

    merged: dict[str, tuple[str, list[str]]] = {}
    for cat, lines in sections:
        status, offenders = _parse_section_lines(cat, lines)
        prev_status, prev_offenders = merged.get(cat, ("pass", []))
        combined_status = (
            "fail"
            if "fail" in (prev_status, status)
            else ("skip" if prev_status == "skip" and status == "skip" else "pass")
        )
        merged[cat] = (combined_status, [*prev_offenders, *offenders])

    return {
        cat: CategoryResult(
            merged[cat][0], tuple(merged[cat][1])
        )
        if cat in merged
        else CategoryResult("pass", ())
        for cat in ("file_size", "complexity", "duplication", "lint")
    }


def collect_top_offenders(
    breakdown: Mapping[str, Mapping[str, Any]], limit: int = 10
) -> list[str]:
    offenders: list[str] = []
    for cat in CATEGORY_ORDER:
        info = breakdown.get(cat, {})
        for item in info.get("offenders", ()):
            offenders.append(f"[{cat}] {item}")
            if len(offenders) >= limit:
                return offenders
    return offenders


def format_scorecard(card: Mapping[str, Any]) -> str:
    lines = [
        f"Repository : {card['repo']}",
        f"Score      : {card['score']}/100 (Grade {card['grade']})",
        f"Commit     : {card['commit_sha'][:12]}",
        f"Timestamp  : {card['timestamp']}",
        "",
        "Category Breakdown:",
    ]
    categories = card.get("categories", {})
    for cat in CATEGORY_ORDER:
        info = categories.get(cat, {"status": "skip", "deduction": 0})
        status = str(info.get("status", "skip")).upper()
        ded = int(info.get("deduction", 0))
        ded_str = f"-{ded}" if ded else "0"
        lines.append(f"  - {cat:<12} {status:<5} ({ded_str} pts)")

    offenders = card.get("top_offenders", [])
    if offenders:
        lines.append("")
        lines.append("Top Offenders:")
        for item in offenders:
            lines.append(f"  * {item}")
    return "\n".join(lines)


def save_scorecard(card: Mapping[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(card, fh, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise


def load_scorecard(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def _git_has_origin(repo_dir: Path) -> bool:
    res = subprocess.run(
        ["git", "-C", str(repo_dir), "remote", "get-url", "origin"],
        check=False,
        capture_output=True,
        text=True,
    )
    return res.returncode == 0


def ensure_repo(slug: str, repo_dir: str | None) -> Path:
    owner, repo = validate_slug(slug)
    if repo_dir is not None:
        target = Path(repo_dir)
        if (target / ".git").is_dir():
            if _git_has_origin(target):
                subprocess.run(
                    ["git", "-C", str(target), "fetch", "--quiet", "origin"],
                    check=True,
                    capture_output=True,
                    text=True,
                )
            return target
    else:
        target = Path(tempfile.gettempdir()) / "repo-score-repos" / f"{owner}__{repo}"

    remote_base = (
        os.environ.get("GIT_REMOTE_BASE") or DEFAULT_GIT_REMOTE_BASE
    ).rstrip("/")
    remote_url = f"{remote_base}/{owner}/{repo}.git"

    if (target / ".git").is_dir():
        subprocess.run(
            ["git", "-C", str(target), "fetch", "--quiet", "origin"],
            check=True,
            capture_output=True,
            text=True,
        )
        subprocess.run(
            [
                "git",
                "-C",
                str(target),
                "checkout",
                "--quiet",
                "--detach",
                "origin/HEAD",
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        return target

    target.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "clone", "--quiet", remote_url, str(target)],
        check=True,
        capture_output=True,
        text=True,
    )
    return target


def head_commit_sha(repo_dir: Path) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    )
    return res.stdout.strip()


def find_bead_quality_cmd() -> list[str]:
    local_script = Path(__file__).resolve().parent / "bead_quality.sh"
    if local_script.is_file():
        return ["bash", str(local_script)]
    installed = shutil.which("bead-quality")
    if installed:
        return [installed]
    raise RuntimeError("bead-quality command not found")


def run_quality_gate(repo_dir: Path) -> dict[str, CategoryResult]:
    cmd = [*find_bead_quality_cmd(), "--all", str(repo_dir)]
    res = subprocess.run(cmd, check=False, capture_output=True, text=True)
    if res.returncode not in (0, 1):
        raise RuntimeError(
            f"bead-quality failed (exit {res.returncode}): {res.stderr.strip()}"
        )
    return parse_quality_output(res.stdout)


def has_mise_verify_task(repo_dir: Path) -> bool:
    mise_toml = repo_dir / "mise.toml"
    if not mise_toml.is_file():
        return False
    text = mise_toml.read_text(encoding="utf-8", errors="ignore")
    return bool(re.search(r"^\s*\[tasks\.verify\]\s*$", text, re.MULTILINE))


def has_unittest_suite(repo_dir: Path) -> bool:
    tests_dir = repo_dir / "tests"
    if tests_dir.is_dir() and any(tests_dir.rglob("test_*.py")):
        return True
    return any(repo_dir.glob("test_*.py"))


def run_test_suite(repo_dir: Path) -> CategoryResult:
    if has_mise_verify_task(repo_dir) and shutil.which("mise"):
        cmd = ["mise", "run", "verify"]
    elif has_unittest_suite(repo_dir):
        if (repo_dir / "tests").is_dir():
            cmd = [sys.executable, "-m", "unittest", "discover", "-s", "tests"]
        else:
            cmd = [sys.executable, "-m", "unittest", "discover"]
    else:
        return CategoryResult("skip", ())

    res = subprocess.run(
        cmd, cwd=str(repo_dir), check=False, capture_output=True, text=True
    )
    if res.returncode == 0:
        return CategoryResult("pass", ())

    combined = (res.stdout + "\n" + res.stderr).splitlines()
    tail = [ln.strip() for ln in combined if ln.strip()][-5:]
    offenders = tuple(tail) if tail else (f"test suite exited {res.returncode}",)
    return CategoryResult("fail", offenders)


def cmd_run(args: argparse.Namespace) -> int:
    store_path = store_path_for(args.slug, args.store_dir)
    repo_path = ensure_repo(args.slug, args.repo_dir)
    commit_sha = head_commit_sha(repo_path)

    quality_cats = run_quality_gate(repo_path)
    test_cat = run_test_suite(repo_path)
    all_cats = {**quality_cats, "tests": test_cat}

    score, grade, breakdown = compute_score(all_cats)
    card = {
        "repo": args.slug,
        "commit_sha": commit_sha,
        "timestamp": datetime.now(UTC).isoformat(),
        "score": score,
        "grade": grade,
        "categories": breakdown,
        "top_offenders": collect_top_offenders(breakdown),
    }
    save_scorecard(card, store_path)
    print(format_scorecard(card))
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    store_path = store_path_for(args.slug, args.store_dir)
    if not store_path.is_file():
        print(
            f"No saved score for '{args.slug}'. "
            f"Run /run-score {args.slug} first.",
            file=sys.stderr,
        )
        return 1
    card = load_scorecard(store_path)
    if args.as_json:
        print(json.dumps(card, indent=2, sort_keys=True))
    else:
        print(format_scorecard(card))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repo-score",
        description="Deterministic codebase quality grader & persistent score store.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Grade a repository and save its scorecard.")
    p_run.add_argument("slug", help="Repository slug in <owner>/<repo> format.")
    p_run.add_argument("--repo-dir", help="Local path to clone or inspect.")
    p_run.add_argument(
        "--store-dir",
        default=default_store_dir(),
        help="Directory for persisted scorecard JSON files.",
    )
    p_run.set_defaults(func=cmd_run)

    p_show = sub.add_parser("show", help="Display a saved repository scorecard.")
    p_show.add_argument("slug", help="Repository slug in <owner>/<repo> format.")
    p_show.add_argument(
        "--store-dir",
        default=default_store_dir(),
        help="Directory for persisted scorecard JSON files.",
    )
    p_show.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Print raw JSON scorecard.",
    )
    p_show.set_defaults(func=cmd_show)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
