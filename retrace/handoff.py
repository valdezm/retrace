"""Brief that lets a different agent pick up where a session stopped."""
from __future__ import annotations

from collections import OrderedDict

from .distill import _clip, _quote, _rel, check_status
from .schema import Session


def handoff(session: Session) -> str:
    main = [e for e in session.events if not e.sidechain]
    prompts = [e for e in main if e.kind == "prompt"]
    calls = [e for e in main if e.kind == "tool_call"]
    out = ["# Handoff: continue this task", "",
           f"This work was started in another coding agent ({session.source}"
           + (f", branch `{session.branch}`" if session.branch else "") + "). "
           "Read the state below, check it against the working tree, and continue. "
           "Do not redo steps that are already done.", ""]
    if prompts:
        out += ["## Original request", "", _quote(_clip(prompts[0].text, 1500)), ""]
    if len(prompts) > 1:
        out += ["## Instructions given since (still in force)", ""]
        out += [f"{n}. {_clip(' '.join(p.text.split()), 400)}" for n, p in enumerate(prompts[1:], 1)]
        out.append("")

    files = list(OrderedDict.fromkeys(_rel(e.path, session.cwd) for e in calls if e.path and e.ok is not False))
    checks = {c: v for c, v in check_status(calls).items() if v["state"] != "superseded"}
    out += ["## State so far", ""]
    out.append("- Files already changed: " + (", ".join(f"`{f}`" for f in files) if files else "none"))
    for c, v in checks.items():
        out.append(f"- `{c}`: {dict(passed='passing', failed='FAILING').get(v['state'], 'unknown')} at last run")
    if not checks:
        out.append("- Nothing has been verified yet.")
    out.append("")

    last_text = next((e.text for e in reversed(main) if e.kind == "text"), "")
    tail = main[-1] if main else None
    out += ["## Where it stopped", ""]
    if tail is not None and tail.kind == "prompt":
        out += ["The last human message was never answered:", "", _quote(_clip(tail.text, 800)), ""]
    elif tail is not None and tail.kind == "interrupt":
        out += ["The human interrupted the previous agent mid-step.", ""]
    if last_text:
        out += ["Previous agent's last message:", "", _quote(_clip(last_text, 1000)), ""]

    failing = [c for c, v in checks.items() if v['state'] == 'failed']
    out += ["## Next step", ""]
    if tail is not None and tail.kind == "prompt":
        out.append("Act on the unanswered message above.")
    elif failing:
        out.append(f"Get `{failing[-1]}` passing, then report back.")
    elif files and not checks:
        out.append("Verify the changes (tests, lint or build), then report back.")
    else:
        out.append("Confirm the work matches the request and ask the human what remains.")
    return "\n".join(out) + "\n"
