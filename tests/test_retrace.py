import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fixtures  # noqa: E402
from retrace import gitlink, skills  # noqa: E402
from retrace.cli import main  # noqa: E402
from retrace.distill import distill  # noqa: E402
from retrace.handoff import handoff  # noqa: E402
from retrace.ingest import detect, load  # noqa: E402
from retrace.scrub import Scrubber, scrub  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.cc = self.dir / "cc.jsonl"
        self.cc.write_text(fixtures.claude_session())
        self.cx = self.dir / "rollout-x.jsonl"
        self.cx.write_text(fixtures.codex_session())

    def tearDown(self):
        self.tmp.cleanup()


class Ingest(Base):
    def test_claude_code(self):
        s = load(self.cc)
        self.assertEqual((s.source, s.branch, s.model), ("claude-code", "feat/rate-limit", "claude-test-1"))
        prompts = [e for e in s.events if e.kind == "prompt"]
        self.assertEqual(len(prompts), 2)  # reminder-only and meta messages dropped
        calls = [e for e in s.events if e.kind == "tool_call"]
        self.assertEqual(len(calls), 11)
        self.assertEqual(sum(c.ok is False for c in calls), 2)
        self.assertEqual([c.op for c in calls if c.path][:2], ["create", "update"])
        self.assertEqual(sum(e.sidechain for e in s.events), 1)

    def test_codex_maps_to_same_shape(self):
        self.assertEqual(detect(self.cx), "codex")
        s = load(self.cx)
        self.assertEqual((s.source, s.model, s.branch), ("codex", "codex-test-1", "feat/rate-limit"))
        self.assertEqual([e.text for e in s.events if e.kind == "prompt"],
                         ["Make the cart total use integer cents. Never use floats for money."])
        bash = [e for e in s.events if e.tool == "Bash" and e.kind == "tool_call"]
        self.assertEqual([(b.input["command"], b.ok) for b in bash], [("npm test", False), ("npm test", True)])
        edits = [e for e in s.events if e.path]
        self.assertEqual([(Path(e.path).name, e.op) for e in edits], [("cart.js", "update"), ("money.js", "create")])

    def test_export_roundtrip(self):
        s = load(self.cc)
        out = self.dir / "s.json"
        out.write_text(json.dumps(s.to_dict()))
        self.assertEqual(load(out).to_dict(), s.to_dict())


class Scrub(Base):
    def test_no_planted_secret_survives(self):
        s, counts = scrub(load(self.cc))
        blob = json.dumps(s.to_dict()) + distill(s) + handoff(s)
        for secret in fixtures.SECRETS:
            self.assertNotIn(secret, blob)
        for kind in ("github_token", "aws_access_key", "url_credentials", "assigned_secret", "email"):
            self.assertGreater(counts[kind], 0, kind)

    def test_stable_placeholders_and_few_false_positives(self):
        sc = Scrubber()
        a = sc.text(f"token {fixtures.GH} then again {fixtures.GH}")
        self.assertEqual(a.count("[REDACTED:github_token#1]"), 2)
        clean = ("commit 3f2a9c1d8e7b6a5f4e3d2c1b0a9f8e7d6c5b4a39 max_tokens=100000 "
                 "id 123e4567-e89b-12d3-a456-426614174000 api_key = os.environ['KEY'] password: $DB_PASS")
        self.assertEqual(Scrubber().text(clean), clean)

    def test_formats(self):
        sc = Scrubber()
        cases = {
            "sk-ant-api03-" + "x1Y2" * 8: "anthropic_key",
            "Authorization: Bearer abcdef0123456789abcdef": "bearer_token",
            "-----BEGIN RSA PRIVATE KEY-----\nMIIE\n-----END RSA PRIVATE KEY-----": "private_key",
            'config = {"db_password": "correct-horse-battery"}': "assigned_secret",
            "blob 8Zx1Qw9Lm2Kp4Rt6Yv8Bn0Cd3Fg5Hj7Js9Aa1": "high_entropy",
        }
        for text, kind in cases.items():
            self.assertIn(f"[REDACTED:{kind}#", sc.text(text), kind)

    def test_env_file_values(self):
        (self.dir / ".env").write_text("WEIRD=plainlookingvalue\nPORT=8080\n")
        sc = Scrubber()
        self.assertEqual(sc.add_env_files(self.dir), 1)
        self.assertEqual(sc.text("saw plainlookingvalue on port 8080"), "saw [REDACTED:env_value#1] on port 8080")


class Distill(Base):
    def test_record(self):
        s, _ = scrub(load(self.cc))
        md = distill(s)
        self.assertIn("# Agent trace: Rate limit the login endpoint", md)
        self.assertIn("2 prompts, 11 tool calls (2 failed)", md)
        self.assertIn("| `app/ratelimit.py` (new) | 3 |", md)
        self.assertIn("`python -m pytest tests/test_auth.py`: passed on last run (run 2×, 1 failing)", md)
        self.assertIn("`pytest tests/test_auth.py`: never passed; replaced by a working variant", md)
        self.assertIn("1. Don't hardcode the limit", md)
        self.assertIn("Dead ends dropped: 2 failed tool calls", md)
        self.assertNotIn("Look at auth first", md)   # reasoning excluded
        self.assertNotIn("Explore the tests", md)    # sub-agent excluded

    def test_window_keeps_intent(self):
        s = load(self.cc)
        cut = datetime(2026, 12, 1, 10, 9, tzinfo=timezone.utc)
        md = distill(s, since=cut)
        self.assertIn("Add rate limiting", md.split("## Steering")[0])
        self.assertIn("tests/test_ratelimit.py", md)
        self.assertNotIn("| `app/auth.py`", md)


class Skills(Base):
    def test_extract_and_write(self):
        sessions = [scrub(load(self.cc))[0], load(self.cx)]
        cands = skills.extract(sessions)
        texts = {(c.kind, c.text) for c in cands}
        self.assertIn(("rule", "Never use floats for money."), texts)
        self.assertIn(("rule", "Always add a test for new config."), texts)
        self.assertIn(("command", "npm test"), texts)
        self.assertIn(("pitfall", "`python -m pytest tests/test_auth.py` works here; `pytest tests/test_auth.py` fails"), texts)
        self.assertEqual(sum(c.kind == "pitfall" for c in cands), 1)  # a test that failed then passed is not a pitfall
        self.assertFalse(any("ghp_" in c.text for c in cands))

        (self.dir / "CLAUDE.md").write_text("# Project\n\nHand-written notes.\n")
        block = skills.render(cands)
        skills.write(block, self.dir, list(skills.TARGETS))
        skills.write(block, self.dir, list(skills.TARGETS))  # idempotent
        claude = (self.dir / "CLAUDE.md").read_text()
        self.assertTrue(claude.startswith("# Project\n\nHand-written notes.\n"))
        self.assertEqual(claude.count(skills.BEGIN), 1)
        for name in ("AGENTS.md", ".clinerules", ".cursor/rules/retrace.mdc"):
            self.assertIn("Never use floats for money.", (self.dir / name).read_text())

    def test_handoff(self):
        md = handoff(load(self.cx))
        self.assertIn("started in another coding agent (codex", md)
        self.assertIn("`npm test`: passing at last run", md)
        self.assertIn("`src/cart.js`", md)
        md = handoff(load(self.cc))
        self.assertNotIn("FAILING", md)
        self.assertIn("Confirm the work matches the request", md)


class GitEndToEnd(unittest.TestCase):
    def test_hook_attaches_per_commit_and_pr_comment(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp).resolve()
            repo, home = tmp / "shop", tmp / "claude"
            repo.mkdir()
            env = {**os.environ, "RETRACE_CLAUDE_DIR": str(home), "RETRACE_CODEX_DIR": str(tmp / "nocodex"),
                   "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                   "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}

            def git(*a, when=None):
                e = dict(env)
                if when:
                    e["GIT_COMMITTER_DATE"] = e["GIT_AUTHOR_DATE"] = when.isoformat()
                subprocess.run(["git", *a], cwd=repo, env=e, check=True, capture_output=True)

            t0 = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=1)
            git("init", "-q", "-b", "main")
            (repo / "README.md").write_text("shop\n")
            git("add", "."); git("commit", "-qm", "init", when=t0 - timedelta(minutes=5))
            git("checkout", "-qb", "feat/rate-limit")
            (repo / ".env").write_text(f"SESSION_SECRET={fixtures.SESSION_SECRET}\n")
            (repo / ".gitignore").write_text(".env\n")

            proj = home / "projects" / "".join(c if c.isalnum() else "-" for c in str(repo))
            proj.mkdir(parents=True)
            (proj / "sess.jsonl").write_text(
                fixtures.claude_session(cwd=str(repo), t1=t0, t2=t0 + timedelta(minutes=10)))

            old = dict(os.environ)
            os.environ.update(env)
            cwd = os.getcwd()
            os.chdir(repo)
            try:
                self.assertEqual(main(["install-hook"]), 0)
                (repo / "a.txt").write_text("1\n")
                git("add", "."); git("commit", "-qm", "Add login rate limit", when=t0 + timedelta(minutes=8))
                (repo / "a.txt").write_text("2\n")
                git("add", "."); git("commit", "-qm", "Read limit from settings", when=t0 + timedelta(minutes=20))
                (repo / "a.txt").write_text("3\n")
                git("add", "."); git("commit", "-qm", "Manual tweak", when=t0 + timedelta(minutes=30))

                first, second, third = gitlink.show("HEAD~2"), gitlink.show("HEAD~1"), gitlink.show("HEAD")
                self.assertIn("app/auth.py", first)
                self.assertNotIn("test_ratelimit.py", first)
                self.assertIn("test_ratelimit.py", second)
                self.assertNotIn("| `app/auth.py`", second)
                self.assertEqual(third, "")
                raw = gitlink.show("HEAD~2", raw=True)
                self.assertEqual(json.loads(raw)[0]["schema"], "retrace/0.1")
                for secret in fixtures.SECRETS + [str(tmp)]:
                    if secret != "/Users/alice":
                        self.assertNotIn(secret, first + second + raw, secret)

                pr = gitlink.pr_comment("main..HEAD")
                self.assertIn("2 of 3 commits", pr)
                self.assertIn("Manual tweak: no agent trace", pr)
                self.assertEqual(subprocess.run(["git", "status", "--porcelain"], cwd=repo,
                                                capture_output=True, text=True).stdout, "")
            finally:
                os.chdir(cwd)
                os.environ.clear(); os.environ.update(old)


if __name__ == "__main__":
    unittest.main()
