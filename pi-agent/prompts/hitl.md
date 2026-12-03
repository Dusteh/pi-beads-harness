---
description: "Record the human's manual test (HITL) result for a needs-hitl bead: pass closes it, fail files a P0 bug bead"
argument-hint: "<bead-id> <pass|fail> [notes]"
---
Record the human's manual HITL test outcome for bead `$1` (`$2`).

1. Run `bd show $1 && bd label list $1`. Confirm `$1` is labeled `needs-hitl` (if not, stop and warn the user).
2. Depending on `$2`:
   - If `pass`:
     Determine `<repo>` and `<parent-branch>` (default `base`, or `bead/<blocked-id>` if `$1` blocks an open bead) from `bd show $1` / `bd comments $1`.
     Merge `bead/$1` into `<parent-branch>`, delete `bead/$1`, and close `$1`:
     `git -C <repo> checkout <parent-branch> && git -C <repo> merge --no-ff bead/$1 -m "Merge bead/$1 into <parent-branch>" && sha="$(git -C <repo> rev-parse --short HEAD)" && git -C <repo> branch -d bead/$1 && bd comment $1 "HITL PASSED: merged bead/$1 into <parent-branch> commit=${sha} | ${3:-Verified manually.}" && bd label remove $1 needs-hitl && bd close $1`
     Then show `bd ready --exclude-type=epic --exclude-label=in-progress,needs-review,needs-hitl`.
   - If `fail`:
     1. File an atomic P0 `bug` bead under the same parent epic describing the failure (`${3:-Manual HITL test failed}`), with `Repo`, `Base branch: bead/$1`, `Target files`, `Goal`, `Out of scope`, and `Verify`.
     2. Wire `bd dep add $1 <bug-id>` so `$1` is blocked by the fix.
     3. Move `$1` back to `needs-review`: `bd label remove $1 needs-hitl && bd label add $1 needs-review && bd comment $1 "HITL FAILED: filed P0 defect <bug-id> (${3:-see defect bead})"`
     4. Show `bd ready --exclude-type=epic --exclude-label=in-progress,needs-review,needs-hitl`.
   - Otherwise: explain usage (`/hitl <bead-id> pass [notes]` or `/hitl <bead-id> fail <what failed>`).
