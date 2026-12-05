#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'EOF'
Usage:
  bead-review start <bead-id>
  bead-review pass <bead-id> <repo-dir> <parent-branch> "<findings>"
  bead-review hitl <bead-id> <repo-dir> <parent-branch> "<findings>" [--steps "<numbered manual test steps>"] [--attach <file> ...] [--force]
  bead-review fail <bead-id> <repo-dir> "<findings>" "<filed-bug-ids>"
EOF
}

if [[ $# -lt 1 || "$1" == "-h" || "$1" == "--help" ]]; then
  usage
  exit 0
fi

action="$1"
shift

sync_forgejo() {
  if command -v forgejo-sync >/dev/null 2>&1; then
    forgejo-sync push || true
  fi
}

detect_root_branch() {
  local repo_dir="$1"
  if [[ -n "${ROOT_BRANCH:-}" ]]; then
    echo "$ROOT_BRANCH"
    return 0
  fi
  local ref=""
  ref="$(git -C "$repo_dir" symbolic-ref --quiet --short refs/remotes/origin/HEAD 2>/dev/null || true)"
  if [[ -z "$ref" ]] && git -C "$repo_dir" remote get-url origin >/dev/null 2>&1; then
    git -C "$repo_dir" remote set-head origin --auto >/dev/null 2>&1 || true
    ref="$(git -C "$repo_dir" symbolic-ref --quiet --short refs/remotes/origin/HEAD 2>/dev/null || true)"
  fi
  if [[ -n "$ref" ]]; then
    echo "${ref#origin/}"
    return 0
  fi
  local cand
  for cand in main base master trunk core; do
    if git -C "$repo_dir" rev-parse --verify "origin/${cand}" >/dev/null 2>&1 || git -C "$repo_dir" rev-parse --verify "${cand}" >/dev/null 2>&1; then
      echo "$cand"
      return 0
    fi
  done
  echo "base"
}

case "$action" in
  start)
    if [[ $# -lt 1 ]]; then
      echo "ERROR: bead-review start requires <bead-id>" >&2
      exit 2
    fi
    id="$1"
    labels="$(bd label list "$id" 2>/dev/null || true)"
    if ! grep -qw "needs-review" <<< "$labels"; then
      echo "PROTOCOL VIOLATION: $id is missing the needs-review label."
      exit 2
    fi

    show_json="$(bd show "$id" --json 2>/dev/null || echo '[]')"
    comments_json="$(bd comments "$id" --json 2>/dev/null || echo '[]')"
    deps_up_json="$(bd dep list "$id" --direction=up --json 2>/dev/null || echo '[]')"
    meta="$(SHOW_JSON="$show_json" COMMENTS_JSON="$comments_json" DEPS_UP_JSON="$deps_up_json" python3 -c '
import json, os, re, sys
def load_arr(raw):
    i = raw.find("[")
    if i == -1:
        return []
    try:
        data = json.loads(raw[i:])
        return data if isinstance(data, list) else []
    except Exception:
        return []

items = load_arr(os.environ.get("SHOW_JSON", ""))
if not items:
    sys.exit(1)
item = items[0]
desc = item.get("description") or ""
repo = ""
m = re.search(r"^Repo:\s*([A-Za-z0-9_.:/@-]+)", desc, re.MULTILINE)
if m:
    repo = m.group(1).rstrip("/")

parent = ""
comments = load_arr(os.environ.get("COMMENTS_JSON", "")) or (item.get("comments") or [])
for c in reversed(comments):
    txt = c.get("text") or c.get("body") or ""
    mp = re.search(r"\bparent=([A-Za-z0-9_./-]+)", txt)
    if mp:
        parent = mp.group(1)
        break
if not parent:
    mb = re.search(r"^Base branch:\s*([A-Za-z0-9_./-]+)", desc, re.MULTILINE)
    if mb:
        parent = mb.group(1).strip()
if not parent and (item.get("issue_type") or "").lower() == "bug":
    deps_up = load_arr(os.environ.get("DEPS_UP_JSON", ""))
    for dep in deps_up:
        dep_type = (dep.get("dependency_type") or "").lower()
        if dep_type and dep_type != "blocks":
            continue
        if (dep.get("issue_type") or "").lower() == "epic":
            continue
        dep_labels = set(dep.get("labels") or [])
        if (dep.get("status") or "").lower() != "closed" and dep.get("id") and "decomposed-parent" not in dep_labels:
            parent = "bead/" + str(dep["id"])
            break
if not parent:
    bid = str(item.get("id") or "")
    epic_id = str(item.get("parent") or "").strip()
    if not epic_id and "." in bid:
        epic_id = bid.split(".", 1)[0]
    if epic_id:
        parent = "epic/" + epic_id
print(repo)
print(parent)
')"
    repo_spec="$(sed -n '1p' <<< "$meta")"
    parent="$(sed -n '2p' <<< "$meta")"
    repo_name="$(basename "${repo_spec%.git}")"
    toplevel="$(git rev-parse --show-toplevel 2>/dev/null || true)"
    if [[ -n "$toplevel" && "$(basename "$toplevel")" == "$repo_name" ]]; then
      repo_dir="$toplevel"
      git -C "$repo_dir" fetch origin --prune >/dev/null 2>&1 || true
    else
      repo_dir="./${repo_name}"
      if [[ -d "${repo_dir}/.git" ]]; then
        git -C "$repo_dir" fetch origin --prune >/dev/null 2>&1 || true
      else
        if [[ "$repo_spec" == http://* || "$repo_spec" == https://* || "$repo_spec" == git@* ]]; then
          clone_url="$repo_spec"
        else
          clone_url="${GIT_REMOTE_BASE:-http://forgejo:3000}/${repo_spec%.git}.git"
        fi
        git clone -q "$clone_url" "$repo_dir"
      fi
    fi

    if [[ -z "$parent" ]]; then
      parent="$(detect_root_branch "$repo_dir")"
    fi

    is_decomposed_parent=false
    if grep -qw "decomposed-parent" <<< "$labels"; then
      is_decomposed_parent=true
    fi

    if [[ "$is_decomposed_parent" == "true" ]]; then
      if git -C "$repo_dir" rev-parse --verify "origin/$parent" >/dev/null 2>&1; then
        git -C "$repo_dir" checkout -B "$parent" "origin/$parent" >/dev/null
      else
        git -C "$repo_dir" checkout "$parent" >/dev/null
      fi
      echo "=== [bead-review] DECOMPOSED PARENT VALIDATION (children merged into $parent) ==="
      echo "bead=$id repo=$repo_dir branch=$parent parent=$parent decomposed_parent=true"
      echo ""
      bd show "$id"
      echo ""
      bd comments "$id"
      echo ""
      if bead-verify "$id" --repo-dir "$repo_dir"; then
        echo ""
        echo "=== [bead-review] VERIFY PASSED (exit=0) ==="
        echo "=== RECENT COMMITS ON $parent ==="
        git -C "$repo_dir" log --oneline -n 10
      else
        vrc=$?
        echo ""
        echo "=== [bead-review] VERIFY FAILED (exit=$vrc) — FILE P0 BUG(S) BLOCKING $id ==="
      fi
      exit 0
    fi

    if git -C "$repo_dir" rev-parse --verify "origin/bead/$id" >/dev/null 2>&1; then
      git -C "$repo_dir" checkout -B "bead/$id" "origin/bead/$id" >/dev/null
    elif git -C "$repo_dir" rev-parse --verify "bead/$id" >/dev/null 2>&1; then
      git -C "$repo_dir" checkout "bead/$id" >/dev/null
    else
      echo "PROTOCOL VIOLATION: branch bead/$id does not exist in $repo_dir."
      exit 2
    fi

    echo "=== [bead-review] CONTEXT ==="
    echo "bead=$id repo=$repo_dir branch=bead/$id parent=$parent"
    echo ""
    bd show "$id"
    echo ""
    bd comments "$id"
    echo ""
    if bead-verify "$id" --repo-dir "$repo_dir"; then
      parent_ref="$parent"
      if git -C "$repo_dir" rev-parse --verify "origin/$parent" >/dev/null 2>&1; then
        parent_ref="origin/$parent"
      fi
      echo ""
      echo "=== [bead-review] VERIFY PASSED (exit=0) ==="
      echo "=== DIFF STAT ($parent_ref...HEAD) ==="
      git -C "$repo_dir" diff --stat "$parent_ref...HEAD"
      echo "=== DIFF ($parent_ref...HEAD) ==="
      git -C "$repo_dir" diff "$parent_ref...HEAD" | head -n 400
    else
      vrc=$?
      echo ""
      echo "=== [bead-review] VERIFY FAILED (exit=$vrc) — SKIP DIFF REVIEW AND FILE P0 BUG(S) ==="
    fi
    ;;

  pass)
    if [[ $# -lt 4 ]]; then
      echo "ERROR: bead-review pass requires <bead-id> <repo-dir> <parent-branch> <findings>" >&2
      usage >&2
      exit 2
    fi
    id="$1"
    repo="$2"
    parent="$3"
    shift 3
    findings="$*"

    if [[ ! -d "$repo/.git" ]]; then
      echo "ERROR: repo not found at '$repo'" >&2
      exit 1
    fi

    labels="$(bd label list "$id" 2>/dev/null || true)"
    if git -C "$repo" remote get-url origin >/dev/null 2>&1; then
      git -C "$repo" fetch origin --prune >/dev/null 2>&1 || true
    fi
    if git -C "$repo" rev-parse --verify "$parent" >/dev/null 2>&1; then
      git -C "$repo" checkout "$parent"
      if git -C "$repo" rev-parse --verify "origin/$parent" >/dev/null 2>&1; then
        git -C "$repo" merge --ff-only "origin/$parent" >/dev/null 2>&1 || true
      fi
    elif git -C "$repo" rev-parse --verify "origin/$parent" >/dev/null 2>&1; then
      git -C "$repo" checkout -B "$parent" "origin/$parent"
    else
      echo "ERROR: parent branch '$parent' not found in '$repo'" >&2
      exit 1
    fi

    # Keep epic branch up-to-date with root branch before merging
    if [[ "$parent" == epic/* ]]; then
      root_branch="$(detect_root_branch "$repo")"
      root_ref=""
      if git -C "$repo" rev-parse --verify "origin/${root_branch}" >/dev/null 2>&1; then
        root_ref="origin/${root_branch}"
      elif git -C "$repo" rev-parse --verify "${root_branch}" >/dev/null 2>&1; then
        root_ref="${root_branch}"
      fi
      # Skip sync when bead/<id> already contains root: the bead merge brings it in.
      if [[ -n "$root_ref" ]] \
        && ! git -C "$repo" merge-base --is-ancestor "$root_ref" "$parent" >/dev/null 2>&1 \
        && ! git -C "$repo" merge-base --is-ancestor "$root_ref" "bead/$id" >/dev/null 2>&1; then
        if ! git -C "$repo" merge --no-edit "$root_ref" >/dev/null 2>&1; then
          git -C "$repo" merge --abort >/dev/null 2>&1 || true
          echo "ERROR: merge conflict syncing ${root_ref} into ${parent}" >&2
          exit 1
        fi
      fi
    fi

    if grep -qw "decomposed-parent" <<< "$labels"; then
      sha="$(git -C "$repo" rev-parse --short HEAD)"
      bd comment "$id" "REVIEW PASSED (decomposed parent verified on $parent, commit=${sha}): $findings"
      bd label remove "$id" needs-review || true
      bd label remove "$id" decomposed-parent || true
      bd close "$id"
      sync_forgejo
      echo "REVIEW PASSED: decomposed parent $id verified on $parent (commit=${sha}) and closed."
      exit 0
    fi

    git -C "$repo" merge --no-ff "bead/$id" -m "Merge bead/$id into $parent"
    sha="$(git -C "$repo" rev-parse --short HEAD)"

    if git -C "$repo" remote get-url origin >/dev/null 2>&1; then
      git -C "$repo" push origin "$parent"
      git -C "$repo" push origin --delete "bead/$id" || true
    fi
    git -C "$repo" branch -d "bead/$id" || true

    bd comment "$id" "REVIEW PASSED: merged bead/$id into $parent commit=${sha} | Findings: $findings"
    bd label remove "$id" needs-review || true
    bd close "$id"
    sync_forgejo
    echo "REVIEW PASSED: $id merged into $parent (commit=${sha}) and closed."
    ;;

  hitl)
    if [[ $# -lt 4 ]]; then
      echo "ERROR: bead-review hitl requires <bead-id> <repo-dir> <parent-branch> <findings> [--steps <manual-steps>]" >&2
      usage >&2
      exit 2
    fi
    id="$1"
    repo="$2"
    parent="$3"
    shift 3

    findings_parts=()
    manual_steps=""
    force_hitl=false
    attach_files=()
    while [[ $# -gt 0 ]]; do
      case "$1" in
        --steps)
          if [[ $# -lt 2 ]]; then
            echo "ERROR: --steps requires an argument" >&2
            exit 2
          fi
          manual_steps="$2"
          shift 2
          ;;
        --attach)
          if [[ $# -lt 2 ]]; then
            echo "ERROR: --attach requires a file path" >&2
            exit 2
          fi
          attach_files+=("$2")
          shift 2
          ;;
        --force)
          force_hitl=true
          shift
          ;;
        *)
          findings_parts+=("$1")
          shift
          ;;
      esac
    done
    details="${findings_parts[*]:-}"

    for af in "${attach_files[@]}"; do
      if [[ ! -f "$af" ]]; then
        echo "ERROR: --attach file not found: $af" >&2
        exit 2
      fi
    done

    # Auto-zip fixtures when multiple files or Forgejo-disallowed extensions (e.g. .ps1, .sh) are attached
    upload_files=()
    attach_display=""
    TMP_ZIP_DIR=""
    cleanup_hitl_zip() {
      if [[ -n "${TMP_ZIP_DIR:-}" && -d "$TMP_ZIP_DIR" ]]; then
        rm -rf "$TMP_ZIP_DIR"
      fi
    }
    trap cleanup_hitl_zip EXIT

    build_attach_upload() {
      cleanup_hitl_zip
      TMP_ZIP_DIR=""
      upload_files=()
      attach_display=""
      if [[ ${#attach_files[@]} -gt 0 ]]; then
        needs_zip=false
        if [[ ${#attach_files[@]} -gt 1 ]]; then
          needs_zip=true
        else
          ext="${attach_files[0]##*.}"
          ext="${ext,,}"
          case "$ext" in
            zip|gz|xlsx|csv|json|txt|md|pdf|png|jpg|jpeg|gif|svg|log) ;;
            *) needs_zip=true ;;
          esac
        fi

        if [[ "$needs_zip" == "true" ]]; then
          TMP_ZIP_DIR="$(mktemp -d)"
          zip_path="${TMP_ZIP_DIR}/${id}-hitl-fixtures.zip"
          python3 - "$zip_path" "${attach_files[@]}" <<'PY'
import pathlib, sys, zipfile
zip_path = pathlib.Path(sys.argv[1])
with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
    for raw in sys.argv[2:]:
        p = pathlib.Path(raw)
        zf.write(p, arcname=p.name)
PY
          upload_files=("$zip_path")
          inner_names="$(python3 -c 'import pathlib, sys; print(", ".join(pathlib.Path(x).name for x in sys.argv[1:]))' "${attach_files[@]}")"
          attach_display="$(basename "$zip_path") (contains: ${inner_names})"
        else
          upload_files=("${attach_files[@]}")
          attach_display="$(basename "${attach_files[0]}")"
        fi
      fi
    }
    build_attach_upload

    sha="unknown"
    if [[ -d "$repo/.git" ]]; then
      sha="$(git -C "$repo" rev-parse --short HEAD 2>/dev/null || echo unknown)"
    fi

    bead_json="$(bd show "$id" --json 2>/dev/null || true)"
    if [[ "$force_hitl" != "true" ]] && [[ "$details" != *"MISSING TOOLING"* ]]; then
      if BEAD_JSON="$bead_json" python3 -c '
import json, os, re, sys
raw = os.environ.get("BEAD_JSON", "")
i = raw.find("[")
if i == -1:
    sys.exit(1)
items = json.loads(raw[i:])
desc = (items[0].get("description") or "") if items else ""
m = re.search(r"^Manual test \(HITL\):\s*(.+)$", desc, re.MULTILINE)
if m and re.match(r"^(none|n/a)(\b|\s|\(|$)", m.group(1).strip(), re.IGNORECASE):
    sys.exit(0)
sys.exit(1)
'; then
        echo "PROTOCOL VIOLATION: $id declares 'Manual test (HITL): none'. Use 'bead-review pass' or 'bead-review fail' instead (or pass --force to override)." >&2
        exit 2
      fi
    fi

    hitl_attach_added=false
    hitl_excerpt_cmd=""
    hitl_excerpt_json=""
    hitl_forced_note=""
    if bd label list "$id" 2>/dev/null | grep -qw "hitl-required" && [[ "$details" != *"MISSING TOOLING"* ]]; then
      if [[ "$force_hitl" == "true" ]]; then
        hitl_forced_note="⚠ FORCED: output check bypassed"
      else
        hitl_comments="$(bd comments "$id" --json 2>/dev/null || echo '[]')"
        hitl_lines="$(COMMENTS_JSON="$hitl_comments" python3 -c '
import json, os, re
raw = os.environ.get("COMMENTS_JSON", "")
i = raw.find("[")
data = []
if i != -1:
    try:
        data = json.loads(raw[i:])
    except Exception:
        data = []
for c in reversed(data if isinstance(data, list) else []):
    txt = c.get("text") or c.get("body") or ""
    if "READY FOR REVIEW" in txt:
        e = re.search(r"^HITL-EXPECTED:[ \t]*(.+?)[ \t]*$", txt, re.MULTILINE)
        a = re.search(r"^HITL-ACTUAL-CMD:[ \t]*(.+?)[ \t]*$", txt, re.MULTILINE)
        if e and a:
            print(e.group(1))
            print(a.group(1))
        break
')"
        hitl_expected="$(printf '%s\n' "$hitl_lines" | sed -n 1p)"
        hitl_cmd="$(printf '%s\n' "$hitl_lines" | sed -n 2p)"
        if [[ -z "$hitl_expected" || -z "$hitl_cmd" ]]; then
          echo "ERROR: $id is hitl-required but its READY FOR REVIEW comment lacks HITL-EXPECTED/HITL-ACTUAL-CMD lines; nothing posted (use --force to bypass)." >&2
          exit 2
        fi
        if [[ "$hitl_expected" != /* && ! -f "$hitl_expected" ]]; then
          hitl_expected="$repo/$hitl_expected"
        fi
        if command -v hitl-output-check >/dev/null 2>&1; then
          hitl_checker=(hitl-output-check)
        else
          hitl_checker=(python3 "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/hitl_output_check.py")
        fi
        hitl_rc=0
        hitl_excerpt_json="$("${hitl_checker[@]}" --expected "$hitl_expected" --actual-cmd "$hitl_cmd" --cwd "$repo")" || hitl_rc=$?
        if [[ $hitl_rc -ne 0 ]]; then
          echo "ERROR: HITL output check failed (exit $hitl_rc); nothing posted, labels unchanged (use --force to bypass)." >&2
          echo "$hitl_excerpt_json" >&2
          exit 2
        fi
        hitl_excerpt_cmd="$hitl_cmd"
        dup=false
        for af in "${attach_files[@]}"; do
          if [[ "$(readlink -f "$af")" == "$(readlink -f "$hitl_expected")" ]]; then dup=true; fi
        done
        if [[ "$dup" != "true" ]]; then
          attach_files+=("$hitl_expected")
          hitl_attach_added=true
        fi
      fi
    fi

    if [[ "$hitl_attach_added" == "true" ]]; then
      build_attach_upload
    fi
    attach_names="$attach_display"

    comment_body="$(BEAD_JSON="$bead_json" ATTACH_NAMES="$attach_names" HITL_JSON="$hitl_excerpt_json" HITL_CMD="$hitl_excerpt_cmd" HITL_FORCED="$hitl_forced_note" python3 - "$id" "$parent" "$sha" "$details" "$manual_steps" <<'PY'
import json, os, re, sys

bid, parent, sha, details, explicit_steps = sys.argv[1:6]
raw_json = os.environ.get("BEAD_JSON", "")

def escape_html_outside_code(text: str) -> str:
    parts = re.split(r"(`[^`]*`)", text)
    out = []
    for idx, part in enumerate(parts):
        if idx % 2 == 1:
            out.append(part)
        else:
            out.append(part.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
    return "".join(out)

repo_slug = ""
desc_steps = ""
i = raw_json.find("[")
if i != -1:
    try:
        items = json.loads(raw_json[i:])
        desc = (items[0].get("description") or "") if items else ""
        m = re.search(r"^Repo:\s*([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)", desc, re.MULTILINE)
        if m:
            repo_slug = m.group(1).removesuffix(".git")
        # Extract multi-line "Manual test (HITL):" block from bead description as fallback
        mh = re.search(
            r"^Manual test \(HITL\):\s*(.+?)(?=\n[A-Z][A-Za-z0-9 ()/_-]*:\s|\Z)",
            desc,
            re.MULTILINE | re.DOTALL,
        )
        if mh:
            cand = mh.group(1).strip()
            if not re.match(r"^(none|n/a)(\b|\s|\(|$)", cand, re.IGNORECASE):
                desc_steps = cand
    except Exception:
        pass

findings = details.strip()
steps = explicit_steps.strip()

# Support legacy "Review findings: ... | Manual steps: ..." single-string format
if not steps:
    ms = re.search(r"\|\s*Manual steps:\s*(.+)$", findings, re.IGNORECASE | re.DOTALL)
    if ms:
        steps = ms.group(1).strip()
        findings = findings[: ms.start()].strip()

findings = re.sub(r"^Review findings:\s*", "", findings, flags=re.IGNORECASE).strip()

# Normalize literal "\n" sequences passed from shell arguments
findings = escape_html_outside_code(findings.replace("\\n", "\n"))
steps = (steps or desc_steps).replace("\\n", "\n").strip()

compare_part = f" — [Compare diff](/{repo_slug}/compare/{parent}...bead/{bid})" if repo_slug else ""

lines = [
    "### Manual Test Required (HITL)",
    "",
    f"**Branch:** `bead/{bid}` (`parent={parent}`, `commit={sha}`){compare_part}",
    "",
    "#### Review Findings",
    findings or "Automated `Verify` checks passed; awaiting manual verification.",
    "",
    "#### How to Test",
    "1. Checkout the branch locally:",
    "   ```bash",
    f"   git fetch origin && git checkout bead/{bid}",
    "   ```",
]

if steps:
    step_lines = [escape_html_outside_code(ln.rstrip()) for ln in steps.splitlines() if ln.strip()]
    if len(step_lines) == 1 and not re.match(r"^(\d+[.)]|[-*])\s+", step_lines[0]):
        lines.append(f"2. {step_lines[0]}")
    else:
        lines.append("2. Run the manual verification steps:")
        for ln in step_lines:
            cleaned = re.sub(r"^(\d+[.)]|[-*])\s+", "", ln.strip())
            lines.append(f"   - {cleaned}")
else:
    lines.append("2. Verify the behavior described in the ticket above and confirm no regressions.")

if os.environ.get("HITL_FORCED"):
    lines.extend(["", os.environ["HITL_FORCED"]])

if os.environ.get("HITL_JSON"):
    try:
        hres = json.loads(os.environ["HITL_JSON"])
        lines.extend([
            "", "#### Actual output excerpt (re-run by reviewer)",
            "```bash", os.environ.get("HITL_CMD", ""), "```",
            "```",
        ])
        hdr = hres.get("header_actual")
        lines.append(hdr if isinstance(hdr, str) else ",".join(hdr or []))
        lines.extend(hres.get("excerpt") or [])
        lines.extend(["```", f"Expected rows matched {hres.get('matched')}/{hres.get('total')}"])
    except Exception:
        pass

attach_list = [ln.strip() for ln in os.environ.get("ATTACH_NAMES", "").splitlines() if ln.strip()]
if attach_list:
    lines.extend(["", "#### Attached Test Fixtures (download from this Forgejo issue)"])
    for name in attach_list:
        lines.append(f"- `{name}`")

lines.extend([
    "",
    "#### How to Resolve (comment on this issue)",
    f"- `/hitl pass [notes]` — merge `bead/{bid}` into `{parent}` and close",
    f"- `/hitl fail <what failed>` — file a P0 bug blocking `{bid}`",
    "- `/hitl retry [guidance]` — return to ready build queue",
    "- `/hitl review [notes]` — return to `needs-review`",
    "- `/hitl decompose [notes]` — hand off to planner (`needs-decompose`)",
])

print("\n".join(lines))
PY
)"

    # Upload attachments BEFORE finalizing HITL comment so failed uploads fail loudly
    if [[ ${#upload_files[@]} -gt 0 ]]; then
      if ! command -v forgejo-sync >/dev/null 2>&1; then
        echo "ERROR: forgejo-sync not found; cannot upload --attach fixture(s) for $id" >&2
        exit 1
      fi
      forgejo-sync attach --bead "$id" "${upload_files[@]}"
    fi

    bd comment "$id" "$comment_body"
    bd label remove "$id" needs-review || true
    bd label add "$id" needs-hitl
    sync_forgejo
    echo "READY FOR MANUAL TEST (HITL): $id (commit=${sha})."
    ;;

  fail)
    if [[ $# -lt 4 ]]; then
      echo "ERROR: bead-review fail requires <bead-id> <repo-dir> <findings> <filed-bug-ids>" >&2
      usage >&2
      exit 2
    fi
    id="$1"
    repo="$2"
    findings="$3"
    bug_ids="$4"

    # Validate every cited bug ID exists in bd and is linked as a blocker of <id>
    read -ra bug_id_arr <<< "${bug_ids//,/ }"
    if [[ ${#bug_id_arr[@]} -eq 0 ]]; then
      echo "ERROR: bead-review fail requires at least one filed P0 bug ID." >&2
      exit 2
    fi
    for bid in "${bug_id_arr[@]}"; do
      [[ -z "$bid" ]] && continue
      if ! bd show "$bid" --json >/dev/null 2>&1; then
        echo "ERROR: cited bug ID '$bid' does not exist in bd." >&2
        exit 2
      fi
      bid_deps_up="$(bd dep list "$bid" --direction=up --json 2>/dev/null || echo '[]')"
      if ! DEPS_UP_JSON="$bid_deps_up" python3 -c '
import json, os, sys
raw = os.environ.get("DEPS_UP_JSON", "")
i = raw.find("[")
items = json.loads(raw[i:]) if i != -1 else []
target = sys.argv[1]
ok = any(
    str(x.get("id") or "") == target and (x.get("dependency_type") or "blocks").lower() == "blocks"
    for x in items
)
sys.exit(0 if ok else 1)
' "$id"; then
        echo "ERROR: cited bug ID '$bid' is not linked as a blocker of '$id' (run: bd dep add $id $bid)." >&2
        exit 2
      fi
    done

    sha="unknown"
    if [[ -d "$repo/.git" ]]; then
      sha="$(git -C "$repo" rev-parse --short HEAD 2>/dev/null || echo unknown)"
    fi

    bd comment "$id" "REVIEW FAILED (base branch: bead/$id, commit=${sha}): $findings | Filed P0 defects: $bug_ids"
    sync_forgejo
    echo "REVIEW FAILED: $id (commit=${sha}) | Filed P0 defects: $bug_ids"
    ;;

  *)
    echo "ERROR: unknown action '$action'" >&2
    usage >&2
    exit 2
    ;;
esac
