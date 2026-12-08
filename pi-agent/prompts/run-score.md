---
description: "Run deterministic codebase quality grading on a repository and persist its scorecard"
argument-hint: "<owner/repo>"
---
Grade repository `$1` using `repo-score` and display its scorecard and top improvement areas.

1. **Validate the repo slug argument:**
   - Check that `$1` is provided and matches `<owner/repo>` (non-empty, contains a single `/`, and no whitespace).
   - If `$1` is missing or invalid, **STOP immediately** and print usage:
     `Usage: /run-score <owner/repo>`

2. **Run deterministic grading:**
   - Run via `bash`:
     `repo-score run "$1"`
   - If `repo-score run` exits non-zero, **STOP immediately** and report the exact error output to the user.

3. **Display results:**
   - Show the full scorecard (overall score, grade, commit SHA, and per-category breakdown).
   - Highlight the top improvement areas (highest-impact offenders / lowest-scoring categories) clearly and concisely.
