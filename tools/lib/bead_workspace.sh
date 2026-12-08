#!/usr/bin/env bash
# Shared ephemeral workspace & sibling-repo provisioning helpers (sourced, not executed).

_bead_ws_validate_token() {
  local label="$1" val="$2"
  if [[ -z "$val" || "$val" == "." || "$val" == ".." || "$val" == *".."* ]]; then
    echo "ERROR: invalid ${label}: '${val}'" >&2
    return 1
  fi
  if [[ ! "$val" =~ ^[A-Za-z0-9._-]+$ ]]; then
    echo "ERROR: invalid ${label}: '${val}'" >&2
    return 1
  fi
}

_bead_ws_resolve_root() {
  local create_if_missing="${1:-0}"
  local raw="${BEAD_WS_ROOT:-/tmp}"
  if [[ -z "$raw" ]]; then
    echo "ERROR: BEAD_WS_ROOT must not be empty" >&2
    return 1
  fi
  # Strip trailing slashes (preserving "/" so the check below rejects it)
  while [[ "$raw" != "/" && "$raw" == */ ]]; do
    raw="${raw%/}"
  done
  if [[ "$raw" == "/" ]]; then
    echo "ERROR: BEAD_WS_ROOT must not be '/'" >&2
    return 1
  fi
  if [[ ! -d "$raw" ]]; then
    if [[ "$create_if_missing" == "1" ]]; then
      mkdir -p -- "$raw"
    else
      return 1
    fi
  fi
  local real_root
  real_root="$(cd -P -- "$raw" 2>/dev/null && pwd)"
  if [[ -z "$real_root" || "$real_root" == "/" ]]; then
    echo "ERROR: invalid BEAD_WS_ROOT: '${raw}'" >&2
    return 1
  fi
  printf '%s\n' "$real_root"
}

_bead_ws_state_file() {
  local root="$1" phase="$2" id="$3"
  printf '%s/.bead-ws-state-%s-%s\n' "$root" "$phase" "$id"
}

_bead_ws_target_dir_matches() {
  local root="$1" expected_prefix="$2" target="$3"
  [[ -d "$target" ]] || return 1
  local target_real
  target_real="$(cd -P -- "$target" 2>/dev/null && pwd)" || return 1
  [[ "$(dirname -- "$target_real")" == "$root" ]] || return 1
  [[ "$(basename -- "$target_real")" == "${expected_prefix}"* ]] || return 1
}

_bead_ws_is_safe_target() {
  local root="$1" phase="$2" id="$3" target="$4"
  [[ -n "$root" && "$root" != "/" && -n "$target" && "$target" == "/"* ]] || return 1
  [[ "$target" != "/" && "$target" != "$root" ]] || return 1
  # Never allow symlinks as the workspace target
  [[ ! -L "$target" ]] || return 1

  local parent base expected_prefix parent_real
  parent="$(dirname -- "$target")"
  base="$(basename -- "$target")"
  expected_prefix="bead-ws-${phase}-${id}-"

  [[ "$base" == "${expected_prefix}"* && "$base" != "$expected_prefix" ]] || return 1
  parent_real="$(cd -P -- "$parent" 2>/dev/null && pwd)" || return 1
  [[ "$parent_real" == "$root" ]] || return 1

  if [[ -e "$target" ]]; then
    _bead_ws_target_dir_matches "$root" "$expected_prefix" "$target" || return 1
  fi
  return 0
}

bead_ws_create() {
  local phase="${1:-}" id="${2:-}"
  _bead_ws_validate_token "phase" "$phase" || return 1
  _bead_ws_validate_token "bead id" "$id" || return 1

  local root state_file ws_dir tmp_state
  root="$(_bead_ws_resolve_root 1)" || return 1

  # Clean up any prior workspace registered for this (phase, id) first
  bead_ws_cleanup "$phase" "$id" || return 1

  ws_dir="$(mktemp -d "${root}/bead-ws-${phase}-${id}-XXXXXX")"
  state_file="$(_bead_ws_state_file "$root" "$phase" "$id")"
  tmp_state="${state_file}.tmp.$$"
  printf '%s\n' "$ws_dir" > "$tmp_state"
  mv -f -- "$tmp_state" "$state_file"
  printf '%s\n' "$ws_dir"
}

bead_ws_lookup() {
  local phase="${1:-}" id="${2:-}"
  _bead_ws_validate_token "phase" "$phase" || return 1
  _bead_ws_validate_token "bead id" "$id" || return 1

  local root state_file ws_dir
  root="$(_bead_ws_resolve_root 0)" || return 1
  state_file="$(_bead_ws_state_file "$root" "$phase" "$id")"
  [[ -f "$state_file" ]] || return 1

  IFS= read -r ws_dir < "$state_file" || true
  if ! _bead_ws_is_safe_target "$root" "$phase" "$id" "$ws_dir"; then
    return 1
  fi
  [[ -d "$ws_dir" ]] || return 1
  printf '%s\n' "$ws_dir"
}

bead_ws_cleanup() {
  local phase="${1:-}" id="${2:-}"
  _bead_ws_validate_token "phase" "$phase" || return 1
  _bead_ws_validate_token "bead id" "$id" || return 1

  local root state_file ws_dir
  if ! root="$(_bead_ws_resolve_root 0)"; then
    return 0
  fi
  state_file="$(_bead_ws_state_file "$root" "$phase" "$id")"
  if [[ ! -f "$state_file" ]]; then
    return 0
  fi

  IFS= read -r ws_dir < "$state_file" || true
  if ! _bead_ws_is_safe_target "$root" "$phase" "$id" "$ws_dir"; then
    echo "ERROR: refusing to delete unsafe workspace path: '${ws_dir}'" >&2
    return 1
  fi

  if [[ -d "$ws_dir" ]]; then
    rm -rf -- "$ws_dir"
  fi
  rm -f -- "$state_file"
}

bead_ws_resolve_clone_url() {
  local repo_spec="$1"
  local base="${GIT_REMOTE_BASE:-http://forgejo:3000}"
  base="${base%/}"
  if [[ "$repo_spec" == "http://"* || "$repo_spec" == "https://"* || "$repo_spec" == "git@"* || "$repo_spec" == "file://"* || "$repo_spec" == "/"* ]]; then
    printf '%s\n' "$repo_spec"
  elif [[ "$repo_spec" == *"/"* ]]; then
    printf '%s/%s.git\n' "$base" "${repo_spec%.git}"
  elif [[ -n "${GIT_ORG:-${GIT_USER:-}}" ]]; then
    printf '%s/%s/%s.git\n' "$base" "${GIT_ORG:-${GIT_USER}}" "${repo_spec%.git}"
  fi
}

_bead_ws_read_harness_siblings() {
  local cfg_path="$1"
  [[ -n "$cfg_path" && -f "$cfg_path" ]] || return 0
  HARNESS_CFG="$cfg_path" python3 - <<'PY'
import json
import os
import sys

cfg_path = os.environ["HARNESS_CFG"]
try:
    with open(cfg_path, encoding="utf-8") as fh:
        cfg = json.load(fh)
except Exception as exc:
    print(f"ERROR: invalid JSON in {cfg_path}: {exc}", file=sys.stderr)
    sys.exit(1)
if not isinstance(cfg, dict):
    print(f"ERROR: {cfg_path} must contain a JSON object", file=sys.stderr)
    sys.exit(1)
sibs = cfg.get("sibling_repos")
if sibs is None:
    sys.exit(0)
if not isinstance(sibs, list):
    print(f"ERROR: sibling_repos in {cfg_path} must be a JSON array", file=sys.stderr)
    sys.exit(1)
for item in sibs:
    if isinstance(item, str):
        spec = item.strip().rstrip("/")
        if spec:
            print(f"{spec}\t\t")
    elif isinstance(item, dict):
        spec = str(item.get("repo") or item.get("url") or "").strip().rstrip("/")
        custom_dir = str(item.get("dir") or item.get("name") or "").strip()
        custom_branch = str(item.get("branch") or "").strip()
        if spec:
            print(f"{spec}\t{custom_dir}\t{custom_branch}")
    else:
        print(f"ERROR: invalid sibling_repos entry in {cfg_path}: {item!r}", file=sys.stderr)
        sys.exit(1)
PY
}

_bead_ws_read_epic_siblings() {
  local epic_id="$1"
  [[ -n "$epic_id" ]] && command -v bd >/dev/null 2>&1 || return 0
  local bd_json
  bd_json="$(bd list --parent "$epic_id" --all --limit 0 --json 2>/dev/null || echo '[]')"
  BD_SIBLINGS_JSON="$bd_json" python3 - <<'PY'
import json
import os
import re

raw_bd = os.environ.get("BD_SIBLINGS_JSON", "[]")
idx = raw_bd.find("[")
if idx == -1:
    raise SystemExit(0)
try:
    beads = json.loads(raw_bd[idx:])
except ValueError:
    beads = []
if not isinstance(beads, list):
    raise SystemExit(0)
for bead in beads:
    if not isinstance(bead, dict):
        continue
    desc = bead.get("description") or ""
    m = re.search(r"^Repo:\s*([A-Za-z0-9_.:/@-]+)\s*$", desc, re.MULTILINE)
    if m:
        spec = m.group(1).strip().rstrip("/")
        if spec:
            print(f"{spec}\t\t")
PY
}

_bead_ws_dedup_siblings() {
  python3 -c '
import os, sys
seen = set()
for line in sys.stdin:
    line = line.rstrip("\r\n")
    if not line:
        continue
    parts = line.split("\t")
    spec = parts[0]
    custom_dir = parts[1] if len(parts) > 1 else ""
    custom_branch = parts[2] if len(parts) > 2 else ""
    base = custom_dir or os.path.basename(spec[:-4] if spec.endswith(".git") else spec)
    key = (base, spec)
    if base in seen or key in seen:
        continue
    seen.add(base)
    seen.add(key)
    print(f"{spec}\t{custom_dir}\t{custom_branch}")
'
}

_bead_ws_discover_siblings() {
  local primary_repo_dir="$1" epic_id="$2"
  local harness_out epic_out
  harness_out="$(_bead_ws_read_harness_siblings "${primary_repo_dir}/.pi-harness.json")" || return 1
  epic_out="$(_bead_ws_read_epic_siblings "$epic_id")" || return 1
  printf '%s\n%s\n' "$harness_out" "$epic_out" | _bead_ws_dedup_siblings
}

_bead_ws_checkout_sibling_branch() {
  local target_dir="$1" epic_id="$2" custom_branch="$3"
  if [[ -n "$custom_branch" ]]; then
    git -C "$target_dir" checkout -q -B "$custom_branch" "origin/${custom_branch}" || return 1
  elif [[ -n "$epic_id" ]] && git -C "$target_dir" rev-parse --verify --quiet "origin/epic/${epic_id}" >/dev/null 2>&1; then
    git -C "$target_dir" checkout -q -B "epic/${epic_id}" "origin/epic/${epic_id}" || return 1
  fi
}

_bead_ws_clone_one_sibling() {
  local ws_dir="$1" primary_name="$2" epic_id="$3" spec="$4" custom_dir="$5" custom_branch="$6"
  local repo_name target_dir clone_url
  if [[ -n "$custom_dir" ]]; then
    repo_name="$custom_dir"
  else
    repo_name="$(basename -- "${spec%.git}")"
  fi
  _bead_ws_validate_token "sibling repo name" "$repo_name" || return 1

  [[ "$repo_name" == "$primary_name" ]] && return 0
  target_dir="${ws_dir}/${repo_name}"
  [[ -e "$target_dir" ]] && return 0

  clone_url="$(bead_ws_resolve_clone_url "$spec")"
  if [[ -z "$clone_url" ]]; then
    echo "ERROR: cannot resolve clone URL for sibling repo '${spec}'" >&2
    return 1
  fi

  git clone -q "$clone_url" "$target_dir" || return 1
  _bead_ws_checkout_sibling_branch "$target_dir" "$epic_id" "$custom_branch" || return 1
}

bead_ws_clone_siblings() {
  local ws_dir="${1:-}" primary_repo_dir="${2:-}" bead_id="${3:-}" epic_id="${4:-}"
  if [[ -z "$ws_dir" || ! -d "$ws_dir" ]]; then
    echo "ERROR: workspace directory does not exist: '${ws_dir}'" >&2
    return 1
  fi
  if [[ -z "$primary_repo_dir" || ! -d "$primary_repo_dir" ]]; then
    echo "ERROR: primary repo directory does not exist: '${primary_repo_dir}'" >&2
    return 1
  fi
  if [[ -z "$bead_id" ]]; then
    echo "ERROR: bead_id is required" >&2
    return 1
  fi
  if [[ -z "$epic_id" && "$bead_id" == *.* ]]; then
    epic_id="${bead_id%%.*}"
  fi

  local primary_name discovered spec custom_dir custom_branch
  primary_name="$(basename -- "${primary_repo_dir%/}")"
  discovered="$(_bead_ws_discover_siblings "$primary_repo_dir" "$epic_id")" || return 1
  [[ -n "$discovered" ]] || return 0

  while IFS=$'\t' read -r spec custom_dir custom_branch; do
    [[ -n "$spec" ]] || continue
    _bead_ws_clone_one_sibling "$ws_dir" "$primary_name" "$epic_id" "$spec" "$custom_dir" "$custom_branch" || return 1
  done <<< "$discovered"
}
