from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__, gitlink, skills as skills_mod
from .distill import distill
from .handoff import handoff
from .ingest import find_sessions, load
from .scrub import Scrubber


def _root() -> Path:
    try:
        return gitlink.repo_root()
    except Exception:
        return Path.cwd()


def _resolve(arg: str | None, all_projects: bool = False) -> Path:
    if arg and Path(arg).is_file():
        return Path(arg)
    files = find_sessions(None if all_projects or arg else _root()) or (find_sessions(None) if arg else [])
    if arg:
        files = [p for p in files if arg in p.stem]
    if not files:
        sys.exit("retrace: no matching session found (try `retrace list --all`)")
    return files[0]


def _scrubber(args) -> Scrubber:
    sc = Scrubber(emails=not args.keep_emails, home_paths=not args.keep_paths)
    sc.add_env_files(_root())
    for spec in args.pattern or []:
        name, _, rx = spec.partition("=")
        sc.add_pattern(name, rx)
    return sc


def _load(args):
    session = load(_resolve(args.session, getattr(args, "all", False)))
    sc = _scrubber(args)
    if not args.no_scrub:
        sc.session(session)
    return session, sc


def _emit(text: str, out: str | None) -> None:
    if out:
        Path(out).write_text(text)
        print(f"wrote {out}", file=sys.stderr)
    else:
        sys.stdout.write(text)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="retrace", description=__doc__)
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def session_cmd(name, help):
        p = sub.add_parser(name, help=help)
        p.add_argument("session", nargs="?", help="path or id fragment (default: newest for this repo)")
        p.add_argument("-o", "--out")
        p.add_argument("--no-scrub", action="store_true", help="skip redaction (never share the result)")
        p.add_argument("--keep-emails", action="store_true")
        p.add_argument("--keep-paths", action="store_true")
        p.add_argument("--pattern", action="append", metavar="NAME=REGEX", help="extra redaction pattern")
        return p

    p = sub.add_parser("list", help="sessions for this repo")
    p.add_argument("--all", action="store_true", help="every project")
    p.add_argument("-n", type=int, default=15)
    session_cmd("scan", "report what would be redacted")
    session_cmd("export", "scrubbed session as normalized JSON")
    session_cmd("distill", "scrubbed session as a short Markdown record")
    session_cmd("handoff", "brief for resuming the session in another agent")
    p = session_cmd("skills", "extract reusable rules into agent instruction files")
    p.add_argument("--last", type=int, default=20, help="sessions to mine when none is named")
    p.add_argument("--min-sessions", type=int, default=1)
    p.add_argument("--write", nargs="*", metavar="TARGET", choices=list(skills_mod.TARGETS),
                   help="write to these harnesses (default when flag given: all)")
    p = sub.add_parser("attach", help="attach the trace behind a commit as git notes")
    p.add_argument("rev", nargs="?", default="HEAD")
    p.add_argument("--quiet", action="store_true")
    p.add_argument("--no-raw", action="store_true", help="store only the distilled record")
    sub.add_parser("install-hook", help="attach automatically after every commit")
    p = sub.add_parser("show", help="print the record attached to a commit")
    p.add_argument("rev", nargs="?", default="HEAD")
    p.add_argument("--raw", action="store_true")
    p = sub.add_parser("pr", help="Markdown PR comment for a commit range")
    p.add_argument("range", nargs="?", default="main..HEAD")
    p.add_argument("-o", "--out")

    a = ap.parse_args(argv)

    if a.cmd == "list":
        for path in find_sessions(None if a.all else _root())[: a.n]:
            s = load(path)
            first = next((e.text for e in s.events if e.kind == "prompt"), "")
            when = s.started.strftime("%Y-%m-%d %H:%M") if s.started else "?"
            sc = Scrubber()
            print(f"{when}  {s.source:<11} {s.id[:8]}  {sc.text(' '.join(first.split()))[:70]}")
        return 0

    if a.cmd == "scan":
        _, sc = _load(a)
        total = sum(sc.counts.values())
        print(f"{total} redactions" + (":" if total else ""))
        for kind, n in sc.counts.most_common():
            print(f"  {kind:<18} {n}")
        return 0

    if a.cmd == "export":
        s, _ = _load(a)
        _emit(json.dumps(s.to_dict(), indent=2, ensure_ascii=False) + "\n", a.out)
    elif a.cmd == "distill":
        s, _ = _load(a)
        _emit(distill(s), a.out)
    elif a.cmd == "handoff":
        s, _ = _load(a)
        _emit(handoff(s), a.out)
    elif a.cmd == "skills":
        sc = _scrubber(a)
        paths = [_resolve(a.session)] if a.session else find_sessions(_root())[: a.last]
        sessions = [load(p) for p in paths]
        if not a.no_scrub:
            for s in sessions:
                sc.session(s)
        block = skills_mod.render(skills_mod.extract(sessions), a.min_sessions)
        if a.write is None:
            _emit(block, a.out)
        else:
            for p in skills_mod.write(block, _root(), a.write or list(skills_mod.TARGETS)):
                print(f"updated {p}")
    elif a.cmd == "attach":
        r = gitlink.attach(a.rev, keep_raw=not a.no_raw)
        if not a.quiet:
            print(f"attached {r['sessions']} session(s) to {r['commit'][:7]}, {r['redactions']} redactions"
                  if r["attached"] else "no agent activity found for this commit")
    elif a.cmd == "install-hook":
        print(f"installed {gitlink.install_hook()}")
    elif a.cmd == "show":
        out = gitlink.show(a.rev, raw=a.raw)
        print(out if out else "no trace attached")
    elif a.cmd == "pr":
        _emit(gitlink.pr_comment(a.range), a.out)
    return 0
