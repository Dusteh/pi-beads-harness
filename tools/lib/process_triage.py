"""Pure process-blocker classification and P0 auto-triage for pi-beads-harness."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
import re
import shutil
import subprocess
from typing import Any, Callable, Mapping

CmdRunner = Callable[[list[str], str | None], tuple[int, str, str]]

HARNESS_LABELS: tuple[str, ...] = ("harness", "needs-plan")
DEDUP_PREFIX = "Dedup-Signature:"

PROTOCOL_RE = re.compile(r"\bprotocol[_\s-]violation\b", re.IGNORECASE)
MISSING_TOOLING_RE = re.compile(
    r"\bmissing\s+tooling(?:\s*\(([^)]+)\)|\s*[:\-]\s*([A-Za-z0-9_.-]+))?",
    re.IGNORECASE,
)
CMD_NOT_FOUND_RE = re.compile(
    r"(?:([A-Za-z0-9_.-]+):\s*)?command not found\b", re.IGNORECASE
)
INVALID_VERIFY_FLAG_RE = re.compile(
    r"(?:invalid\s+verify:?\s*(?:flag|flags|option|command)"
    r"|verify:.*(?:invalid|unknown|unrecognized|unsupported)\s+(?:flag|option)"
    r"|--max-complexity\b"
    r"|ruff\b.*(?:unrecognized|unknown|unexpected|invalid)\s+(?:option|argument|flag))",
    re.IGNORECASE,
)
VERIFY_PREFLIGHT_RE = re.compile(
    r"(?:bead-verify\s+preflight\b"
    r"|preflight\b.*(?:exit(?:\s+code)?|rc)[\s:=]*2\b"
    r"|verify_preflight\b)",
    re.IGNORECASE,
)
EPIC_MERGE_CONFLICT_RE = re.compile(
    r"merge\s+conflict\s+syncing\s+\S+\s+into\s+(epic/[A-Za-z0-9_.-]+)",
    re.IGNORECASE,
)
EPIC_BRANCH_RE = re.compile(r"\b(epic/[A-Za-z0-9_.-]+)", re.IGNORECASE)
HARNESS_CLI_RE = re.compile(
    r"(?:\b(?:bead-build|bead-review|bead-verify|bead-orch|bead-hitl"
    r"|forgejo-sync|bead_common|bead_workspace)\b"
    r"|\b(?:start|submit)\s+failed:)",
    re.IGNORECASE,
)
TMP_WS_RE = re.compile(r"/tmp/bead-ws-[^\s'\"]+")
BEAD_ID_RE = re.compile(r"\b[a-z]{1,6}-[a-z0-9]*\d[a-z0-9.]*\b", re.IGNORECASE)
BLOCKED_PREFIX_RE = re.compile(r"^\s*blocked:\s*", re.IGNORECASE)
NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")

CATEGORY_META: dict[str, tuple[str, bool, str]] = {
    "protocol_violation": ("bug", True, "Fix protocol violation"),
    "verify_preflight": ("bug", True, "Fix bead-verify preflight failure"),
    "harness_cli_error": ("bug", True, "Fix harness CLI failure"),
    "epic_merge_conflict": ("chore", False, "Resolve epic merge conflict"),
    "invalid_verify_flags": ("chore", False, "Fix invalid Verify: flags"),
    "missing_tooling": ("chore", False, "Add missing tooling"),
}


@dataclass(frozen=True)
class ProcessTicketSpec:
    """Immutable specification for an auto-filed P0 process/spec fix ticket."""

    category: str
    issue_type: str
    priority: int
    target_repo: str
    labels: tuple[str, ...]
    title: str
    description: str
    signature: str
    is_harness_defect: bool


def _clean_repo_slug(repo: str) -> str:
    return repo.strip().rstrip("/").removesuffix(".git").rstrip("/")


def resolve_harness_repo(env: Mapping[str, str] | None = None) -> str:
    """Resolve the harness feedback repository slug from environment variables."""
    source = os.environ if env is None else env
    explicit = _clean_repo_slug(str(source.get("HARNESS_REPO") or ""))
    if explicit:
        return explicit
    org = (
        str(source.get("GIT_ORG") or "").strip()
        or str(source.get("GIT_USER") or "").strip()
        or "llm_org"
    )
    return f"{org}/pi-beads-harness"


def normalize_dedup_signature(
    category: str, detail: str, target_repo: str = ""
) -> str:
    """Build a deterministic, normalized dedup signature for a process blocker."""
    norm_cat = NON_ALNUM_RE.sub("_", category.lower()).strip("_") or "unknown"
    norm_repo = _clean_repo_slug(target_repo).lower()
    if norm_cat == "epic_merge_conflict":
        m_epic = EPIC_MERGE_CONFLICT_RE.search(detail or "") or EPIC_BRANCH_RE.search(
            detail or ""
        )
        if m_epic:
            norm_detail = m_epic.group(1).rstrip(".").lower()[:64] or "generic"
            if norm_repo:
                return f"process-triage:{norm_cat}:{norm_repo}:{norm_detail}"
            return f"process-triage:{norm_cat}:{norm_detail}"

    cleaned = BLOCKED_PREFIX_RE.sub("", detail or "").strip()
    cleaned = TMP_WS_RE.sub("ws", cleaned)
    cleaned = BEAD_ID_RE.sub("bead", cleaned)
    norm_detail = NON_ALNUM_RE.sub("-", cleaned.lower()).strip("-")[:64] or "generic"
    if norm_repo:
        return f"process-triage:{norm_cat}:{norm_repo}:{norm_detail}"
    return f"process-triage:{norm_cat}:{norm_detail}"


def has_dedup_signature(description: str, signature: str) -> bool:
    """Return True if description contains an exact Dedup-Signature line."""
    expected = f"{DEDUP_PREFIX} {signature}"
    return any(line.strip() == expected for line in (description or "").splitlines())


PATTERN_CATEGORIES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("epic_merge_conflict", EPIC_MERGE_CONFLICT_RE),
    ("invalid_verify_flags", INVALID_VERIFY_FLAG_RE),
    ("verify_preflight", VERIFY_PREFLIGHT_RE),
    ("harness_cli_error", HARNESS_CLI_RE),
)


def _detect_missing_tool(text: str) -> str | None:
    m_tool = MISSING_TOOLING_RE.search(text)
    if m_tool:
        return (m_tool.group(1) or m_tool.group(2) or text).strip()
    m_cmd = CMD_NOT_FOUND_RE.search(text)
    if m_cmd:
        return (m_cmd.group(1) or text).strip()
    return None


def _detect_category(status: str, reason: str) -> tuple[str, str] | None:
    norm_status = (status or "").strip().lower()
    text = (reason or "").strip()
    if norm_status == "protocol_violation" or PROTOCOL_RE.search(text):
        return ("protocol_violation", text or "protocol_violation")
    if norm_status not in ("blocked", "") or not text:
        return None

    tool = _detect_missing_tool(text)
    if tool is not None:
        return ("missing_tooling", tool)

    for category, pattern in PATTERN_CATEGORIES:
        match = pattern.search(text)
        if match:
            if category == "epic_merge_conflict":
                return (category, match.group(1).rstrip("."))
            return (category, text)
    return None


def _build_title(prefix: str, detail: str) -> str:
    compact = " ".join(BLOCKED_PREFIX_RE.sub("", detail).split())
    if not compact:
        return prefix
    snippet = compact[:72] + ("..." if len(compact) > 72 else "")
    return f"{prefix}: {snippet}"


def _build_description(
    bead_id: str,
    target_repo: str,
    category: str,
    reason: str,
    signature: str,
    base_branch: str | None = None,
) -> str:
    clean_reason = " ".join((reason or "").split())[:300]
    base_branch_line = f"Base branch: {base_branch}\n" if base_branch else ""
    return (
        f"Repo: {target_repo}\n"
        f"{base_branch_line}"
        f"{DEDUP_PREFIX} {signature}\n\n"
        f"Goal:\n"
        f"Resolve P0 process blocker ({category}) that blocked bead {bead_id}: "
        f"{clean_reason}\n\n"
        f"Out of scope:\n"
        f"Unrelated feature changes or refactors outside fixing this blocker.\n\n"
        f"Verify:\n"
        f"Run the targeted regression test and lint suite for {target_repo}.\n"
    )


def classify_process_blocker(
    bead_id: str,
    repo: str,
    status: str,
    reason: str,
    harness_repo: str | None = None,
) -> ProcessTicketSpec | None:
    """Classify a blocked/protocol_violation outcome into a P0 ticket spec."""
    detected = _detect_category(status, reason)
    if detected is None:
        return None

    category, detail_hint = detected
    issue_type, is_harness_defect, title_prefix = CATEGORY_META[category]
    resolved_harness = (
        _clean_repo_slug(harness_repo) if harness_repo else resolve_harness_repo()
    )
    cleaned_bead_repo = _clean_repo_slug(repo)
    target_repo = (
        resolved_harness
        if is_harness_defect
        else (cleaned_bead_repo or resolved_harness)
    )
    labels = HARNESS_LABELS if is_harness_defect else ()
    signature = normalize_dedup_signature(category, detail_hint, target_repo)
    title = _build_title(title_prefix, detail_hint)
    if category == "epic_merge_conflict":
        base_branch = detail_hint
    elif "harness" in labels:
        base_branch = "base"
    else:
        base_branch = None
    description = _build_description(
        bead_id,
        target_repo,
        category,
        reason,
        signature,
        base_branch=base_branch,
    )
    return ProcessTicketSpec(
        category=category,
        issue_type=issue_type,
        priority=0,
        target_repo=target_repo,
        labels=labels,
        title=title,
        description=description,
        signature=signature,
        is_harness_defect=is_harness_defect,
    )


def run_cmd(cmd: list[str], cwd: str | None = None) -> tuple[int, str, str]:
    """Execute a subprocess command and return (returncode, stdout, stderr)."""
    res = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=False)
    return res.returncode, res.stdout, res.stderr


def _parse_json_items(raw: str) -> list[dict[str, Any]]:
    idx_arr = raw.find("[")
    idx_obj = raw.find("{")
    candidates = [i for i in (idx_arr, idx_obj) if i != -1]
    if not candidates:
        return []
    try:
        data = json.loads(raw[min(candidates) :])
    except ValueError:
        return []
    if isinstance(data, dict):
        return [data]
    return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []


def _find_existing_ticket(signature: str, runner: CmdRunner) -> str | None:
    rc, out, _ = runner(["bd", "list", "--status", "open", "--json"], None)
    if rc != 0:
        return None
    for item in _parse_json_items(out):
        if has_dedup_signature(str(item.get("description") or ""), signature):
            tid = str(item.get("id") or "").strip()
            if tid:
                return tid
    return None


def _create_p0_ticket(spec: ProcessTicketSpec, runner: CmdRunner) -> str:
    cmd = [
        "bd",
        "create",
        "--title",
        spec.title,
        "--type",
        spec.issue_type,
        "--priority",
        str(spec.priority),
        "--description",
        spec.description,
    ]
    if spec.labels:
        cmd.extend(["--labels", ",".join(spec.labels)])
    cmd.append("--json")

    rc, out, err = runner(cmd, None)
    if rc != 0:
        raise RuntimeError(f"bd create failed (rc={rc}): {err.strip()}")
    items = _parse_json_items(out)
    ticket_id = str(items[0].get("id") or "").strip() if items else ""
    if not ticket_id:
        raise RuntimeError(f"bd create returned no ticket id: {out.strip()[:200]}")
    return ticket_id


def _scoped_forgejo_push(
    repo_slug: str, no_sync: bool, runner: CmdRunner
) -> dict[str, Any]:
    if no_sync:
        return {"ran": False, "reason": "disabled"}
    if not shutil.which("forgejo-sync"):
        return {"ran": False, "reason": "not_installed"}
    slug = _clean_repo_slug(repo_slug)
    scoped_slug = slug if (slug and "/" in slug) else ""
    cmd = (
        ["forgejo-sync", "sync", "--repo", scoped_slug]
        if scoped_slug
        else ["forgejo-sync", "sync"]
    )
    rc, out, err = runner(cmd, None)
    ok = rc == 0
    output = (out.strip() or err.strip()) if ok else (err.strip() or out.strip())
    result: dict[str, Any] = {
        "ran": True,
        "repo": scoped_slug,
        "ok": ok,
        "output": output[:300],
    }
    if not ok:
        result["reason"] = "forgejo_unreachable"
    return result


def triage_process_blocker(
    bead_id: str,
    repo: str,
    status: str,
    reason: str,
    *,
    no_sync: bool = False,
    runner: CmdRunner | None = None,
) -> dict[str, Any]:
    """Auto-file or reuse a P0 fix ticket, dep-block bead, and clear in-progress."""
    spec = classify_process_blocker(bead_id, repo, status, reason)
    if spec is None:
        return {
            "triaged": False,
            "filed_ticket_id": None,
            "filed_ticket_priority": None,
            "filed_ticket_repo": None,
            "auto_blocked_bead": False,
            "in_progress_cleared": False,
            "deduplicated": False,
            "category": None,
            "signature": None,
            "sync": {"ran": False, "reason": "not_process_blocker"},
        }

    exec_cmd = run_cmd if runner is None else runner
    existing_id = _find_existing_ticket(spec.signature, exec_cmd)
    deduplicated = existing_id is not None
    ticket_id = (
        existing_id
        if existing_id is not None
        else _create_p0_ticket(spec, exec_cmd)
    )

    auto_blocked = False
    if bead_id and ticket_id and bead_id != ticket_id:
        dep_rc, _, dep_err = exec_cmd(["bd", "dep", "add", bead_id, ticket_id], None)
        auto_blocked = dep_rc == 0 or "already" in dep_err.lower()

    in_progress_cleared = False
    if bead_id:
        lbl_rc, _, _ = exec_cmd(["bd", "label", "remove", bead_id, "in-progress"], None)
        in_progress_cleared = lbl_rc == 0

    sync = _scoped_forgejo_push(spec.target_repo, no_sync, exec_cmd)
    return {
        "triaged": True,
        "filed_ticket_id": ticket_id,
        "filed_ticket_priority": spec.priority,
        "filed_ticket_repo": spec.target_repo,
        "auto_blocked_bead": auto_blocked,
        "in_progress_cleared": in_progress_cleared,
        "deduplicated": deduplicated,
        "category": spec.category,
        "signature": spec.signature,
        "sync": sync,
    }
