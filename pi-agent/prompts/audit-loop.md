---
description: Audit recent Pi sessions, bd state, and harness guardrails; propose concrete process improvements (read-only until approved)
argument-hint: "[num-sessions=2]"
---
Audit the last `${1:-2}` completed Pi sessions for this workspace and propose concrete improvements to the `bd` + Pi workflow. **Do not edit any code, `AGENTS.md`, or prompt files until the user approves your proposed changes.**

1. **Summarize recent sessions (never `read` raw `.jsonl` files directly):**
   Run this compact Python summary via `bash` (skips the newest/current session file and inspects the `${1:-2}` sessions before it):
   ```bash
   python3 - <<'EOF'
   import json, glob, os
   cwd_slug = "--" + os.getcwd().strip("/").replace("/", "-") + "--"
   files = sorted(glob.glob(os.path.expanduser(f"~/.pi/agent/sessions/{cwd_slug}/*.jsonl")))
   targets = files[-(int("${1:-2}") + 1):-1] if len(files) > 1 else files
   for p in targets:
       print("===", os.path.basename(p))
       turns = errs = compactions = truncations = full_writes = 0
       peak_tok = max_think = 0
       tool_counts = {}
       err_samples = []
       with open(p) as f:
           for i, line in enumerate(f, 1):
               d = json.loads(line)
               t = d.get("type")
               msg = d.get("message", d)
               if t == "compaction":
                   compactions += 1
               elif t == "thinking_level_change":
                   print(f"  thinking={d.get('thinkingLevel')}")
               elif msg.get("role") == "assistant":
                   turns += 1
                   u = msg.get("usage") or {}
                   peak_tok = max(peak_tok, u.get("totalTokens") or 0)
                   if msg.get("stopReason") in ("length", "aborted"):
                       truncations += 1
                   for c in (msg.get("content") or []):
                       if not isinstance(c, dict): continue
                       if c.get("type") == "thinking":
                           max_think = max(max_think, len(c.get("thinking") or ""))
                       elif c.get("type") == "toolCall":
                           name = c.get("name", "?")
                           tool_counts[name] = tool_counts.get(name, 0) + 1
                           if name == "write" and len(str((c.get("arguments") or {}).get("content", ""))) > 2000:
                               full_writes += 1
               elif msg.get("role") == "toolResult" and msg.get("isError"):
                   errs += 1
                   if len(err_samples) < 5:
                       err_samples.append(f"L{i} {msg.get('toolName')}: {str(msg.get('content'))[:100]}")
       print(f"  turns={turns} peak_tok={peak_tok} max_think_chars={max_think} trunc/abort={truncations} compactions={compactions} tool_errs={errs} large_writes={full_writes}")
       print(f"  tools={tool_counts}")
       for e in err_samples:
           print(f"  ERR: {e}")
   EOF
   ```

2. **Check `bd` queue & model runtime config:**
   Run: `bd status && bd list --label needs-review && docker model configure show`

3. **Diagnose against these 4 checklists:**
   - **Context & truncation:** Any `peak_tok` near `contextWindow`, compactions, `stopReason=length`, or reading files outside `Target files`?
   - **Thinking & loops:** Any `max_think_chars > 8000` or `aborted` turns?
   - **Tool efficiency:** Repeated tool errors, redundant bash probes, or large `write` calls on existing files?
   - **Protocol compliance:** Did `/work-bead` stop at `needs-review` without self-closing? Did `/review-bead` close on pass or file P0 defect beads on fail?

4. **Output a concise Audit Report & stop for approval:**
   - **What went well** (2–3 bullets)
   - **Bottlenecks / issues found** (max 3, backed by numbers from step 1)
   - **Proposed tweaks** (exact 1-line changes to `~/.pi/agent/AGENTS.md`, `~/.pi/agent/prompts/*.md`, `.pi-lsp.json`, or `docker model configure`)
   - **Filing harness feedback tickets:** When filing `bd` tickets for harness/tooling issues, ALWAYS set `Repo: ${HARNESS_REPO}` (default `<GIT_ORG>/pi-beads-harness`, i.e. `llm_org/pi-beads-harness`), add label `needs-plan`, and run `forgejo-sync sync` so they sync to the `pi-beads-harness` repository in Forgejo (fail fast and alert the user if Forgejo is unreachable).
   - Ask the user which tweaks to apply and **stop**.
