"""lint → rewrite → guard → verify → re-lint loop.

Guarantees:
- The output is never scored worse than the input (the original is returned instead).
- Code, URLs and numbers survive, or the rewrite is rejected.
- With verification on, a rewrite is accepted only if a separate model call
  confirms it keeps the original's rules and facts. Each pass is compared
  with the ORIGINAL, never the previous pass, so meaning can't drift.
- Phrases the rewriter had to guess at are reported, not hidden.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import grammar as G
from .lint import Issue, LintReport, lint
from .profiles import Profile, resolve_profile
from .rewrite import LLMRewriter, Rewriter, split_assumptions
from .verify import LLMVerifier, Verification, Verifier

_PROTECT = re.compile(r"```.*?```|`[^`\n]+`|https?://\S+", re.DOTALL)
_NUMBER = re.compile(r"(?<![\w\[])\d[\d,]*(?:\.\d+)?%?")
_PLACEHOLDER = "[[KEEP_{}]]"


def protect(text: str) -> tuple[str, list[str]]:
    """Swap code and URLs for placeholders so the model can't alter them."""
    kept: list[str] = []

    def sub(m: re.Match) -> str:
        kept.append(m.group(0))
        return _PLACEHOLDER.format(len(kept) - 1)

    return _PROTECT.sub(sub, text), kept


def restore(text: str, kept: list[str]) -> tuple[str, list[str]]:
    missing = []
    for i, original in enumerate(kept):
        ph = _PLACEHOLDER.format(i)
        if ph in text:
            text = text.replace(ph, original)
        else:
            missing.append(original)
    return text, missing


_NUMBER_WORDS = {w: str(i) for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve".split())}
_NUMBER_WORD = re.compile(r"\b(" + "|".join(_NUMBER_WORDS) + r")\b", re.IGNORECASE)
_LIST_MARKER = re.compile(r"^\s*\d+[.)]\s+", re.MULTILINE)
# Bold labels at the start of a line or list item, and headings: not names that must survive.
_BOLD_LABEL = re.compile(r"^\s*(?:[-*+•]|\d+[.)])?\s*\*\*[^*\n]+\*\*:?|^\s*#{1,6} .*$", re.MULTILINE)
_TERM = re.compile(r"\b[A-Z][a-z]+(?: [A-Z][a-z]+){1,4}\b")


def _numbers(text: str, include_words: bool = False) -> set[str]:
    text = _LIST_MARKER.sub("", text)
    nums = {n.replace(",", "").rstrip("%") for n in _NUMBER.findall(text)}
    if include_words:
        # "one" is too common as a pronoun ("the one that") to count.
        nums |= {_NUMBER_WORDS[w.lower()] for w in _NUMBER_WORD.findall(text) if w.lower() != "one"}
    return nums


def missing_numbers(original: str, candidate: str) -> list[str]:
    have = _numbers(candidate, include_words=True)
    return sorted({n for n in _NUMBER.findall(original) if n.replace(",", "").rstrip("%") not in have})


def added_numbers(original: str, candidate: str) -> list[str]:
    """Numbers (digits or number words) the rewrite introduces that the original never states."""
    return sorted(_numbers(candidate, include_words=True) - _numbers(original, include_words=True), key=float)


def _plain(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[*_`]", "", s)).lower()


def required_terms(original: str) -> list[str]:
    """Multi-word Title Case names (settings, products) the rewrite must keep."""
    return sorted(set(_TERM.findall(_BOLD_LABEL.sub(" ", original))))


def missing_terms(original: str, candidate: str) -> list[str]:
    """Required names that the rewrite dropped or altered."""
    have = _plain(candidate)
    return [t for t in required_terms(original) if _plain(t) not in have]


def with_name_instruction(issues: list[Issue], names: list[str]) -> list[Issue]:
    if not names:
        return issues
    return issues + [Issue("keep-names", "Keep these names exactly, word for word, including every word "
                           "(they are setting or product names, not ordinary words): "
                           + ", ".join(f'"{n}"' for n in names), 0)]


@dataclass
class HumanizeResult:
    text: str
    changed: bool
    before: LintReport
    after: LintReport
    passes: int
    restructured: bool = False
    verified: bool | None = None  # True = meaning check passed; None = no check (off, or text unchanged)
    verification: Verification | None = None
    ambiguities: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    fixes: list[str] = field(default_factory=list)  # spelling/repetition fixes applied in code

    def to_dict(self) -> dict:
        return {
            "text": self.text,
            "changed": self.changed,
            "passes": self.passes,
            "restructured": self.restructured,
            "verified": self.verified,
            "verification": self.verification.to_dict() if self.verification else None,
            "ambiguities": self.ambiguities,
            "before": self.before.to_dict(),
            "after": self.after.to_dict(),
            "warnings": self.warnings,
            "fixes": self.fixes,
        }


def humanize(
    text: str,
    audience: str = "general",
    tone: str = "neutral",
    voice_samples: list[str] | None = None,
    max_passes: int = 3,
    rewriter: Rewriter | None = None,
    verifier: Verifier | None = None,
    verify: bool = True,
    profile: Profile | None = None,
    force: bool = False,
) -> HumanizeResult:
    """Rewrite `text` for the given audience and tone.

    Stops early once a rewrite passes lint (and verification, if on).
    Returns the best-scoring accepted version, or the original if none was accepted.
    """
    profile = profile or resolve_profile(audience, tone, voice_samples)
    rewriter = rewriter or LLMRewriter()
    if verify and verifier is None:
        verifier = LLMVerifier()

    # Safe spelling/repetition fixes first, in code. They apply even when no
    # rewrite is needed, and the fixed text becomes the baseline from here on.
    input_text = text
    fixes: list[str] = []
    if G.enabled():
        text, fixes, _ = G.autofix(text, G.check(text).issues)

    before = lint(text, profile)
    if before.passed and not force:
        return HumanizeResult(text, text != input_text, before, before, 0, fixes=fixes)

    # Text that encodes decision logic gets restructured into lists; judge
    # the rewrites by the rules for structured text from then on.
    structured = "dense-logic" in before.codes

    best_text, best_report = text, (lint(text, profile, structured) if structured else before)
    best_verification: Verification | None = None
    best_ambiguities: list[str] = []
    improved = False

    names = required_terms(text)
    current, kept = protect(text)
    current_issues = before.issues
    feedback = ""
    warnings: list[str] = []
    all_ambiguities: list[str] = []
    passes = 0

    for _ in range(max_passes):
        passes += 1
        raw = rewriter.rewrite(current, profile, with_name_instruction(current_issues, names), feedback)
        body, ambiguities = split_assumptions(raw)
        restored, lost_protected = restore(body, kept)

        if not body.strip():
            feedback = "You returned no rewritten text. Return the full rewritten text."
            warnings.append(f"pass {passes}: empty output, retried")
            continue
        if lost_protected:
            feedback = ("You dropped or altered these placeholders; every [[KEEP_n]] must appear exactly once: "
                        + ", ".join(_PLACEHOLDER.format(kept.index(x)) for x in lost_protected))
            warnings.append(f"pass {passes}: lost protected code/links, retried")
            continue
        lost_nums = missing_numbers(text, restored)
        if lost_nums:
            feedback = f"You dropped these numbers from the original; they must all appear: {', '.join(lost_nums)}"
            warnings.append(f"pass {passes}: dropped numbers {lost_nums}, retried")
            continue
        new_nums = added_numbers(text, restored)
        if new_nums:
            feedback = (f"You introduced numbers or counts the original never states: {', '.join(new_nums)}. "
                        "Do not add counts or figures; if the original's count looks wrong, keep it and mention it in your assumptions.")
            warnings.append(f"pass {passes}: added numbers {new_nums}, retried")
            continue
        lost_terms = missing_terms(text, restored)
        if lost_terms:
            feedback = ("You dropped or altered these names; keep each one exactly, word for word: "
                        + ", ".join(f'"{t}"' for t in lost_terms))
            warnings.append(f"pass {passes}: altered names {lost_terms}, retried")
            continue

        if G.enabled():
            restored, new_fixes, _ = G.autofix(restored, G.check(restored).issues)
            fixes.extend(f"{f} (in rewrite)" for f in new_fixes if f"{f} (in rewrite)" not in fixes)
        report = lint(restored, profile, structured)
        if report.score <= best_report.score:
            # No better than what we have; don't spend a verification call on it.
            warnings.append(f"pass {passes}: rewrite scored {report.score}, not better than {best_report.score}")
            current, kept = protect(best_text)
            current_issues = best_report.issues
            feedback = (f"Your last rewrite did not fix the problems (score {report.score}). "
                        "Try again from this draft and fix every listed problem.")
            continue

        verification = None
        if verify:
            verification = verifier.compare(text, restored)
            if not verification.equivalent:
                shown = "\n".join(f"- {d}" for d in verification.differences[:8]) or "- (no rules could be matched)"
                feedback = ("A meaning check compared your rewrite with the ORIGINAL draft and found changes. "
                            "Rewrite again from the draft and fix these:\n" + shown)
                warnings.append(f"pass {passes}: meaning changed, retried: " + " | ".join(
                    d[:160] for d in verification.differences[:3]))
                # Retry from the original draft, not the rejected rewrite.
                current, kept = protect(text)
                current_issues = before.issues
                continue

        all_ambiguities.extend(a for a in ambiguities if a not in all_ambiguities)
        best_text, best_report = restored, report
        best_verification, best_ambiguities = verification, ambiguities
        improved = True
        if report.passed:
            break
        current, kept = protect(restored)
        current_issues = report.issues
        feedback = ""

    if not improved:
        warnings.append("no rewrite was accepted; returning original")
        best_report = before

    return HumanizeResult(
        text=best_text,
        changed=best_text != input_text,
        before=before,
        after=best_report,
        passes=passes,
        restructured=improved and structured,
        verified=best_verification.equivalent if best_verification else None,
        verification=best_verification,
        ambiguities=best_ambiguities if improved else all_ambiguities,
        warnings=warnings,
        fixes=fixes,
    )
