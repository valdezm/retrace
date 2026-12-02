# retrace

Local-first capture, scrubbing and distillation of coding-agent sessions.
Pure Python standard library, no network calls, no model calls.

```
agent logs on disk ──▶ ingest ──▶ one schema ──▶ scrub ──▶ distill ──▶ git notes ──▶ PR comment
(Claude Code, Codex)                               │
                                                   ├──▶ skills  ──▶ CLAUDE.md / AGENTS.md / .clinerules / Cursor rules
                                                   └──▶ handoff ──▶ brief for a different agent
```

## Install

```sh
pip install -e .        # or run without installing: PYTHONPATH=. python3 -m retrace ...
```

## 1. Local-first capture and scrubbing

```sh
retrace list                 # sessions for the current repo, from every supported agent
retrace scan                 # what would be redacted in the newest session (counts only)
retrace export -o trace.json # scrubbed session in the neutral schema
```

Redaction runs in layers: literal values from the repo's own `.env*` files, known
credential formats (AWS, GitHub, Anthropic, OpenAI, Slack, Stripe, Google, JWT, PEM,
bearer tokens, URL credentials), assignments to secret-looking names, leftover
high-entropy strings, emails, and absolute project/home paths. The same secret
always gets the same placeholder (`[REDACTED:github_token#1]`) so the trace stays
readable. Add your own with `--pattern NAME=REGEX`.

## 2. Trace to PR

```sh
retrace distill              # short Markdown record of the newest session
retrace install-hook         # post-commit hook: attach the record to every commit
retrace show HEAD            # the record attached to a commit (--raw for full JSON)
retrace pr main..HEAD        # one PR comment for the branch
retrace pr main..HEAD | gh pr comment --body-file -
```

Records live in git notes (`refs/notes/retrace` for the Markdown,
`refs/notes/retrace-raw` for the scrubbed JSON). Nothing leaves the machine until you
push them: `git push origin 'refs/notes/retrace*'`. A session that spans several
commits is split so each commit carries only the activity that produced it.

A record keeps the prompts, the files changed, verification results, how each turn
ended and the largest diffs. It drops reasoning, reads, searches, sub-agent chatter
and failed attempts. See `examples/distilled-record.md`.

## 3. Cross-harness

```sh
retrace skills               # rules, working commands and pitfalls mined from recent sessions
retrace skills --write       # write them into CLAUDE.md, AGENTS.md, .clinerules, .cursor/rules/retrace.mdc
retrace skills --write codex --min-sessions 2
retrace handoff              # brief for continuing the newest session in a different agent
```

`skills` writes inside a `<!-- retrace:begin -->` block, so re-running updates it in
place and leaves hand-written content alone. Review the output before committing it:
extraction is keyword-based.

## Layout

| File | Role |
|---|---|
| `retrace/schema.py` | the neutral session schema (`retrace/0.1`) |
| `retrace/ingest.py` | Claude Code and Codex CLI readers, format detection, session discovery |
| `retrace/scrub.py` | redaction |
| `retrace/distill.py` | Markdown record |
| `retrace/gitlink.py` | git notes, hook, PR comment |
| `retrace/skills.py` | rule extraction and instruction-file writers |
| `retrace/handoff.py` | resume brief |

Tests: `python3 tests/test_retrace.py`

## Known limits

- Both ingesters were written against the log shapes as documented from memory and
  tested on synthetic fixtures, not on real session files. Run `retrace export` on a
  real session of each agent first and check nothing is missing.
- Regex and entropy redaction misses secrets with no recognizable shape (a short
  password in prose). Treat it as a strong filter, not a guarantee.
- Distillation and skill extraction are heuristic. An optional local-model pass over
  the distilled record is the natural next step.
- Commit windows use timestamps, so two agents working in one repo between the same
  two commits both land on that commit.
