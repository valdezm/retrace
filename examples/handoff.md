# Handoff: continue this task

This work was started in another coding agent (claude-code, branch `feat/rate-limit`). Read the state below, check it against the working tree, and continue. Do not redo steps that are already done.

## Original request

> Add rate limiting to the /login endpoint. We use redis for shared state, never use in-memory dicts. If you need the GitHub API my token is [REDACTED:github_token#1]. Ping [REDACTED:email#1] with questions.

## Instructions given since (still in force)

1. Don't hardcode the limit, read it from settings. Always add a test for new config.

## State so far

- Files already changed: `app/ratelimit.py`, `app/auth.py`, `tests/test_ratelimit.py`
- `python -m pytest tests/test_auth.py`: passing at last run
- `python -m pytest -q`: passing at last run

## Where it stopped

Previous agent's last message:

> The limit now comes from settings.LOGIN_RATE_LIMIT and a test covers it.

## Next step

Confirm the work matches the request and ask the human what remains.
