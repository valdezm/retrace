"""Compile a raw session into a short, reviewable record.

Heuristic and deterministic (no model call): keep the human's prompts, what
actually changed, how each turn ended and whether verification passed; drop
reads, searches, reasoning and failed attempts. An LLM pass can later rewrite
the "How it went" section into prose, taking this output as its input.
"""
from __future__ import annotations

import difflib
import re
from collections import OrderedDict
from datetime import datetime

from .schema import Event, Session

_VERIFY = re.compile(
    r"\b(pytest|unittest|tox|npm (?:run )?(?:test|lint|build)|yarn (?:test|lint|build)|pnpm (?:test|lint|build)|"
    r"cargo (?:test|check|clippy|build)|go (?:test|vet|build)|make\b|tsc\b|eslint|ruff|mypy|jest|vitest|rspec|phpunit)")
_NOISE_TOOLS = {"Read", "Grep", "Glob", "LS", "WebSearch", "WebFetch", "TodoWrite", "TaskCreate", "TaskUpdate", "ToolSearch"}


def variant(a: str, b: str) -> bool:
    """True when two commands are spellings of the same check (`pytest x` / `python -m pytest x`)."""
    sa, sb = set(a.split()), set(b.split())
    return a != b and (sa <= sb or sb <= sa)


def check_status(calls: list[Event], width: int = 100) -> "OrderedDict[str, dict]":
    """Test/lint/build commands with their run history and final state.

    state: passed | failed | superseded (never passed, but a variant spelling passed later)
    """
    checks: "OrderedDict[str, dict]" = OrderedDict()
    for n, e in enumerate(calls):
        cmd = (e.input or {}).get("command", "") if e.tool == "Bash" else ""
        if cmd and _VERIFY.search(cmd):
            c = checks.setdefault(_one_line(cmd, width), {"runs": [], "last": n})
            c["runs"].append(e.ok)
            c["last"] = n
    for cmd, c in checks.items():
        ok = c["runs"][-1]
        c["state"] = "passed" if ok else "failed" if ok is False else "unknown"
        if ok is False and any(o["runs"][-1] and o["last"] > c["last"] and variant(cmd, other)
                               for other, o in checks.items()):
            c["state"] = "superseded"
    return checks


def _clip(s: str, n: int) -> str:
    s = s.strip()
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def _one_line(s: str, n: int = 90) -> str:
    return _clip(" ".join(s.split()), n)


def _quote(s: str) -> str:
    return "\n".join("> " + line for line in s.strip().splitlines())


def edits_of(e: Event) -> list[tuple[str, str]]:
    """(old, new) text pairs for an edit-type tool call, whatever harness made it."""
    i = e.input or {}
    if isinstance(i.get("edits"), list):
        return [(x.get("old_string", ""), x.get("new_string", "")) for x in i["edits"]]
    if "old_string" in i or "new_string" in i:
        return [(i.get("old_string", ""), i.get("new_string", ""))]
    if "content" in i:
        return [("", i.get("content") or "")]
    if "new_source" in i:
        return [("", i.get("new_source") or "")]
    return []


def _delta(old: str, new: str) -> tuple[int, int]:
    add = rem = 0
    for line in difflib.ndiff(old.splitlines(), new.splitlines()):
        add += line.startswith("+ ")
        rem += line.startswith("- ")
    return add, rem


def _rel(path: str, cwd: str) -> str:
    return path[len(cwd):].lstrip("/") if cwd and path.startswith(cwd.rstrip("/") + "/") else path


def _turns(events: list[Event]) -> list[list[Event]]:
    """Split into turns: each starts at a human prompt (a leading turn may have none)."""
    turns: list[list[Event]] = []
    for e in events:
        if e.kind == "prompt" or not turns:
            turns.append([])
        turns[-1].append(e)
    return turns


def distill(session: Session, since: datetime | None = None, until: datetime | None = None,
            max_diffs: int = 5, diff_lines: int = 40) -> str:
    """Markdown record of `session`, optionally limited to events in (since, until]."""
    main = [e for e in session.events if not e.sidechain]
    window = [e for e in main
              if (since is None or (e.time and e.time > since))
              and (until is None or e.time is None or e.time <= until)]
    prompts_all = [e for e in main if e.kind == "prompt"]
    prompts = [e for e in window if e.kind == "prompt"]
    calls = [e for e in window if e.kind == "tool_call"]
    failed = [e for e in calls if e.ok is False]
    good_edits = [e for e in calls if e.path and e.ok is not False]
    cwd = session.cwd

    intent = prompts_all[0].text if prompts_all else ""
    title = session.title or _one_line(intent, 72) or session.id
    out: list[str] = [f"# Agent trace: {title}", ""]

    t0, t1 = (window[0].time, window[-1].time) if window else (None, None)
    mins = round((t1 - t0).total_seconds() / 60) if t0 and t1 else None
    meta = [f"session `{session.id[:8]}`", session.source]
    if session.model:
        meta.append(session.model)
    if session.branch:
        meta.append(f"branch `{session.branch}`")
    if mins is not None:
        meta.append(f"{mins} min")
    meta.append(f"{len(prompts)} prompts, {len(calls)} tool calls ({len(failed)} failed)")
    out += [" · ".join(meta), ""]

    if intent:
        out += ["## Intent", "", _quote(_clip(intent, 1200)), ""]

    steering = [p for p in prompts if p is not prompts_all[0]]
    if steering:
        out += ["## Steering", "", "Follow-up instructions the human gave, in order:", ""]
        out += [f"{n}. {_clip(' '.join(p.text.split()), 400)}" for n, p in enumerate(steering, 1)]
        out.append("")

    # -- what changed ---------------------------------------------------------
    files: "OrderedDict[str, dict]" = OrderedDict()
    for e in good_edits:
        f = files.setdefault(_rel(e.path, cwd), {"n": 0, "add": 0, "rem": 0, "created": False})
        f["n"] += 1
        if e.op == "create" or (e.op is None and e.tool == "Write" and f["n"] == 1):
            f["created"] = True
        for old, new in edits_of(e):
            a, r = _delta(old, new)
            f["add"] += a
            f["rem"] += r
    if files:
        out += ["## What changed", "", "| File | Edits | Lines |", "|---|---|---|"]
        for path, f in files.items():
            tag = " (new)" if f["created"] else ""
            out.append(f"| `{path}`{tag} | {f['n']} | +{f['add']} / -{f['rem']} |")
        out.append("")

    # -- verification ---------------------------------------------------------
    checks = check_status(calls)
    if checks:
        out += ["## Verification", ""]
        words = {"passed": "passed on last run", "failed": "**failed** on last run", "unknown": "no result recorded",
                 "superseded": "never passed; replaced by a working variant below"}
        for cmd, c in checks.items():
            runs = c["runs"]
            hist = f" (run {len(runs)}×, {runs.count(False)} failing)" if len(runs) > 1 else ""
            out.append(f"- `{cmd}`: {words[c['state']]}{hist}")
        out.append("")
    elif files:
        out += ["## Verification", "", "- No test, lint or build command was run after these edits.", ""]

    # -- per-turn narrative ----------------------------------------------------
    turns = [t for t in _turns(window) if any(e.kind in ("text", "tool_call") for e in t)]
    if turns:
        out += ["## How it went", ""]
    for n, turn in enumerate(turns, 1):
        head = turn[0]
        label = f"“{_one_line(head.text, 80)}”" if head.kind == "prompt" else "(continued from earlier)"
        out.append(f"**{n}. {label}**")
        tcalls = [e for e in turn if e.kind == "tool_call"]
        edited = list(OrderedDict.fromkeys(_rel(e.path, cwd) for e in tcalls if e.path and e.ok is not False))
        ran = list(OrderedDict.fromkeys(
            _one_line((e.input or {}).get("command", ""), 80)
            for e in tcalls if e.tool == "Bash" and e.ok is not False))
        nfail = sum(e.ok is False for e in tcalls)
        if edited:
            out.append("- Edited: " + ", ".join(f"`{p}`" for p in edited))
        if ran:
            more = f" (+{len(ran) - 5} more)" if len(ran) > 5 else ""
            out.append("- Ran: " + ", ".join(f"`{c}`" for c in ran[:5]) + more)
        if nfail:
            out.append(f"- Dead ends dropped: {nfail} failed tool call{'s' if nfail > 1 else ''}")
        if any(e.kind == "interrupt" for e in turn):
            out.append("- Interrupted by the human")
        last_text = next((e.text for e in reversed(turn) if e.kind == "text"), "")
        if last_text:
            out.append("- Outcome: " + _clip(" ".join(last_text.split()), 500))
        out.append("")

    # -- pivotal diffs ----------------------------------------------------------
    scored = []
    for e in good_edits:
        for old, new in edits_of(e):
            a, r = _delta(old, new)
            scored.append((a + r, e, old, new))
    scored.sort(key=lambda x: -x[0])
    if scored:
        out += ["## Pivotal diffs", ""]
        for size, e, old, new in scored[:max_diffs]:
            path = _rel(e.path, cwd)
            body = list(difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=2))[2:]
            if len(body) > diff_lines:
                body = body[:diff_lines] + [f"… {len(body) - diff_lines} more lines"]
            out += ["<details>", f"<summary><code>{path}</code>, {size} lines touched</summary>", "",
                    "```diff", *body, "```", "", "</details>", ""]
        if len(scored) > max_diffs:
            out += [f"{len(scored) - max_diffs} smaller edits not shown.", ""]

    # -- what was left out ---------------------------------------------------------
    noise = sum(1 for e in calls if e.tool in _NOISE_TOOLS)
    thinking = sum(1 for e in window if e.kind == "thinking")
    sub = sum(1 for e in session.events if e.sidechain)
    left = []
    if noise:
        left.append(f"{noise} read/search calls")
    if thinking:
        left.append(f"{thinking} reasoning blocks")
    if sub:
        left.append(f"{sub} sub-agent events")
    if failed:
        left.append(f"{len(failed)} failed calls")
    if left:
        out += ["## Left out", "", "Omitted from this record: " + ", ".join(left) + ".", ""]
        fails = [e for e in failed if e.tool == "Bash"]
        if fails:
            out += ["<details>", "<summary>Failed commands</summary>", ""]
            out += [f"- `{_one_line((e.input or {}).get('command', ''), 120)}`" for e in fails]
            out += ["", "</details>", ""]

    return "\n".join(out).rstrip() + "\n"
