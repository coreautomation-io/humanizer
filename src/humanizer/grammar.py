"""Spelling and grammar via Harper (https://writewithharper.com), run locally.

- Safe typo fixes are applied in code, with no model call: lowercase words
  whose top suggestion is a close match, and repeated words ("the the").
  Capitalized words and acronyms are never auto-changed.
- Everything else becomes an Issue the rewriter is asked to fix.
- Acronyms and words from multi-word names in the text are added to the
  dictionary automatically, plus an optional user dictionary file.

Configuration:
  HUMANIZER_GRAMMAR      0 to turn the check off           (default on, if harper-cli is installed)
  HUMANIZER_HARPER       path to harper-cli                (default: found on PATH)
  HUMANIZER_DICTIONARY   word list, one per line           (default ~/.config/humanizer/dictionary.txt if present)
  HUMANIZER_DIALECT      us, uk, au, ca, in                (default us)
"""

from __future__ import annotations

import functools
import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_DICTIONARY = Path.home() / ".config" / "humanizer" / "dictionary.txt"

# Harper lint kinds, grouped by how we treat them.
SPELLING_KINDS = {"Spelling", "Typo"}
SKIP_KINDS = {"Readability", "Formatting"}  # our own linter covers these
# Rules that misfire on ordinary technical writing: "35B model", "5 MB limit".
SKIP_RULES = {"ExpandMemoryShorthands"}
WORD_CHOICE_KINDS = {"Style", "Enhancement", "Redundancy", "WordChoice", "Regionalism"}

_ACRONYM = re.compile(r"\b[A-Z][A-Z0-9&]{1,7}\b")
_NAME = re.compile(r"\b[A-Z][a-z]+(?: [A-Z][a-z]+){1,4}\b")
# Code names written as plain words: snake_case and dotted.names (not e.g./i.e.).
IDENTIFIER = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b|\b[a-z][a-z0-9]+(?:\.[a-z][a-z0-9]+)+\b")
_LIST_LINE = re.compile(r"^\s*(?:[-*+•]|\d+[.)])\s")
_SUGGESTION = re.compile(r"^(?:Replace with|Insert|Remove):?\s*[“\"](.*)[”\"]\s*$")


@dataclass
class GrammarIssue:
    rule: str
    kind: str
    start: int  # character offsets into the text
    end: int
    message: str
    matched: str
    suggestions: list[str] = field(default_factory=list)

    @property
    def group(self) -> str:
        if self.kind in SPELLING_KINDS:
            return "spelling"
        if self.kind in WORD_CHOICE_KINDS:
            return "word-choice"
        return "grammar"

    def describe(self) -> str:
        fix = f" (suggested: {self.suggestions[0]!r})" if self.suggestions else ""
        return f"{self.message} — \"{self.matched}\"{fix}"


@dataclass
class GrammarResult:
    available: bool
    issues: list[GrammarIssue] = field(default_factory=list)
    dictionary_words: list[str] = field(default_factory=list)
    error: str | None = None


def filter_issues(text: str, issues: list[GrammarIssue], terms: set[str] | frozenset = frozenset()) -> list[GrammarIssue]:
    """Drop Harper flags that are false alarms in technical writing:
    anything inside a code name (notify_only, wheel.order.placed) or a
    multi-word setting/product name (Min Credit, Cooldown Hours), and
    sentence capitalization inside list items (items often continue a
    sentence: "the open positions;"), and any flag on a word from the
    user's term lists ("humanizer checks...", "uv")."""
    protected = [m.span() for m in IDENTIFIER.finditer(text)] + [m.span() for m in _NAME.finditer(text)]
    keep = []
    for i in issues:
        if any(a < i.end and i.start < b for a, b in protected):
            continue
        if i.matched.strip() in terms:  # a listed term is correct as written, whatever the rule
            continue
        if i.kind in SPELLING_KINDS and any(c.isdigit() for c in i.matched):
            continue  # values and IDs, not words: 5s, 2xl, fd7a, a1e0
        if i.rule == "SentenceCapitalization":
            line_start = text.rfind("\n", 0, i.start) + 1
            if _LIST_LINE.match(text[line_start:i.start + 1]):
                continue
        keep.append(i)
    return keep


def harper_path() -> str | None:
    return os.environ.get("HUMANIZER_HARPER") or shutil.which("harper-cli")


def enabled() -> bool:
    return os.environ.get("HUMANIZER_GRAMMAR", "1") != "0" and harper_path() is not None


_CAMEL = re.compile(r"\b[A-Za-z]+[a-z][A-Z][A-Za-z]*\b")         # ThetaPress, YouTube, iPhone
_SHORT_HEADING = re.compile(r"^\s*#{1,6}\s+(.{1,40})$", re.MULTILINE)
_WORD = re.compile(r"\b[a-zA-Z][a-z]{3,}\b")


def _variants(w: str) -> set[str]:
    out = {w, w.lower()}
    for x in list(out):
        out.add(x[:-1] if x.endswith("s") else x + "s")
    for x in list(out):
        if not x.endswith("s"):
            out |= {x + "'s", x + "\u2019s"}  # possessives
    return {x for x in out if len(x) > 1}  # the "s" of "model's" is not a word


def auto_dictionary(text: str) -> list[str]:
    """Words treated as correct because they look like names or deliberate terms:
    acronyms, CamelCase, words of multi-word Title Case names, words in short
    headings (feature names), and words used more than once (typos rarely repeat)."""
    words = set(_ACRONYM.findall(text)) | set(_CAMEL.findall(text))
    for name in _NAME.findall(text):
        for w in name.split():
            words |= _variants(w)
    for heading in _SHORT_HEADING.findall(text):
        if len(heading.split()) <= 3:
            for w in re.findall(r"[A-Za-z]+", heading):
                words |= _variants(w)
    counts: dict[str, int] = {}
    for w in _WORD.findall(text):
        counts[w.lower()] = counts.get(w.lower(), 0) + 1
    for w, n in counts.items():
        if n >= 2:
            words |= _variants(w)
    return sorted(words)


def user_dictionary() -> list[str]:
    path = Path(os.environ.get("HUMANIZER_DICTIONARY", DEFAULT_DICTIONARY)).expanduser()
    if not path.is_file():
        return []
    return [ln.strip() for ln in path.read_text().splitlines() if ln.strip() and not ln.startswith("#")]


def parse_suggestion(s: str) -> str | None:
    m = _SUGGESTION.match(s.strip())
    return m.group(1) if m else None


def parse_harper_json(stdout: str) -> list[GrammarIssue]:
    start = stdout.find("[")
    if start == -1:
        return []
    data = json.loads(stdout[start:])
    issues = []
    for file_result in data:
        for lint in file_result.get("lints", []):
            if lint.get("kind") in SKIP_KINDS or lint.get("rule") in SKIP_RULES:
                continue
            sugg = [p for p in (parse_suggestion(s) for s in lint.get("suggestions", [])) if p is not None]
            issues.append(GrammarIssue(
                rule=lint.get("rule", ""), kind=lint.get("kind", ""),
                start=lint["span"]["char_start"], end=lint["span"]["char_end"],
                message=lint.get("message", ""), matched=lint.get("matched_text", ""),
                suggestions=sugg,
            ))
    issues.sort(key=lambda i: i.start)
    return issues


def check(text: str, extra_words: list[str] | None = None, dialect: str | None = None) -> GrammarResult:
    exe = harper_path()
    if os.environ.get("HUMANIZER_GRAMMAR", "1") == "0" or exe is None:
        return GrammarResult(False, error="harper-cli not installed" if exe is None else "disabled")
    words = tuple(sorted(set(auto_dictionary(text)) | set(user_dictionary()) | set(extra_words or [])))
    result = _check_cached(exe, text, words, dialect or os.environ.get("HUMANIZER_DIALECT", "us"))
    # Hand out copies so callers can't mutate the cached result.
    terms = set(user_dictionary()) | set(extra_words or [])
    return GrammarResult(result.available, filter_issues(text, result.issues, terms),
                         list(result.dictionary_words), result.error)


@functools.lru_cache(maxsize=256)
def _check_cached(exe: str, text: str, words: tuple[str, ...], dialect: str) -> GrammarResult:
    with tempfile.TemporaryDirectory() as tmp:
        doc, dic, fdir = Path(tmp, "doc.md"), Path(tmp, "dict.txt"), Path(tmp, "file_dicts")
        doc.write_text(text)
        dic.write_text("\n".join(words) + "\n")
        fdir.mkdir()
        cmd = [exe, "lint", "--format", "json", "--quiet", "--no-color", "-d", dialect,
               "-u", str(dic), "-f", str(fdir), str(doc)]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            issues = parse_harper_json(proc.stdout)
        except (subprocess.TimeoutExpired, json.JSONDecodeError, KeyError, OSError) as e:
            return GrammarResult(False, dictionary_words=list(words), error=f"harper failed: {e}")
    return GrammarResult(True, issues, list(words))


# ---------- safe automatic fixes ----------

def _distance(a: str, b: str) -> int:
    """Damerau-Levenshtein (optimal string alignment) distance."""
    d = [[0] * (len(b) + 1) for _ in range(len(a) + 1)]
    for i in range(len(a) + 1):
        d[i][0] = i
    for j in range(len(b) + 1):
        d[0][j] = j
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            cost = a[i - 1] != b[j - 1]
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + 1)
    return d[len(a)][len(b)]


def safe_fix(issue: GrammarIssue) -> str | None:
    """The replacement to apply automatically, or None if a person/model should decide."""
    if not issue.suggestions:
        return None
    best = issue.suggestions[0]
    if issue.kind == "Repetition":
        return best
    if issue.kind == "Spelling" and issue.rule == "SpellCheck":
        word = issue.matched
        if (len(word) >= 4 and word.isalpha() and word.islower()
                and best.isalpha() and best.islower() and _distance(word, best) <= 1):
            return best
    return None


def autofix(text: str, issues: list[GrammarIssue]) -> tuple[str, list[str], list[GrammarIssue]]:
    """Apply safe fixes. Returns (new text, descriptions of fixes, issues left over)."""
    fixes: list[tuple[GrammarIssue, str]] = []
    remaining: list[GrammarIssue] = []
    last_start = len(text) + 1
    for issue in sorted(issues, key=lambda i: i.start, reverse=True):
        repl = safe_fix(issue)
        if repl is not None and issue.end <= last_start and text[issue.start:issue.end] == issue.matched:
            text = text[:issue.start] + repl + text[issue.end:]
            fixes.append((issue, repl))
            last_start = issue.start
        else:
            remaining.append(issue)
    descriptions = [f"{i.matched} → {r}" for i, r in reversed(fixes)]
    return text, descriptions, sorted(remaining, key=lambda i: i.start)
