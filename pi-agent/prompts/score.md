---
description: "Display the latest saved codebase quality scorecard and breakdown for a repository"
argument-hint: "<owner/repo>"
---
Show the latest persisted quality scorecard for repository `$1`.

1. **Validate the repo slug argument:**
   - Check that `$1` is provided and matches `<owner/repo>` (non-empty, contains a single `/`, and no whitespace).
   - If `$1` is missing or invalid, **STOP immediately** and print usage:
     `Usage: /score <owner/repo>`

2. **Fetch saved scorecard:**
   - Run via `bash`:
     `repo-score show "$1"`
   - If `repo-score show` exits non-zero (for example, no saved score exists yet for `$1`), **STOP immediately** and report the exact error output (including running `/run-score <owner/repo>` first).

3. **Display results:**
   - Present the latest saved score, grade, commit SHA, timestamp, and category breakdown cleanly to the user.
