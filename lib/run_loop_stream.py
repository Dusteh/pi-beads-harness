"""Render Pi --mode json event stream from stdin as concise log lines."""
import datetime
import json
import sys
import time


def subagent_summary(partial):
    """Return a one-line summary for a pi-subagent partial result ('' if n/a)."""
    details = partial.get("details") or {}
    if not (isinstance(details, dict) and details.get("kind") == "pi-subagent"):
        return ""
    parts = []
    for r in details.get("results") or []:
        u = r.get("usage") or {}
        ctx_tok = u.get("contextTokens") or u.get("input") or 0
        last_tool = ""
        for m in reversed(r.get("messages") or []):
            if m.get("role") != "assistant":
                continue
            for c in reversed(m.get("content") or []):
                if isinstance(c, dict) and c.get("type") == "toolCall":
                    ta = str(c.get("arguments", ""))[:80].replace("\n", " ")
                    last_tool = f"{c.get('name', '?')} {ta}"
                    break
            if last_tool:
                break
        parts.append(f"{r.get('agent', '?')} t={u.get('turns', 0)} "
                     f"ctx={ctx_tok // 1000}k {last_tool}".strip())
    return " | ".join(parts)


def last_line(value):
    snip = str(value).strip().splitlines()
    return snip[-1][:160] if snip else ""


def update_line(ev):
    partial = ev.get("partialResult") or ev.get("result") or ""
    if not isinstance(partial, dict):
        return last_line(partial)
    msg_line = subagent_summary(partial)
    if msg_line:
        return msg_line
    content = partial.get("content") or []
    if isinstance(content, list) and content:
        first = content[0]
        partial = first.get("text", str(partial)) if isinstance(first, dict) else str(first)
    return last_line(partial)


def message_end_lines(ev):
    msg = ev.get("message") or {}
    if msg.get("role") != "assistant":
        return []
    out = []
    if msg.get("errorMessage") or msg.get("stopReason") == "error":
        out.append(f"[error] {msg.get('errorMessage') or msg.get('stopReason')}")
    for c in msg.get("content") or []:
        if isinstance(c, dict) and c.get("type") == "text":
            txt = (c.get("text") or "").strip()
            if txt:
                out.append(f"[assistant]\n{txt}")
    return out


def emit(ts, text):
    print(f"[{ts}] {text}", flush=True)


def main():
    last_update = ""
    turn_start_t = last_hb_t = time.monotonic()
    hb_chunks = 0
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        try:
            ev = json.loads(line)
        except ValueError:
            emit(ts, line)
            continue
        t = ev.get("type", "")
        name = ev.get("toolName", "?")
        if t == "turn_start":
            turn_start_t = last_hb_t = time.monotonic()
            hb_chunks = 0
            emit(ts, "... thinking")
        elif t == "message_update":
            hb_chunks += 1
            now_t = time.monotonic()
            if now_t - last_hb_t >= 15:
                sys.stderr.write(f"[{ts}] ... working ({int(now_t - turn_start_t)}s, "
                                 f"{hb_chunks} chunks)\n")
                sys.stderr.flush()
                last_hb_t = now_t
        elif t == "tool_execution_start":
            args = str(ev.get("args", ""))[:140].replace("\n", " ")
            emit(ts, f"-> {name} {args}")
        elif t == "tool_execution_update":
            msg_line = update_line(ev)
            if msg_line and msg_line != last_update:
                last_update = msg_line
                emit(ts, f"   [{name}] {msg_line}")
        elif t == "tool_execution_end":
            err = "ERR" if ev.get("isError") else "ok"
            res = str(ev.get("result", ""))[:180].replace("\n", " ")
            emit(ts, f"<- {name} ({err}): {res}")
            last_update = ""
        elif t == "message_end":
            for text in message_end_lines(ev):
                emit(ts, text)
        elif t in ("agent_end", "turn_end", "error") and ev.get("error"):
            emit(ts, f"[error] {ev.get('error')}")


if __name__ == "__main__":
    main()
