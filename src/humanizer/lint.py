"""Deterministic detection of machine-sounding prose.

No model calls here. Same input, same report, every time. The issues
double as instructions for the rewriter.
"""

from __future__ import annotations

import re
import statistics
from dataclasses import asdict, dataclass, field

from . import grammar as G
from . import patterns as P
from .profiles import Profile, resolve_profile

_FLAGS = re.IGNORECASE | re.MULTILINE

_CODE_FENCE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE = re.compile(r"`[^`\n]+`")
_URL = re.compile(r"https?://\S+")
_BULLET = re.compile(r"^\s*(?:[-*+•]|\d+[.)])\s+")
_BOLD_LABEL_BULLET = re.compile(r"^\s*(?:[-*+•]|\d+[.)])\s+\*\*[^*]+\*\*:?")
_HEADING = re.compile(r"^\s*#{1,6}\s+|^\s*\*\*[^*]+\*\*\s*$")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])[\"')\]]*\s+(?=[A-Z0-9\"'(\[])")
_WORD = re.compile(r"[A-Za-z][A-Za-z'-]*|\d+(?:[.,]\d+)*")
_DASH = re.compile(r"—|–| -- ")
_EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿]")
_CONDITIONAL = re.compile(r"\b(if|else|otherwise|unless|while|when|whenever|except|until)\b", re.IGNORECASE)
_ELSE = re.compile(r"\b(else|otherwise)\b", re.IGNORECASE)
# A Title Case setting name followed by its value in parentheses: "Max Rolls (2", "Enabled (Rolling)".
_INLINE_SETTING = re.compile(r"\b(?:[A-Z][a-z]+ ){1,4}\((?:\d[^)]{0,30}|[A-Z][a-z]+)\)")


@dataclass
class Issue:
    code: str
    message: str
    penalty: int
    excerpts: list[str] = field(default_factory=list)

    def instruction(self) -> str:
        ex = ""
        if self.excerpts:
            shown = "; ".join(f'"{e}"' for e in self.excerpts[:4])
            ex = f" Examples: {shown}"
        return f"[{self.code}] {self.message}{ex}"


@dataclass
class LintReport:
    score: int
    issues: list[Issue]
    stats: dict

    @property
    def codes(self) -> set[str]:
        return {i.code for i in self.issues}

    @property
    def passed(self) -> bool:
        return not any(i.penalty >= 5 for i in self.issues) and self.score >= 85

    def to_dict(self) -> dict:
        return {
            "score": self.score,
            "passed": self.passed,
            "issues": [asdict(i) for i in self.issues],
            "stats": self.stats,
        }


# ---------- text helpers ----------

def normalize(text: str) -> str:
    """Straighten curly quotes so patterns match either style."""
    return text.translate(str.maketrans({"\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"'}))


def is_dense_logic(sentence: str) -> bool:
    """A sentence that packs a decision tree into prose."""
    semis = sentence.count(";")
    conds = len(_CONDITIONAL.findall(sentence))
    elses = len(_ELSE.findall(sentence))
    return (semis >= 2 and conds >= 2) or elses >= 2 or conds >= 4 or (semis >= 3 and len(words(sentence)) > 40)


def effective_length(sentence: str) -> int:
    """Words a reader has to hold at once. A colon followed by a list of 3+
    short items ("…its full case: the payoff, why it ranks, …") reads as the
    lead-in plus one item at a time, so it counts as lead-in + longest item."""
    n = len(words(sentence))
    if ":" not in sentence or is_dense_logic(sentence):
        return n
    lead, _, rest = sentence.partition(":")
    items = [i for i in re.split(r"[,;]", rest.rstrip(" .!?")) if words(i)]
    if len(items) >= 3 and all(len(words(i)) <= 10 for i in items):
        return len(words(lead)) + max(len(words(i)) for i in items)
    return n


def strip_code(text: str) -> str:
    text = normalize(text)
    text = _CODE_FENCE.sub(" ", text)
    text = _INLINE_CODE.sub("CODE", text)
    return _URL.sub("LINK", text)


def split_sentences(prose: str) -> list[str]:
    out: list[str] = []
    for para in re.split(r"\n\s*\n|\n", prose):
        para = para.strip()
        if para:
            out.extend(s.strip() for s in _SENTENCE_SPLIT.split(para) if s.strip())
    return out


def words(text: str) -> list[str]:
    return _WORD.findall(text)


def syllables(word: str) -> int:
    w = word.lower().strip("'")
    if not w or w[0].isdigit():
        return 1
    groups = re.findall(r"[aeiouy]+", w)
    n = len(groups)
    if w.endswith("e") and not w.endswith(("le", "ee", "ye")) and n > 1:
        n -= 1
    if w.endswith(("ed",)) and not w.endswith(("ted", "ded")) and n > 1:
        n -= 1
    return max(1, n)


def fk_grade(sentences: list[str]) -> float | None:
    ws = [w for s in sentences for w in words(s)]
    if len(sentences) < 2 or len(ws) < 30:
        return None
    syl = sum(syllables(w) for w in ws)
    return round(0.39 * len(ws) / len(sentences) + 11.8 * syl / len(ws) - 15.59, 1)


def _context(text: str, m: re.Match, width: int = 40) -> str:
    a = max(0, m.start() - width // 2)
    b = min(len(text), m.end() + width // 2)
    # extend to whole words
    while a > 0 and not text[a - 1].isspace():
        a -= 1
    while b < len(text) and not text[b].isspace():
        b += 1
    snippet = text[a:b].replace("\n", " ").strip()
    return ("…" if a > 0 else "") + snippet + ("…" if b < len(text) else "")


# ---------- the linter ----------

def lint(text: str, profile: Profile | None = None, structured: bool = False,
         grammar: bool | None = None) -> LintReport:
    """Score `text`. `structured=True` is for text that encodes decision
    logic: lists, nested steps and bold condition labels are then expected,
    not penalized."""
    profile = profile or resolve_profile()
    aud = profile.audience
    clean = strip_code(text)
    lines = [ln for ln in clean.splitlines() if ln.strip()]
    bullet_lines = [ln for ln in lines if _BULLET.match(ln)]
    heading_lines = [ln for ln in lines if _HEADING.match(ln)]
    prose_lines = [ln for ln in lines if ln not in bullet_lines and ln not in heading_lines]
    prose = "\n".join(prose_lines)
    sentences = split_sentences(prose)
    all_words = words(clean)
    n_words = max(1, len(all_words))
    issues: list[Issue] = []

    def phrase_check(table: dict[str, str], code: str, label: str, each: int, cap: int) -> None:
        hits: list[str] = []
        hints: list[str] = []
        for pat, hint in table.items():
            ms = list(re.finditer(pat, clean, _FLAGS))
            if ms:
                hits.extend(_context(clean, m) for m in ms)
                hints.append(f"'{ms[0].group(0).strip()}' → {hint}")
        if hits:
            issues.append(Issue(
                code,
                f"{label}: " + " | ".join(hints),
                min(cap, each * len(hits)),
                hits,
            ))

    phrase_check(P.CHATBOT_FRAMING, "chatbot-framing", "Remove chatbot framing", 8, 24)
    phrase_check(P.AI_VOCAB, "ai-vocabulary", "Replace overused AI vocabulary", 3, 40)
    phrase_check(P.HEDGES, "hedging", "Remove stacked hedges", 3, 12)

    contrast = list(re.finditer(P.CONTRAST_TEMPLATE, clean, _FLAGS))
    if contrast:
        issues.append(Issue(
            "contrast-template",
            "Drop the 'it's not X, it's Y' / 'not just X, but Y' construction; state the point directly.",
            min(18, 6 * len(contrast)),
            [_context(clean, m) for m in contrast],
        ))

    dashes = list(_DASH.finditer(clean))
    allowed_dashes = max(1, n_words // 200)
    if len(dashes) > allowed_dashes:
        issues.append(Issue(
            "dash-overuse",
            f"Too many dashes ({len(dashes)} for {n_words} words). Use periods, commas, or parentheses instead for most of them.",
            min(12, 2 * (len(dashes) - allowed_dashes)),
            [_context(clean, m) for m in dashes],
        ))

    # A match preceded by a comma is the tail of a longer list ("a, b, c, d and e"), not a triplet.
    triplets = [m for m in re.finditer(P.TRIPLET, prose, _FLAGS) if not prose[:m.start()].rstrip().endswith(",")]
    allowed_triplets = max(1, n_words // 150)
    if len(triplets) > allowed_triplets:
        issues.append(Issue(
            "rule-of-three",
            f"Too many three-item lists ({len(triplets)}). Use two items, one, or four where the content allows; don't pad to three.",
            min(12, 3 * (len(triplets) - allowed_triplets)),
            [m.group(0) for m in triplets],
        ))

    dense = [s for s in sentences + [_BULLET.sub("", b) for b in bullet_lines] if is_dense_logic(s)]
    if dense:
        issues.append(Issue(
            "dense-logic",
            "Decision logic is packed into prose (chained conditions, semicolons, else-chains). "
            "Restructure it: say when the rule applies, then one list item per case (condition, then action), "
            "with fallbacks as numbered steps in order. Keep every case, value and order.",
            10,
            [d[:100] + ("…" if len(d) > 100 else "") for d in dense],
        ))
    orphans = [b for b in bullet_lines
               if not b.startswith((" ", "\t")) and re.match(r"^[-*+•]\s+(\*\*)?\s*(else|otherwise)\b", b, re.IGNORECASE)]
    if orphans:
        issues.append(Issue(
            "orphan-fallback",
            "A top-level list item starts with 'else'/'otherwise', so the fallback is detached from the case it belongs to. "
            "Nest fallbacks as numbered steps under their case.",
            10,
            orphans[:3],
        ))
    idents = sorted({m.group(0) for m in G.IDENTIFIER.finditer(clean)
                     if not re.search(r"\.(com|io|org|net|dev|ai|app|co|html?|md)$", m.group(0))})
    if idents:
        issues.append(Issue(
            "unformatted-identifiers",
            "Code names are written as plain words. Format them as code (`like_this`) so readers know they're identifiers.",
            1,
            idents[:6],
        ))
    settings = _INLINE_SETTING.findall(clean)
    if len(settings) >= 2 and not structured:
        issues.append(Issue(
            "inline-settings",
            "Setting names and their values are run into the sentence. Set names apart (e.g. italics) "
            "and write values as 'default N'.",
            3,
            [m.strip() for m in settings],
        ))

    lengths = [len(words(s)) for s in sentences if words(s)]
    avg_len = round(statistics.mean(lengths), 1) if lengths else 0.0
    cv = round(statistics.pstdev(lengths) / avg_len, 2) if len(lengths) >= 2 and avg_len else None
    if cv is not None and len(lengths) >= 6 and cv < 0.35:
        issues.append(Issue(
            "monotone-rhythm",
            f"Sentence lengths are too uniform (variation {cv}). Mix short sentences (3-8 words) with longer ones.",
            10,
        ))
    # Length checks use effective length (colon lists count by their parts).
    # The average needs 3+ sentences: with fewer it is just one sentence's
    # length, and single long sentences are the run-on check's job.
    eff = [effective_length(s) for s in sentences if words(s)]
    eff_avg = round(statistics.mean(eff), 1) if eff else 0.0
    if len(eff) >= 3 and eff_avg > aud.target_sentence_len * 1.4:
        issues.append(Issue(
            "long-sentences",
            f"Average sentence is {eff_avg} words; target is about {aud.target_sentence_len}. Split the long ones.",
            6,
        ))
    very_long = [s for s in sentences if effective_length(s) > 35]
    if very_long:
        issues.append(Issue(
            "run-on",
            "Break up sentences over 35 words.",
            min(8, 2 * len(very_long)),
            [s[:90] + ("…" if len(s) > 90 else "") for s in very_long],
        ))

    grade = fk_grade(sentences)
    if grade is not None:
        if grade > aud.grade_max + 1.5:
            issues.append(Issue(
                "reading-level-high",
                f"Reading grade {grade} is above target {aud.grade_min:g}-{aud.grade_max:g}. Use shorter words and sentences.",
                8,
            ))
        elif grade < aud.grade_min - 2.5:
            issues.append(Issue(
                "reading-level-low",
                f"Reading grade {grade} is below target {aud.grade_min:g}-{aud.grade_max:g}. It may read as choppy or condescending.",
                4,
            ))

    if bullet_lines and not aud.allow_bullets and not structured:
        issues.append(Issue(
            "bullets-not-allowed",
            "This audience expects paragraphs. Convert bullet lists to connected prose.",
            8,
            bullet_lines[:3],
        ))
    elif not structured and len(bullet_lines) >= 5 and len(bullet_lines) / max(1, len(lines)) > 0.6:
        issues.append(Issue(
            "bullet-heavy",
            "Mostly bullet points. Turn the reasoning into prose; keep bullets only for true lists.",
            5,
        ))
    bold_labels = [ln for ln in bullet_lines if _BOLD_LABEL_BULLET.match(ln)]
    if len(bold_labels) >= 3 and not structured:
        issues.append(Issue(
            "bold-label-bullets",
            "Avoid the '**Label:** explanation' bullet pattern; write plain sentences.",
            5,
            bold_labels[:3],
        ))
    if len(heading_lines) >= 2 and n_words < 300 and not structured:
        issues.append(Issue(
            "over-structured",
            "Too many headings for a short piece. Remove them and let paragraphs carry it.",
            4,
        ))

    starts = [s.split()[0].lower().strip(",.") for s in sentences if s.split()]
    for i in range(len(starts) - 2):
        if starts[i] == starts[i + 1] == starts[i + 2]:
            issues.append(Issue(
                "repetitive-openers",
                f"Three or more sentences in a row start with '{starts[i]}'. Vary how sentences begin.",
                4,
            ))
            break

    passive = [s for s in sentences if re.search(P.PASSIVE, s, re.IGNORECASE)]
    if len(sentences) >= 4 and len(passive) / len(sentences) > 0.3:
        issues.append(Issue(
            "passive-voice",
            "Too much passive voice. Say who does what.",
            5,
            passive[:3],
        ))

    if profile.audience.name not in ("casual",) and _EMOJI.search(clean):
        issues.append(Issue("emoji", "Remove emoji for this audience.", 3))

    excl = clean.count("!")
    if excl > max(1, n_words // 100):
        issues.append(Issue("exclamations", "Too many exclamation marks. Keep at most one.", 3))

    grammar_status = "off"
    if grammar is None:
        grammar = G.enabled()
    if grammar:
        g = G.check(text)
        grammar_status = "harper" if g.available else (g.error or "unavailable")
        groups: dict[str, list[G.GrammarIssue]] = {}
        for gi in g.issues:
            groups.setdefault(gi.group, []).append(gi)
        if groups.get("grammar"):
            gs = groups["grammar"]
            issues.append(Issue("grammar", "Fix these grammar errors.", min(15, 5 * len(gs)),
                                [x.describe() for x in gs]))
        if groups.get("spelling"):
            sp = groups["spelling"]
            issues.append(Issue("spelling",
                                "Possible misspellings. Fix real typos; leave names, product terms and jargon exactly as written.",
                                min(8, 2 * len(sp)), [x.describe() for x in sp]))
        if groups.get("word-choice"):
            wc = groups["word-choice"]
            issues.append(Issue("word-choice", "Consider these word-choice suggestions.", min(4, len(wc)),
                                [x.describe() for x in wc]))

    score = max(0, 100 - sum(i.penalty for i in issues))
    issues.sort(key=lambda i: -i.penalty)
    stats = {
        "words": len(all_words),
        "sentences": len(sentences),
        "avg_sentence_len": avg_len,
        "sentence_len_variation": cv,
        "reading_grade": grade,
        "bullets": len(bullet_lines),
        "headings": len(heading_lines),
        "dashes": len(dashes),
        "structured": structured,
        "grammar_check": grammar_status,
    }
    return LintReport(score, issues, stats)
