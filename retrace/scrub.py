"""Secret and PII redaction. Runs entirely locally, no network, no model.

Layers, applied in order:
  1. literal values read from the project's own .env files
  2. known credential formats (AWS, GitHub, Anthropic, OpenAI, Slack, Stripe, JWT, PEM, ...)
  3. assignments to secret-looking names (API_KEY=..., "password": "...")
  4. long high-entropy tokens that matched nothing above
  5. PII-ish context: emails, home-directory usernames

The same secret always maps to the same placeholder within one scrubber, so a
redacted trace stays readable ("the key set in step 3 is the one used in step 9").
"""
from __future__ import annotations

import math
import re
from collections import Counter
from pathlib import Path
from typing import Any

from .schema import Session

PATTERNS: list[tuple[str, re.Pattern]] = [
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S)),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})\b")),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("openai_key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}")),
    ("slack_token", re.compile(r"\bxox[abeoprs]-[A-Za-z0-9-]{10,}")),
    ("stripe_key", re.compile(r"\b[rs]k_(?:live|test)_[A-Za-z0-9]{16,}")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    ("bearer_token", re.compile(r"(?i)(?<=\bbearer )[A-Za-z0-9._~+/=-]{16,}")),
    ("url_credentials", re.compile(r"(?<=://)[^\s/:@]+:[^\s/@]+(?=@)")),
]

_ASSIGN = re.compile(
    r"""(?ix)
    (?P<key>[A-Za-z0-9_.-]*(?:secret|token|passw(?:or)?d|api[_-]?key|private[_-]?key|access[_-]?key|credential)[A-Za-z0-9_-]*)
    (?P<sep>["']?\s*[:=]\s*["']?)
    (?P<val>[^\s"',;]{6,})
    """)
_NOT_A_VALUE = re.compile(r"(?i)^(\[REDACTED|\$|<|\{\{|true$|false$|null$|none$|undefined$|\d+$)|[(\[]|^(os|process|self|config|env|settings|this)\.")

_CANDIDATE = re.compile(r"(?<![A-Za-z0-9+_=-])[A-Za-z0-9+_=-]{32,}(?![A-Za-z0-9+_=-])")
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_HOME = re.compile(r"(?<![A-Za-z0-9])(/Users/|/home/)([^/\s\"'`:]+)")
_ENV_LINE = re.compile(r"^\s*(?:export\s+)?[A-Za-z_][A-Za-z0-9_]*\s*=\s*(.*?)\s*$")


def entropy(s: str) -> float:
    n = len(s)
    return -sum(c / n * math.log2(c / n) for c in Counter(s).values())


class Scrubber:
    def __init__(self, emails: bool = True, home_paths: bool = True, entropy_threshold: float = 4.3):
        self.emails = emails
        self.home_paths = home_paths
        self.entropy_threshold = entropy_threshold
        self.literals: list[str] = []
        self.extra: list[tuple[str, re.Pattern]] = []
        self.counts: Counter = Counter()
        self._ids: dict[tuple[str, str], int] = {}

    # -- configuration -----------------------------------------------------
    def add_env_files(self, root: str | Path) -> int:
        """Treat every value in the project's .env* files as a known secret."""
        root = Path(root)
        if not root.is_dir():
            return 0
        found = set()
        for p in root.glob(".env*"):
            if not p.is_file() or p.name.endswith((".example", ".sample", ".template")):
                continue
            try:
                lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for line in lines:
                m = _ENV_LINE.match(line)
                if m and not line.lstrip().startswith("#"):
                    v = m.group(1).strip("\"'")
                    if len(v) >= 8 and not v.isdigit() and v.lower() not in ("localhost", "development", "production"):
                        found.add(v)
        self.literals = sorted(set(self.literals) | found, key=len, reverse=True)
        return len(found)

    def add_pattern(self, name: str, regex: str) -> None:
        self.extra.append((name, re.compile(regex)))

    # -- redaction ---------------------------------------------------------
    def _mark(self, kind: str, secret: str) -> str:
        n = self._ids.setdefault((kind, secret), 1 + sum(1 for k, _ in self._ids if k == kind))
        self.counts[kind] += 1
        return f"[REDACTED:{kind}#{n}]"

    def text(self, s: str) -> str:
        if not s:
            return s
        for lit in self.literals:
            if lit in s:
                s = s.replace(lit, self._mark("env_value", lit))
        for name, rx in self.extra + PATTERNS:
            s = rx.sub(lambda m, name=name: self._mark(name, m.group(0)), s)

        def assign(m: re.Match) -> str:
            v = m.group("val")
            if _NOT_A_VALUE.search(v):
                return m.group(0)
            return m.group("key") + m.group("sep") + self._mark("assigned_secret", v)
        s = _ASSIGN.sub(assign, s)

        def high_entropy(m: re.Match) -> str:
            t = m.group(0)
            if entropy(t) < self.entropy_threshold or not (re.search(r"\d", t) and re.search(r"[A-Za-z]", t)):
                return t
            return self._mark("high_entropy", t)
        s = _CANDIDATE.sub(high_entropy, s)

        if self.emails:
            s = _EMAIL.sub(lambda m: self._mark("email", m.group(0)), s)
        if self.home_paths:
            def home(m: re.Match) -> str:
                self.counts["home_path"] += 1
                return "~"
            s = _HOME.sub(home, s)
        return s

    def value(self, v: Any) -> Any:
        if isinstance(v, str):
            return self.text(v)
        if isinstance(v, list):
            return [self.value(x) for x in v]
        if isinstance(v, dict):
            return {k: self.value(x) for k, x in v.items()}
        return v

    def session(self, s: Session) -> Session:
        """Redact a session in place and return it."""
        root = s.cwd.rstrip("/") if self.home_paths and len(s.cwd) > 1 else ""

        def rel(v):
            """Absolute project paths become ./relative: they expose machine layout."""
            if isinstance(v, str):
                return v.replace(root, ".") if root else v
            if isinstance(v, list):
                return [rel(x) for x in v]
            if isinstance(v, dict):
                return {k: rel(x) for k, x in v.items()}
            return v

        s.cwd = "." if root else self.text(s.cwd)
        s.title = self.text(rel(s.title))
        for e in s.events:
            e.text = self.text(rel(e.text))
            e.path = self.text(rel(e.path)) if e.path else e.path
            e.input = self.value(rel(e.input)) if e.input else e.input
        return s


def scrub(session: Session, project_root: str | Path | None = None, **opts) -> tuple[Session, Counter]:
    """Convenience wrapper: redact with defaults plus the project's .env values."""
    sc = Scrubber(**opts)
    if project_root:
        sc.add_env_files(project_root)
    return sc.session(session), sc.counts
