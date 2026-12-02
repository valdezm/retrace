"""Harness-neutral intermediate representation for an agent session.

Every ingester (Claude Code today; Codex, Cursor, ... later) emits this shape,
and everything downstream (scrub, distill, git linking) only reads this shape.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

SCHEMA = "retrace/0.1"

# prompt       what the human typed
# thinking     model reasoning
# text         model prose shown to the human
# tool_call    model asked to run a tool (file edits are tool_calls with `path` set)
# tool_result  what the tool returned
# interrupt    human stopped the agent
KINDS = ("prompt", "thinking", "text", "tool_call", "tool_result", "interrupt")


def parse_ts(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


@dataclass
class Event:
    kind: str
    ts: str | None = None
    text: str = ""
    tool: str | None = None
    tool_id: str | None = None
    input: dict[str, Any] | None = None
    ok: bool | None = None          # tool_call / tool_result: did it succeed
    path: str | None = None         # file touched, for edit-type tool calls
    op: str | None = None           # "create" | "update" for edit-type tool calls
    sidechain: bool = False         # produced by a sub-agent

    @property
    def time(self) -> datetime | None:
        return parse_ts(self.ts)


@dataclass
class Session:
    id: str = ""
    source: str = ""                # "claude-code", ...
    cwd: str = ""
    branch: str = ""
    model: str = ""
    title: str = ""
    events: list[Event] = field(default_factory=list)

    @property
    def started(self) -> datetime | None:
        return next((e.time for e in self.events if e.time), None)

    @property
    def ended(self) -> datetime | None:
        return next((e.time for e in reversed(self.events) if e.time), None)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["events"] = [{k: v for k, v in e.items() if v not in (None, "", False) or k == "ok" and v is False}
                       for e in d["events"]]
        return {"schema": SCHEMA, **d}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Session":
        d = {k: v for k, v in d.items() if k != "schema"}
        events = [Event(**e) for e in d.pop("events", [])]
        return cls(**d, events=events)
