"""Turn past sessions into standing instructions for any agent.

Three signals, all deterministic:
  rule     a sentence in a human prompt phrased as a standing instruction
  command  a test/lint/build command that passed on its last run
  pitfall  a command that failed, followed shortly by a working variant

Candidates are counted across sessions and written into each harness's own
instruction file inside a managed block, so re-running updates in place.
"""
from __future__ import annotations

import re
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

from .distill import _VERIFY, variant
from .schema import Session

_CUE = re.compile(
    r"(?i)\b(always|never|don'?t|do not|must(?: not)?|make sure|prefer|instead of|rather than|we use|"
    r"from now on|avoid|no need to|only use|stop \w+ing|should(?: not|n'?t)?)\b")
_SENT = re.compile(r"(?<=[.!?])\s+|\n+")
BEGIN = "<!-- retrace:begin (generated from agent traces; edit outside this block) -->"
END = "<!-- retrace:end -->"

TARGETS = {
    "claude": "CLAUDE.md",
    "codex": "AGENTS.md",
    "cline": ".clinerules",
    "cursor": ".cursor/rules/retrace.mdc",
}


@dataclass
class Candidate:
    kind: str
    text: str
    sessions: set = field(default_factory=set)


def _cmd(c: str) -> str:
    c = re.sub(r"^\s*cd\s+\S+\s*&&\s*", "", c.strip())
    return " ".join(c.split())


def extract(sessions: list[Session]) -> list[Candidate]:
    found: "OrderedDict[tuple, Candidate]" = OrderedDict()

    def add(kind: str, text: str, sid: str) -> None:
        key = (kind, re.sub(r"\W+", " ", text.lower()).strip())
        found.setdefault(key, Candidate(kind, text)).sessions.add(sid)

    for s in sessions:
        main = [e for e in s.events if not e.sidechain]
        for e in main:
            if e.kind != "prompt":
                continue
            for sent in _SENT.split(e.text):
                sent = sent.strip(" -*\t")
                if 15 <= len(sent) <= 240 and _CUE.search(sent) and not sent.endswith("?"):
                    add("rule", sent, s.id)

        bash = [e for e in main if e.kind == "tool_call" and e.tool == "Bash" and (e.input or {}).get("command")]
        last: "OrderedDict[str, bool | None]" = OrderedDict()
        for e in bash:
            c = _cmd(e.input["command"])
            if _VERIFY.search(c) and len(c) <= 120 and "\n" not in e.input["command"]:
                last[c] = e.ok
        for c, ok in last.items():
            if ok:
                add("command", c, s.id)

        passed = {_cmd(e.input["command"]) for e in bash if e.ok}
        for i, e in enumerate(bash):
            bad = _cmd(e.input["command"])
            if e.ok is not False or bad in passed:   # it passed later: a real failure, not a wrong spelling
                continue
            for nxt in bash[i + 1:i + 5]:
                good = _cmd(nxt.input["command"])
                if nxt.ok and variant(bad, good) and max(len(bad), len(good)) <= 120:
                    add("pitfall", f"`{good}` works here; `{bad}` fails", s.id)
                    break

    order = {"rule": 0, "command": 1, "pitfall": 2}
    return sorted(found.values(), key=lambda c: (order[c.kind], -len(c.sessions)))


def render(cands: list[Candidate], min_sessions: int = 1) -> str:
    cands = [c for c in cands if len(c.sessions) >= min_sessions]
    sections = [("rule", "Standing instructions from the team"),
                ("command", "Commands that verify work in this repo"),
                ("pitfall", "Known pitfalls")]
    out = [BEGIN, "## Learned from past agent sessions", ""]
    for kind, title in sections:
        rows = [c for c in cands if c.kind == kind]
        if not rows:
            continue
        out += [f"### {title}", ""]
        for c in rows:
            text = f"`{c.text}`" if kind == "command" else c.text
            seen = f" (seen in {len(c.sessions)} sessions)" if len(c.sessions) > 1 else ""
            out.append(f"- {text}{seen}")
        out.append("")
    out.append(END)
    return "\n".join(out) + "\n"


def write(block: str, root: str | Path, targets: list[str]) -> list[Path]:
    written = []
    for t in targets:
        path = Path(root) / TARGETS[t]
        if t == "cline" and path.is_dir():
            path = path / "retrace.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        if t == "cursor":
            body = "---\ndescription: Rules learned from past agent sessions\nalwaysApply: true\n---\n\n" + block
        else:
            old = path.read_text() if path.exists() else ""
            if BEGIN in old and END in old:
                body = old[:old.index(BEGIN)] + block.rstrip("\n") + old[old.index(END) + len(END):]
            else:
                body = (old.rstrip("\n") + "\n\n" if old.strip() else "") + block
        path.write_text(body)
        written.append(path)
    return written
