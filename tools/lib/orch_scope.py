"""Pure, immutable scope-filtering helpers for bead-orch."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from typing import Any

_REPO_RE = re.compile(r"^Repo:\s*([A-Za-z0-9_.:/@-]+)", re.MULTILINE)


def normalize_repo(repo: str | None) -> str:
    """Normalize an owner/repo slug for case-insensitive comparison."""
    cleaned = (repo or "").strip().rstrip("/")
    if cleaned.lower().endswith(".git"):
        cleaned = cleaned[:-4].rstrip("/")
    return cleaned.lower()


def _default_extract_repo(desc: str) -> str:
    match = _REPO_RE.search(desc or "")
    return match.group(1).rstrip("/") if match else ""


def matches_epic(issue: Mapping[str, Any], epic_id: str | None) -> bool:
    """Return True if issue belongs to epic_id, excluding the epic itself."""
    target = (epic_id or "").strip()
    if not target:
        return False
    iid = str(issue.get("id") or "").strip()
    if iid == target or str(issue.get("issue_type") or "").strip().lower() == "epic":
        return False
    parent = str(issue.get("parent") or "").strip()
    return parent == target or iid.startswith(f"{target}.")


def matches_repo(
    issue: Mapping[str, Any],
    repo_slug: str | None,
    extract_repo_fn: Callable[[str], str] | None = None,
) -> bool:
    """Return True if issue's Repo matches repo_slug after normalization."""
    target = normalize_repo(repo_slug)
    if not target:
        return False
    extractor = extract_repo_fn or _default_extract_repo
    extracted = extractor(str(issue.get("description") or ""))
    return normalize_repo(extracted) == target


def filter_candidates(
    issues: Iterable[Mapping[str, Any]],
    epic_id: str | None = None,
    repo: str | None = None,
    extract_repo_fn: Callable[[str], str] | None = None,
) -> list[Mapping[str, Any]]:
    """Return a new list of issues matching the optional epic_id and repo scope."""
    norm_epic = (epic_id or "").strip()
    norm_repo = normalize_repo(repo)
    if not norm_epic and not norm_repo:
        return list(issues)
    return [
        issue
        for issue in issues
        if (not norm_epic or matches_epic(issue, norm_epic))
        and (not norm_repo or matches_repo(issue, norm_repo, extract_repo_fn))
    ]


def epic_matches_scope(
    epic_entry: Mapping[str, Any] | None,
    epic_id: str | None = None,
    repo: str | None = None,
) -> bool:
    """Return True if a hygiene-ready epic entry matches the optional scope."""
    if not epic_entry:
        return False
    norm_epic = (epic_id or "").strip()
    if norm_epic:
        entry_id = str(
            epic_entry.get("epic_id") or epic_entry.get("id") or ""
        ).strip()
        if entry_id != norm_epic:
            return False
    norm_repo = normalize_repo(repo)
    if norm_repo:
        entry_repo = normalize_repo(str(epic_entry.get("repo") or ""))
        if entry_repo != norm_repo:
            return False
    return True
