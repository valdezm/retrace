"""Attach traces to commits with git notes, and assemble them for a PR.

Notes keep the trace inside the repository (nothing leaves the machine until
you push the notes ref yourself) without touching the working tree or the
commit hash.
  refs/notes/retrace       distilled Markdown record, one per commit
  refs/notes/retrace-raw   full scrubbed trace as JSON
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .distill import distill
from .ingest import find_sessions, load
from .scrub import Scrubber

REF, RAW_REF = "retrace", "retrace-raw"
MARK = "# retrace post-commit hook"


def git(*args: str, cwd: str | Path | None = None, check: bool = True) -> str:
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if check and r.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout.strip() if r.returncode == 0 else ""


def repo_root(cwd: str | Path | None = None) -> Path:
    return Path(git("rev-parse", "--show-toplevel", cwd=cwd))


def _note(ref: str, rev: str, body: str, root: Path) -> None:
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
        f.write(body)
    try:
        git("notes", f"--ref={ref}", "add", "-f", "-F", f.name, rev, cwd=root)
    finally:
        os.unlink(f.name)


def attach(rev: str = "HEAD", cwd: str | Path | None = None, max_age_hours: float = 72,
           keep_raw: bool = True) -> dict:
    """Find the agent activity that produced `rev` and attach it as git notes.

    Only events after the parent commit and up to this commit are included, so
    a long session spread over several commits is split between them.
    """
    root = repo_root(cwd)
    until = datetime.fromtimestamp(int(git("log", "-1", "--format=%ct", rev, cwd=root)), timezone.utc)
    parent = git("log", "-1", "--format=%ct", f"{rev}~1", cwd=root, check=False)
    since = datetime.fromtimestamp(int(parent), timezone.utc) if parent else None

    scrubber = Scrubber()
    scrubber.add_env_files(root)
    records, raws = [], []
    for path in reversed(find_sessions(root, max_age_hours=max_age_hours)):
        session = load(path)
        hits = [e for e in session.events if e.time
                and (since is None or e.time > since) and e.time <= until.replace(microsecond=999999)]
        if not any(e.kind == "tool_call" for e in hits):
            continue
        scrubber.session(session)
        records.append(distill(session, since=since, until=until.replace(microsecond=999999)))
        raws.append(session.to_dict())
    if not records:
        return {"attached": False, "sessions": 0, "redactions": 0}
    sha = git("rev-parse", rev, cwd=root)
    _note(REF, sha, "\n---\n\n".join(records), root)
    if keep_raw:
        _note(RAW_REF, sha, json.dumps(raws, ensure_ascii=False), root)
    return {"attached": True, "sessions": len(records), "redactions": sum(scrubber.counts.values()),
            "commit": sha}


def install_hook(cwd: str | Path | None = None) -> Path:
    root = repo_root(cwd)
    hooks = Path(git("rev-parse", "--git-path", "hooks", cwd=root))
    hooks = hooks if hooks.is_absolute() else root / hooks
    hooks.mkdir(parents=True, exist_ok=True)
    hook = hooks / "post-commit"
    pkg_parent = Path(__file__).resolve().parent.parent
    line = (f'{MARK}\nPYTHONPATH="{pkg_parent}${{PYTHONPATH:+:$PYTHONPATH}}" '
            f'"{sys.executable}" -m retrace attach --quiet >/dev/null 2>&1 || true\n')
    if hook.exists():
        body = hook.read_text()
        if MARK in body:
            return hook
        hook.write_text(body.rstrip("\n") + "\n\n" + line)
    else:
        hook.write_text("#!/bin/sh\n" + line)
    hook.chmod(0o755)
    return hook


def show(rev: str = "HEAD", cwd: str | Path | None = None, raw: bool = False) -> str:
    return git("notes", f"--ref={RAW_REF if raw else REF}", "show", rev, cwd=cwd, check=False)


def pr_comment(rev_range: str, cwd: str | Path | None = None) -> str:
    """One Markdown comment covering every traced commit in `rev_range` (e.g. main..HEAD)."""
    root = repo_root(cwd)
    shas = git("rev-list", "--reverse", rev_range, cwd=root).split()
    parts, traced = [], 0
    for sha in shas:
        subject = git("log", "-1", "--format=%s", sha, cwd=root)
        note = show(sha, cwd=root)
        if not note:
            parts.append(f"- `{sha[:7]}` {subject}: no agent trace")
            continue
        traced += 1
        # demote the record's headings so they nest under the commit
        body = "\n".join("##" + l if l.startswith("#") else l for l in note.splitlines())
        parts.append(f"<details>\n<summary><code>{sha[:7]}</code> {subject}</summary>\n\n{body}\n\n</details>")
    head = (f"## Agent trace summary\n\n{traced} of {len(shas)} commits in `{rev_range}` were made with a "
            f"coding agent. Each record below keeps the prompts, changes and verification, "
            f"and drops dead ends. Secrets were redacted locally before storage.\n")
    return head + "\n" + "\n\n".join(parts) + "\n"
