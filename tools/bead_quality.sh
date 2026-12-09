#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'EOF'
Usage:
  bead-quality <repo-dir> [base-ref]
  bead-quality --all <repo-dir>

Runs deterministic code-quality checks over files touched in <base-ref>...HEAD
(or, with --all, over every file from git ls-files; no base ref needed):
  1. File size cap       (QUALITY_MAX_FILE_LINES, default 500)
  2. Lizard complexity   (QUALITY_MAX_CCN=15, QUALITY_MAX_FUNC_LEN=80, QUALITY_MAX_PARAMS=6)
  3. jscpd duplication   (QUALITY_MAX_DUP_PCT=5)
  4. ruff / shellcheck   (for touched .py / .sh files)

Exits 0 if all checks pass, 1 if any threshold is exceeded.
EOF
}

if [[ $# -lt 1 || "$1" == "-h" || "$1" == "--help" ]]; then
  usage
  exit 0
fi

all_mode=0
if [[ "$1" == "--all" ]]; then
  all_mode=1
  shift
  if [[ $# -lt 1 ]]; then
    usage >&2
    exit 2
  fi
fi

repo_dir="$1"
base_ref="${2:-}"

if [[ ! -d "$repo_dir/.git" ]]; then
  echo "ERROR: '$repo_dir' is not a git repository." >&2
  exit 2
fi

MAX_FILE_LINES="${QUALITY_MAX_FILE_LINES:-500}"
MAX_CCN="${QUALITY_MAX_CCN:-15}"
MAX_FUNC_LEN="${QUALITY_MAX_FUNC_LEN:-80}"
MAX_PARAMS="${QUALITY_MAX_PARAMS:-6}"
MAX_DUP_PCT="${QUALITY_MAX_DUP_PCT:-5}"
TEST_REGEX="${QUALITY_TEST_REGEX:-(^|/)tests?/|\.test\.|\.spec\.|Test\.java$|(^|/)test_[^/]*\.py$|_test\.go$}"

if [[ "$all_mode" -eq 0 && -z "$base_ref" ]]; then
  ref="$(git -C "$repo_dir" symbolic-ref --quiet --short refs/remotes/origin/HEAD 2>/dev/null || true)"
  if [[ -n "$ref" ]]; then
    base_ref="$ref"
  else
    for cand in origin/base origin/main origin/master origin/trunk origin/core base main master; do
      if git -C "$repo_dir" rev-parse --verify "$cand" >/dev/null 2>&1; then
        base_ref="$cand"
        break
      fi
    done
  fi
fi

if [[ "$all_mode" -eq 0 && -z "$base_ref" ]]; then
  echo "ERROR: could not determine base ref for '$repo_dir' (pass <base-ref> explicitly)." >&2
  exit 2
fi

if [[ "$all_mode" -eq 1 ]]; then
  if ! diff_out="$(git -C "$repo_dir" ls-files)"; then
    echo "ERROR: git ls-files failed" >&2
    exit 2
  fi
  mode_desc="mode=all"
else
  if ! diff_out="$(git -C "$repo_dir" diff --name-only "${base_ref}...HEAD")"; then
    echo "ERROR: git diff failed for ${base_ref}...HEAD" >&2
    exit 2
  fi
  mode_desc="base=${base_ref}"
fi

touched_files=()
py_files=()
sh_files=()
src_files=()
test_files=()
while IFS= read -r rel; do
  [[ -z "$rel" ]] && continue
  full="${repo_dir}/${rel}"
  [[ -f "$full" ]] || continue
  # Skip binary / lock / generated fixture files
  case "$rel" in
    *.lock|*-lock.json|*.png|*.jpg|*.jpeg|*.gif|*.svg|*.ico|*.pdf|*.zip|*.gz|*.jar|*.xlsx|*.xls|*.bin|*.exe|*.woff|*.woff2)
      continue
      ;;
  esac
  touched_files+=("$full")
  if [[ "$rel" =~ $TEST_REGEX ]]; then
    test_files+=("$full")
  else
    src_files+=("$full")
  fi
  case "$rel" in
    *.py) py_files+=("$full") ;;
    *.sh) sh_files+=("$full") ;;
  esac
done <<< "$diff_out"

echo "=== [bead-quality] repo=${repo_dir} ${mode_desc} touched=${#touched_files[@]} file(s) ==="
if [[ ${#touched_files[@]} -eq 0 ]]; then
  echo "No touched source files to check. PASS."
  exit 0
fi

failures=0

# 1. File size ceiling check
echo ""
echo "--- 1. File Size Check (max ${MAX_FILE_LINES} lines) ---"
oversized=0
for f in "${touched_files[@]}"; do
  lines="$(wc -l < "$f" | tr -d '[:space:]')"
  if [[ "$lines" -gt "$MAX_FILE_LINES" ]]; then
    echo "  FAIL: ${f} has ${lines} lines (> ${MAX_FILE_LINES})"
    oversized=$((oversized + 1))
  fi
done
if [[ "$oversized" -eq 0 ]]; then
  echo "  PASS (all ${#touched_files[@]} touched files <= ${MAX_FILE_LINES} lines)"
else
  failures=$((failures + 1))
fi

# 2. Lizard complexity / length / parameter check
echo ""
echo "--- 2. Lizard Complexity Check (CCN <= ${MAX_CCN}, len <= ${MAX_FUNC_LEN}, params <= ${MAX_PARAMS}) ---"
if ! command -v lizard >/dev/null 2>&1; then
  echo "  SKIP: lizard not installed"
elif [[ ${#src_files[@]} -eq 0 ]]; then
  echo "  PASS (no source files touched)"
elif lizard -C "$MAX_CCN" -L "$MAX_FUNC_LEN" -a "$MAX_PARAMS" -w "${src_files[@]}"; then
  echo "  PASS"
else
  echo "  FAIL: lizard reported complexity/length/parameter threshold violation(s)"
  failures=$((failures + 1))
fi

echo ""
echo "--- 2b. Lizard (test files, non-blocking) ---"
if ! command -v lizard >/dev/null 2>&1; then
  echo "  SKIP: lizard not installed"
elif [[ ${#test_files[@]} -eq 0 ]]; then
  echo "  PASS (no test files touched)"
elif lizard -C "$MAX_CCN" -L "$MAX_FUNC_LEN" -a "$MAX_PARAMS" -w "${test_files[@]}"; then
  echo "  PASS"
else
  echo "  WARN: lizard reported violation(s) in test files (non-blocking)"
fi

# 3. jscpd copy-paste duplication check
echo ""
echo "--- 3. jscpd Duplication Check (threshold <= ${MAX_DUP_PCT}%) ---"
if command -v jscpd >/dev/null 2>&1; then
  # Copy touched files into a temp dir preserving relative paths so jscpd scans only the epic footprint
  tmp_dup="$(mktemp -d)"
  trap 'rm -rf "$tmp_dup"' EXIT
  for f in "${touched_files[@]}"; do
    rel="${f#"${repo_dir}"/}"
    mkdir -p "${tmp_dup}/$(dirname "$rel")"
    cp "$f" "${tmp_dup}/${rel}"
  done
  if jscpd --threshold "$MAX_DUP_PCT" --no-tips "$tmp_dup"; then
    echo "  PASS"
  else
    echo "  FAIL: jscpd duplication exceeded ${MAX_DUP_PCT}%"
    failures=$((failures + 1))
  fi
else
  echo "  SKIP: jscpd not installed"
fi

# 4. Language-specific static checks (ruff for Python, shellcheck for Shell)
if [[ ${#py_files[@]} -gt 0 ]]; then
  echo ""
  echo "--- 4a. Ruff Python Lint & Complexity ---"
  py_rel_files=()
  for f in "${py_files[@]}"; do
    py_rel_files+=("${f#"${repo_dir}"/}")
  done
  echo "  cmd: ruff check --select E,F,W,C901 --config \"lint.mccabe.max-complexity=${MAX_CCN}\" ${py_rel_files[*]}"
  if command -v ruff >/dev/null 2>&1; then
    if ruff check --select E,F,W,C901 --config "lint.mccabe.max-complexity=${MAX_CCN}" "${py_files[@]}"; then
      echo "  PASS"
    else
      echo "  FAIL: ruff reported lint/complexity issue(s)"
      failures=$((failures + 1))
    fi
  else
    echo "  SKIP: ruff not installed"
  fi
fi

if [[ ${#sh_files[@]} -gt 0 ]]; then
  echo ""
  echo "--- 4b. ShellCheck ---"
  if command -v shellcheck >/dev/null 2>&1; then
    if shellcheck "${sh_files[@]}"; then
      echo "  PASS"
    else
      echo "  FAIL: shellcheck reported warning(s)/error(s)"
      failures=$((failures + 1))
    fi
  else
    echo "  SKIP: shellcheck not installed"
  fi
fi

echo ""
if [[ "$failures" -eq 0 ]]; then
  echo "=== [bead-quality] OVERALL: PASS (0 gate failures) ==="
  exit 0
else
  echo "=== [bead-quality] OVERALL: FAIL (${failures} gate(s) exceeded thresholds) ==="
  exit 1
fi
