#!/usr/bin/env python3
"""Hydrate repo-declared Pi skills and packages into the ephemeral agent workspace.

Project-agnostic helper called by docker/entrypoint.sh when a target repo is cloned:
  1. Symlinks skill directories (containing SKILL.md) from <repo>/.pi/skills/ and
     <repo>/.agents/skills/ into <work-dir>/.pi/skills/.
  2. Merges "packages" and "skills" entries from <repo>/.pi/settings.json into the
     container's writable ~/.pi/agent/settings.json, expanding ${GIT_REMOTE_BASE} and
     ${GIT_ORG} placeholders and resolving relative local paths.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any


def expand_placeholders(value: str, env: dict[str, str]) -> str:
    out = value
    for key in ("GIT_REMOTE_BASE", "GIT_ORG", "GIT_USER"):
        token = "${" + key + "}"
        if token in out and env.get(key):
            out = out.replace(token, env[key])
    return out


def resolve_source(raw: str, base_dir: Path, env: dict[str, str]) -> str:
    expanded = expand_placeholders(raw.strip(), env)
    if expanded.startswith(("npm:", "git:", "http://", "https://", "ssh://", "git@")):
        return expanded
    p = Path(expanded)
    if not p.is_absolute():
        return str((base_dir / p).resolve())
    return str(p)


def normalize_package_entry(entry: Any, base_dir: Path, env: dict[str, str]) -> Any | None:
    if isinstance(entry, str) and entry.strip():
        return resolve_source(entry, base_dir, env)
    if isinstance(entry, dict) and isinstance(entry.get("source"), str) and entry["source"].strip():
        copied = dict(entry)
        copied["source"] = resolve_source(entry["source"], base_dir, env)
        return copied
    return None


def package_key(entry: Any) -> str:
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict):
        return json.dumps(entry, sort_keys=True)
    return str(entry)


def link_repo_skills(repo_dir: Path, work_dir: Path) -> list[str]:
    linked: list[str] = []
    dest_root = work_dir / ".pi" / "skills"
    for rel_root in (".pi/skills", ".agents/skills"):
        src_root = repo_dir / rel_root
        if not src_root.is_dir():
            continue
        for skill_md in sorted(src_root.rglob("SKILL.md")):
            skill_dir = skill_md.parent
            name = skill_dir.name
            dest = dest_root / name
            if dest.exists() or dest.is_symlink():
                continue
            dest_root.mkdir(parents=True, exist_ok=True)
            dest.symlink_to(skill_dir.resolve())
            linked.append(name)
    return linked


def merge_repo_settings(
    repo_dir: Path, settings_path: Path, env: dict[str, str]
) -> tuple[int, int]:
    repo_settings_path = repo_dir / ".pi" / "settings.json"
    if not repo_settings_path.is_file():
        return (0, 0)

    repo_cfg = json.loads(repo_settings_path.read_text(encoding="utf-8"))
    if not isinstance(repo_cfg, dict):
        return (0, 0)

    if settings_path.is_file():
        agent_cfg = json.loads(settings_path.read_text(encoding="utf-8"))
    else:
        agent_cfg = {}
    if not isinstance(agent_cfg, dict):
        agent_cfg = {}

    base_dir = repo_settings_path.parent
    pkgs_added = 0
    existing_pkgs = list(agent_cfg.get("packages") or [])
    seen_pkgs = {package_key(p) for p in existing_pkgs}
    for raw_pkg in repo_cfg.get("packages") or []:
        norm = normalize_package_entry(raw_pkg, base_dir, env)
        if norm is None:
            continue
        k = package_key(norm)
        if k not in seen_pkgs:
            existing_pkgs.append(norm)
            seen_pkgs.add(k)
            pkgs_added += 1
    if pkgs_added:
        agent_cfg["packages"] = existing_pkgs

    skills_added = 0
    existing_skills = list(agent_cfg.get("skills") or [])
    seen_skills = set(existing_skills)
    for raw_sk in repo_cfg.get("skills") or []:
        if not isinstance(raw_sk, str) or not raw_sk.strip():
            continue
        resolved = resolve_source(raw_sk, base_dir, env)
        if resolved not in seen_skills:
            existing_skills.append(resolved)
            seen_skills.add(resolved)
            skills_added += 1
    if skills_added:
        agent_cfg["skills"] = existing_skills

    if pkgs_added or skills_added:
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        settings_path.write_text(json.dumps(agent_cfg, indent=2) + "\n", encoding="utf-8")

    return (pkgs_added, skills_added)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Hydrate repo-declared Pi skills and packages")
    parser.add_argument("--repo-dir", required=True)
    parser.add_argument("--work-dir", required=True)
    parser.add_argument("--settings", required=True)
    args = parser.parse_args(argv)

    repo_dir = Path(args.repo_dir).resolve()
    work_dir = Path(args.work_dir).resolve()
    settings_path = Path(args.settings)
    env = dict(os.environ)

    linked = link_repo_skills(repo_dir, work_dir)
    pkgs_added, skills_added = merge_repo_settings(repo_dir, settings_path, env)
    if linked or pkgs_added or skills_added:
        print(
            f"[entrypoint] Hydrated repo Pi config from {repo_dir.name}: "
            f"linked_skills={len(linked)} packages_added={pkgs_added} skill_paths_added={skills_added}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
