#!/usr/bin/env python3
"""Temporary Forgejo <-> bd (Beads) issue sync bridge.

Stopgap until upstream `bd gitea` lands; prompts invoke `forgejo-sync <action>`.
Actions: init-org | sync | push | pull | pr | attach
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_LIB_DIR = str(Path(__file__).resolve().parent / "lib")
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)

from forgejo_client import (  # noqa: E402
    LABEL_COLORS as LABEL_COLORS,
    ForgejoClient, ForgejoError, load_dotenv,
    resolve_config as _resolve_config, resolve_org as _resolve_org,
)
from forgejo_pr_attach import (  # noqa: E402
    EpicPrOptions as EpicPrOptions,
    attach_files_to_bead, open_epic_pr,
)
from forgejo_sync_ops import (  # noqa: E402
    BD_COMMENT_MARKER_RE as BD_COMMENT_MARKER_RE,
    BD_MARKER_RE as BD_MARKER_RE,
    FJ_COMMENT_MARKER_RE as FJ_COMMENT_MARKER_RE,
    FJ_ORIGIN_MARKER_RE as FJ_ORIGIN_MARKER_RE,
    HITL_CMD_RE as HITL_CMD_RE, REPO_LINE_RE as REPO_LINE_RE,
    discover_repos as _discover_repos, export_bd_issues,
    extract_repo as extract_repo, parse_hitl_command as parse_hitl_command,
    process_forgejo_comments as _process_forgejo_comments, run_bd,
    sync_pull as _sync_pull, sync_push as _sync_push,
)


def resolve_config(args: argparse.Namespace) -> tuple[str, str]:
    return _resolve_config(args, dotenv_loader=load_dotenv)


def resolve_org(args: argparse.Namespace) -> str:
    return _resolve_org(args, dotenv_loader=load_dotenv)


def discover_repos(client: ForgejoClient, bd_dir: str | None, org: str) -> list[str]:
    return _discover_repos(client, bd_dir, org, export_issues=export_bd_issues)


def sync_push(client: ForgejoClient, bd_dir: str | None, repo: str | None) -> None:
    _sync_push(client, bd_dir, repo, export_issues=export_bd_issues)


def process_forgejo_comments(
    client: ForgejoClient, bd_dir: str | None, repo: str, open_issues: list[dict]
) -> tuple[int, int]:
    return _process_forgejo_comments(
        client, bd_dir, repo, open_issues,
        export_issues=export_bd_issues, bd_runner=run_bd,
    )


def sync_pull(client: ForgejoClient, bd_dir: str | None, repo: str) -> None:
    _sync_pull(client, bd_dir, repo, export_issues=export_bd_issues, bd_runner=run_bd)


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Temporary Forgejo <-> bd issue sync")
    actions = ("init-org", "push", "pull", "sync", "pr", "attach")
    p.add_argument("action", choices=actions)
    p.add_argument("files", nargs="*", help="Attachment paths (for action=attach)")
    for flag, help_text in (
        ("--org", "Forgejo org name (default: GIT_ORG or llm_org)"),
        ("--repo", "Forgejo owner/repo slug (optional)"),
        ("--bd-dir", "Optional directory containing .beads"),
        ("--bead", "Bead ID (required for attach)"),
        ("--epic", "Epic bead ID (required for pr)"),
        ("--head", "Source branch for PR (required for pr)"),
        ("--base", "Target root branch for PR"),
        ("--notes", "Markdown notes appended to PR body"),
        ("--notes-file", "Markdown file appended to PR body"),
        ("--url", "Forgejo URL (default: GIT_REMOTE_BASE)"),
        ("--token", "Forgejo API token (default: GIT_TOKEN or .env)"),
    ):
        p.add_argument(flag, help=help_text)
    return p


def _run_pr_action(client: ForgejoClient, args: argparse.Namespace) -> None:
    if not args.epic or not args.head:
        raise SystemExit("ERROR: --epic and --head are required for 'pr'.")
    extra = args.notes or ""
    if args.notes_file:
        nf = Path(args.notes_file)
        if not nf.is_file():
            raise SystemExit(f"ERROR: --notes-file not found: {args.notes_file}")
        file_notes = nf.read_text(encoding="utf-8").strip()
        extra = f"{extra}\n\n{file_notes}".strip() if extra.strip() else file_notes
    opts = EpicPrOptions(args.epic, args.head, args.base, args.repo, extra or None)
    open_epic_pr(client, args.bd_dir, opts)


def _run_sync_action(client: ForgejoClient, args: argparse.Namespace) -> None:
    if args.action in ("pull", "sync"):
        if args.repo:
            sync_pull(client, args.bd_dir, client.canonical_repo_name(args.repo))
        else:
            repos = discover_repos(client, args.bd_dir, resolve_org(args))
            if not repos and args.action == "pull":
                raise SystemExit("ERROR: --repo owner/repo is required.")
            for repo in repos:
                sync_pull(client, args.bd_dir, repo)
    if args.action in ("push", "sync"):
        sync_push(client, args.bd_dir, args.repo)


def main() -> int:
    args = _build_parser().parse_intermixed_args()
    url, token = resolve_config(args)
    client = ForgejoClient(url, token)
    try:
        if args.action == "init-org":
            org = resolve_org(args)
            status = "created" if client.ensure_org(org) else "exists"
            created, existing = client.ensure_org_labels(org)
            print(
                f"[init-org] org={org} status={status} "
                f"labels_created={created} labels_existing={existing}"
            )
        elif args.action == "attach":
            if not args.bead or not args.files:
                raise SystemExit(
                    "ERROR: --bead <bead-id> and file path(s) required for 'attach'."
                )
            attach_files_to_bead(client, args.bd_dir, args.bead, args.files, args.repo)
        elif args.action == "pr":
            _run_pr_action(client, args)
        else:
            _run_sync_action(client, args)
    except ForgejoError as e:
        print(f"ERROR: Forgejo unreachable ({url}): {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
