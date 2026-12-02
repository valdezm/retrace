"""Ingest Claude Code session logs (~/.claude/projects/<encoded-cwd>/<session>.jsonl)."""
from __future__ import annotations

import json
import os
import re
import shlex
import time
from pathlib import Path

from .schema import Event, Session

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
_REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
_HARNESS_NOISE = re.compile(
    r"^\s*(<command-name>|<command-message>|<local-command-stdout>|<local-command-caveat>|Caveat: )")


def claude_dir() -> Path:
    return Path(os.environ.get("RETRACE_CLAUDE_DIR") or Path.home() / ".claude") / "projects"


def _flatten(content) -> str:
    """Tool-result content is a string or a list of blocks; reduce to text."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    parts = []
    for b in content:
        if isinstance(b, str):
            parts.append(b)
        elif isinstance(b, dict):
            parts.append(b.get("text") or f"[{b.get('type', 'block')}]")
    return "\n".join(parts)


def load_claude_code(path: str | Path) -> Session:
    s = Session(source="claude-code")
    calls: dict[str, Event] = {}
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue  # a session being written may end in a partial line
            kind = obj.get("type")
            if kind == "summary":
                s.title = s.title or obj.get("summary", "")
                continue
            if kind not in ("user", "assistant"):
                continue
            s.id = s.id or obj.get("sessionId", "")
            s.cwd = s.cwd or obj.get("cwd", "")
            s.branch = s.branch or obj.get("gitBranch", "")
            ts = obj.get("timestamp")
            side = bool(obj.get("isSidechain"))
            msg = obj.get("message") or {}
            content = msg.get("content")
            blocks = [{"type": "text", "text": content}] if isinstance(content, str) else (content or [])

            if kind == "assistant":
                s.model = msg.get("model") or s.model
                for b in blocks:
                    bt = b.get("type")
                    if bt == "thinking" and b.get("thinking"):
                        s.events.append(Event("thinking", ts, b["thinking"], sidechain=side))
                    elif bt == "text" and b.get("text", "").strip():
                        s.events.append(Event("text", ts, b["text"], sidechain=side))
                    elif bt == "tool_use":
                        inp = b.get("input") or {}
                        ev = Event("tool_call", ts, tool=b.get("name"), tool_id=b.get("id"),
                                   input=inp, sidechain=side)
                        if ev.tool in EDIT_TOOLS:
                            ev.path = inp.get("file_path") or inp.get("notebook_path")
                        calls[ev.tool_id] = ev
                        s.events.append(ev)
                continue

            for b in blocks:
                bt = b.get("type")
                if bt == "text":
                    text = _REMINDER.sub("", b.get("text", "")).strip()
                    if not text or obj.get("isMeta") or _HARNESS_NOISE.match(text):
                        continue
                    k = "interrupt" if text.startswith("[Request interrupted") else "prompt"
                    s.events.append(Event(k, ts, text, sidechain=side))
                elif bt == "tool_result":
                    ok = not b.get("is_error")
                    call = calls.get(b.get("tool_use_id"))
                    if call:
                        call.ok = ok
                        tur = obj.get("toolUseResult")
                        if call.path and isinstance(tur, dict) and tur.get("type") in ("create", "update"):
                            call.op = tur["type"]
                    s.events.append(Event("tool_result", ts, _flatten(b.get("content")),
                                          tool=call.tool if call else None,
                                          tool_id=b.get("tool_use_id"), ok=ok, sidechain=side))
    s.id = s.id or Path(path).stem
    return s


# --------------------------------------------------------------------------
# Codex CLI (~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl)
# --------------------------------------------------------------------------
def codex_dir() -> Path:
    return Path(os.environ.get("RETRACE_CODEX_DIR") or Path.home() / ".codex") / "sessions"


def _parse_patch(patch: str) -> list[tuple[str, str, str, str]]:
    """Split an apply_patch body into (path, op, old, new) per file."""
    out, path, op, old, new = [], None, "update", [], []

    def flush():
        if path:
            out.append((path, op, "\n".join(old), "\n".join(new)))

    for line in patch.splitlines():
        m = re.match(r"\*\*\* (Add|Update|Delete) File: (.+)", line)
        if m:
            flush()
            path, old, new = m.group(2).strip(), [], []
            op = {"Add": "create", "Update": "update", "Delete": "delete"}[m.group(1)]
        elif path is None or line.startswith(("***", "@@")):
            continue
        elif line.startswith("+"):
            new.append(line[1:])
        elif line.startswith("-"):
            old.append(line[1:])
        else:
            old.append(line[1:])
            new.append(line[1:])
    flush()
    return out


def load_codex(path: str | Path) -> Session:
    s = Session(source="codex")
    calls: dict[str, list[Event]] = {}

    def add_patch(ts, call_id, patch):
        evs = []
        for fpath, op, old, new in _parse_patch(patch):
            full = fpath if os.path.isabs(fpath) or not s.cwd else os.path.join(s.cwd, fpath)
            evs.append(Event("tool_call", ts, tool="apply_patch", tool_id=call_id, path=full,
                             op=op if op != "delete" else "update",
                             input={"old_string": old, "new_string": new}))
        calls[call_id] = evs
        s.events.extend(evs)

    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            ts = obj.get("timestamp")
            p = obj.get("payload") if isinstance(obj.get("payload"), dict) else obj
            typ = obj.get("type")
            if typ == "session_meta":
                s.id = s.id or p.get("id", "")
                s.cwd = s.cwd or p.get("cwd", "")
                s.branch = s.branch or ((p.get("git") or {}).get("branch") or "")
                continue
            if typ == "turn_context":
                s.model = p.get("model") or s.model
                s.cwd = s.cwd or p.get("cwd", "")
                continue
            if typ not in ("response_item", None):
                continue
            pt = p.get("type")
            if pt == "message":
                text = "\n".join(b.get("text", "") for b in p.get("content") or [] if isinstance(b, dict)).strip()
                if not text:
                    continue
                if p.get("role") == "assistant":
                    s.events.append(Event("text", ts, text))
                elif p.get("role") == "user" and not text.startswith(("<environment_context>", "<user_instructions>")):
                    s.events.append(Event("prompt", ts, text))
            elif pt == "reasoning":
                text = "\n".join(b.get("text", "") for b in p.get("summary") or [] if isinstance(b, dict)).strip()
                if text:
                    s.events.append(Event("thinking", ts, text))
            elif pt in ("function_call", "custom_tool_call", "local_shell_call"):
                call_id = p.get("call_id") or p.get("id") or ""
                name = p.get("name") or "shell"
                raw = p.get("arguments") if "arguments" in p else p.get("input", p.get("action"))
                try:
                    args = json.loads(raw) if isinstance(raw, str) else (raw or {})
                except json.JSONDecodeError:
                    args = {"input": raw}
                if name == "apply_patch":
                    add_patch(ts, call_id, args.get("input") or args.get("patch") or (raw if isinstance(raw, str) else ""))
                    continue
                cmd = args.get("command", args.get("cmd")) if isinstance(args, dict) else None
                if isinstance(cmd, list) and cmd and cmd[0] == "apply_patch":
                    add_patch(ts, call_id, cmd[1] if len(cmd) > 1 else "")
                    continue
                if isinstance(cmd, list):
                    cmd = cmd[2] if len(cmd) == 3 and cmd[1] in ("-lc", "-c") else shlex.join(map(str, cmd))
                if cmd is not None:
                    ev = Event("tool_call", ts, tool="Bash", tool_id=call_id, input={"command": cmd})
                else:
                    ev = Event("tool_call", ts, tool=name, tool_id=call_id, input=args if isinstance(args, dict) else {})
                calls[call_id] = [ev]
                s.events.append(ev)
            elif pt in ("function_call_output", "custom_tool_call_output", "local_shell_call_output"):
                call_id = p.get("call_id") or ""
                out, ok = p.get("output", ""), None
                if isinstance(out, str) and out.lstrip().startswith("{"):
                    try:
                        j = json.loads(out)
                        code = (j.get("metadata") or {}).get("exit_code")
                        ok = None if code is None else code == 0
                        out = j.get("output", out)
                    except (json.JSONDecodeError, AttributeError):
                        pass
                out = out if isinstance(out, str) else json.dumps(out)
                m = re.match(r"\s*Exit code: (\d+)", out)
                if ok is None and m:
                    ok = m.group(1) == "0"
                evs = calls.get(call_id, [])
                for ev in evs:
                    ev.ok = ok
                s.events.append(Event("tool_result", ts, out, tool=evs[0].tool if evs else None,
                                      tool_id=call_id, ok=ok))
    s.id = s.id or Path(path).stem
    return s


# --------------------------------------------------------------------------
# Harness-agnostic entry points
# --------------------------------------------------------------------------
def detect(path: str | Path) -> str:
    with open(path, encoding="utf-8", errors="replace") as f:
        for _, line in zip(range(20), f):
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if obj.get("schema", "").startswith("retrace/"):
                return "retrace"
            if "payload" in obj or obj.get("type") in ("session_meta", "response_item"):
                return "codex"
            if "sessionId" in obj or "parentUuid" in obj:
                return "claude-code"
    return "claude-code"


def load(path: str | Path) -> Session:
    kind = detect(path)
    if kind == "retrace":
        return Session.from_dict(json.loads(Path(path).read_text()))
    return load_codex(path) if kind == "codex" else load_claude_code(path)


def _first_cwd(path: Path) -> str:  # works for both log formats
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for _, line in zip(range(30), f):
                try:
                    obj = json.loads(line)
                    cwd = obj.get("cwd") or (obj.get("payload") or {}).get("cwd")
                except (json.JSONDecodeError, AttributeError):
                    continue
                if cwd:
                    return cwd
    except OSError:
        pass
    return ""


def find_sessions(root: str | Path | None = None, max_age_hours: float | None = None) -> list[Path]:
    """Session files from every supported harness for a project (or all), newest first."""
    cutoff = time.time() - max_age_hours * 3600 if max_age_hours else 0
    files: list[Path] = []
    if claude_dir().is_dir():
        files += claude_dir().glob("*/*.jsonl")
    if codex_dir().is_dir():
        files += codex_dir().rglob("rollout-*.jsonl")
    files = [p for p in files if p.stat().st_mtime >= cutoff]
    if root is not None:
        root = str(Path(root).resolve())
        encoded = re.sub(r"[^A-Za-z0-9]", "-", root)

        def belongs(p: Path) -> bool:
            if p.parent.name == encoded:
                return True
            cwd = _first_cwd(p)
            return bool(cwd) and (cwd == root or cwd.startswith(root + os.sep))

        files = [p for p in files if belongs(p)]
    return sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)
