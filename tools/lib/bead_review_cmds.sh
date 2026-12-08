#!/usr/bin/env bash
# hitl and fail subcommand bodies for bead-review (sourced, not executed).
# Relies on usage() and sync_forgejo from the caller / bead_common.sh.

cmd_hitl() {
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
          hitl_checker=(python3 "$(dirname "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")")/hitl_output_check.py")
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
    bead_ws_cleanup review "$id"
    echo "READY FOR MANUAL TEST (HITL): $id (commit=${sha})."
}

cmd_fail() {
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
    bead_ws_cleanup review "$id"
    echo "REVIEW FAILED: $id (commit=${sha}) | Filed P0 defects: $bug_ids"
}
