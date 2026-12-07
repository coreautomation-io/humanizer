"""Pass/fail gate for written documents, for task runners and CI.

`humanize check FILE...` proofreads Markdown block by block (no model calls)
and exits 1 when a file has problems a writer must fix. Its output is short
and specific, so a model that retries the task can act on it directly.

Fails on:
  - spelling and grammar errors (Harper)
  - any warning (penalty >= 5): AI vocabulary in bulk, packed logic, monotone
    rhythm, reading level far off, ...
  - these at any severity: AI vocabulary, chatbot framing, the "not X, it's Y"
    template, packed decision logic, run-on sentences
Everything else is advice: listed, but it doesn't fail the check.

Project terms (product names, jargon) are read from humanizer-terms.txt, found
by walking up from each checked file, plus any --terms files.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .proofread import ProofreadReport, Suggestion, proofread

TERMS_FILE = "humanizer-terms.txt"
ALWAYS_FAIL = {"ai-vocabulary", "chatbot-framing", "contrast-template", "dense-logic", "run-on"}


def is_blocking(s: Suggestion) -> bool:
    return s.severity in ("error", "warning") or s.category in ALWAYS_FAIL


def read_terms(path: Path) -> list[str]:
    return [ln.strip() for ln in path.read_text().splitlines() if ln.strip() and not ln.lstrip().startswith("#")]


def find_terms_file(start: Path) -> Path | None:
    d = start.resolve()
    d = d if d.is_dir() else d.parent
    for p in (d, *d.parents):
        if (p / TERMS_FILE).is_file():
            return p / TERMS_FILE
        if (p / ".git").exists():  # stop at the repository root
            break
    return None


@dataclass
class CheckResult:
    path: str
    report: ProofreadReport
    terms_file: str | None = None
    blocking: list[Suggestion] = field(default_factory=list)
    advice: list[Suggestion] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.blocking

    def to_dict(self) -> dict:
        return {"path": self.path, "passed": self.passed, "score": self.report.score,
                "terms_file": self.terms_file,
                "blocking": [s.to_dict() for s in self.blocking],
                "advice": [s.to_dict() for s in self.advice]}

    def format(self, max_items: int = 10) -> str:
        r = self.report
        texts = {b.id: b.text for b in r.blocks}
        head = f"{self.path}: {'PASS' if self.passed else 'FAIL'} | score {r.score}/100 | audience: {r.audience}"
        if self.passed:
            extra = f" | {len(self.advice)} optional suggestion(s)" if self.advice else ""
            return head + extra
        lines = [head + f" | {len(self.blocking)} problem(s) to fix"]
        for n, s in enumerate(self.blocking[:max_items], 1):
            where = f"block {s.block}" if s.block else "section"
            if s.section:
                where += f', section "{s.section}"'
            fix = f' → "{s.replacement}"' if s.replacement else ""
            lines.append(f"{n}. [{where}] {s.category}: {s.issue}")
            if s.excerpt:
                lines.append(f'   flagged: "{s.excerpt}"{fix}')
            if s.block and s.category in ("spelling", "grammar", "word-choice"):
                t = texts.get(s.block, "")
                lines.append(f'   in: "{t[:110]}{"…" if len(t) > 110 else ""}"')
        if len(self.blocking) > max_items:
            lines.append(f"... and {len(self.blocking) - max_items} more; fix these first and run the check again.")
        lines.append("Fix only these problems. Keep every command, path, number and name as written.")
        if any(s.category == "spelling" for s in self.blocking):
            lines.append(f"If a flagged word is a real product name or term, don't change it: "
                         f"report it so it can be added to {TERMS_FILE}.")
        return "\n".join(lines)


def check_text(text: str, path: str = "text", audience: str = "general", tone: str = "neutral",
               terms: list[str] | None = None, terms_file: str | None = None) -> CheckResult:
    report = proofread(text, audience, tone, is_url=False, terms=terms)
    res = CheckResult(path, report, terms_file)
    for s in report.suggestions:
        (res.blocking if is_blocking(s) else res.advice).append(s)
    return res


def check_file(path: str, audience: str = "general", tone: str = "neutral",
               extra_terms_files: list[str] | None = None) -> CheckResult:
    p = Path(path)
    terms: list[str] = []
    found = find_terms_file(p)
    for f in ([found] if found else []) + [Path(x) for x in (extra_terms_files or [])]:
        terms += read_terms(f)
    return check_text(p.read_text(), path, audience, tone, terms, str(found) if found else None)
