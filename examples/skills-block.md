<!-- retrace:begin (generated from agent traces; edit outside this block) -->
## Learned from past agent sessions

### Standing instructions from the team

- Never use floats for money.
- We use redis for shared state, never use in-memory dicts.
- Don't hardcode the limit, read it from settings.
- Always add a test for new config.

### Commands that verify work in this repo

- `npm test`
- `python -m pytest tests/test_auth.py`
- `python -m pytest -q`

### Known pitfalls

- `python -m pytest tests/test_auth.py` works here; `pytest tests/test_auth.py` fails

<!-- retrace:end -->
