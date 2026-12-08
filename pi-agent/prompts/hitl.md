---
description: "Record the human's HITL decision for a needs-hitl bead via bead-hitl (pass, fail, retry, review, decompose)"
argument-hint: "<bead-id> <pass|fail|retry|review|decompose> [notes]"
---
Record the human's HITL outcome for bead `$1` (`$2`).

1. If `$2` is one of `pass`, `fail`, `retry`, `review`, `decompose`:
   - Run via `bash`:
     `bead-hitl "$2" "$1" -- ${@:3}`
   - Pass all trailing note words after `--`; safely shell-quote or escape any notes containing quotes or special shell characters (e.g., `$`, `` ` ``, `"`, `'`, `\`, `;`, `|`, `(`) so they are delivered verbatim to `bead-hitl`.
   - Then show `bd ready --exclude-type=epic --exclude-label=in-progress,needs-review,needs-hitl,needs-plan,needs-decompose`.
2. Otherwise, explain usage:
   - `/hitl <bead-id> pass [notes]` — merge `bead/<id>` into `<parent-branch>`, push, delete branch, and close
   - `/hitl <bead-id> fail <what failed>` — file a P0 bug blocking `<id>` and move `<id>` to `needs-review`
   - `/hitl <bead-id> retry [guidance]` — return `<id>` to ready build queue (preserves `decomposed-once`)
   - `/hitl <bead-id> review [notes]` — move `<id>` to `needs-review`
   - `/hitl <bead-id> decompose [notes]` — hand `<id>` off to planner (`needs-decompose`)
   - (You can also post any of these `/hitl ...` commands directly as a comment on the Forgejo issue while `run-loop.sh` is running.)
