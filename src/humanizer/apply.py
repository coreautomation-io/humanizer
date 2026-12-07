"""Apply proofreading suggestions with a model, then check every correction.

1. Safe fixes (typos, repeated words) are applied in code. No model call.
2. One model call corrects the remaining problems, returning JSON per block.
3. Each corrected block must pass guards before it is accepted:
   - no lost or invented numbers, no altered names or links
   - the block keeps its role (heading stays a short heading, list item stays one item)
   - no new spelling/grammar errors or style warnings, and fewer problems overall
   - the meaning check (if on) confirms nothing substantive changed
4. Rejected blocks get another attempt with the reasons; after that the
   block keeps its (safe-fixed) text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import grammar as G
from .lint import lint
from .llm import ChatClient
from .pipeline import added_numbers, missing_numbers, missing_terms
from .profiles import resolve_profile
from .proofread import BLOCK_CODES, Block, ProofreadReport, Suggestion, proofread
from .verify import LLMVerifier, Verification, Verifier

SYSTEM = ("You are a careful copy editor. You correct only what the listed problems call for, "
          "keep every fact, name and number, and return JSON only. When you cut hype, you never replace it "
          "with a new claim, benefit or promise the text doesn't already make; you just cut it.")

SCHEMA = {
    "type": "object",
    "properties": {"blocks": {"type": "array", "items": {
        "type": "object",
        "properties": {"id": {"type": "integer"}, "text": {"type": "string"}},
        "required": ["id", "text"],
    }}},
    "required": ["blocks"],
}

_URL = re.compile(r"https?://\S+")


@dataclass
class BlockChange:
    id: int
    kind: str
    section: str
    before: str
    after: str
    status: str  # "safe-fixed" | "corrected" | "rejected" | "unchanged"
    safe_fixes: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class ApplyResult:
    text: str
    before: ProofreadReport
    after: ProofreadReport
    changes: list[BlockChange]
    passes: int
    verified: bool | None
    verification: Verification | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return any(c.status in ("safe-fixed", "corrected") for c in self.changes)

    def to_dict(self) -> dict:
        return {
            "text": self.text,
            "changed": self.changed,
            "passes": self.passes,
            "verified": self.verified,
            "verification": self.verification.to_dict() if self.verification else None,
            "score_before": self.before.score,
            "score_after": self.after.score,
            "changes": [c.to_dict() for c in self.changes],
            "remaining": [s.to_dict() for s in self.after.suggestions],
            "warnings": self.warnings,
        }


# ---------- per-block measurement ----------

def block_problems(text: str, kind: str, profile, extra_words: list[str]) -> tuple[int, int, int]:
    """(errors, warnings, total) for one block, using the same checks as proofread."""
    errors = warnings = total = 0
    if G.enabled():
        for gi in G.check(text, extra_words=extra_words).issues:
            total += 1
            errors += gi.group in ("spelling", "grammar")
    if kind != "heading" and len(text.split()) >= 4:
        for issue in lint(text, profile, grammar=False).issues:
            if issue.code in BLOCK_CODES:
                total += 1
                warnings += issue.penalty >= 5
    return errors, warnings, total


def guard(old: str, new: str, kind: str) -> list[str]:
    """Reasons to reject a corrected block (empty = acceptable)."""
    reasons = []
    if lost := missing_numbers(old, new):
        reasons.append(f"dropped numbers: {', '.join(lost)}")
    if extra := added_numbers(old, new):
        reasons.append(f"added numbers not in the original: {', '.join(extra)}")
    if names := missing_terms(old, new):
        reasons.append("dropped or altered names: " + ", ".join(f'"{n}"' for n in names))
    if lost_links := [u for u in _URL.findall(old) if u not in new]:
        reasons.append(f"dropped links: {', '.join(lost_links)}")
    if "\n" in new.strip():
        reasons.append("a block must stay a single paragraph, heading or list item (no line breaks)")
    if kind == "heading" and len(new.split()) > max(8, 2 * len(old.split())):
        reasons.append("a heading must stay a short heading")
    if re.match(r"^\s*(#{1,6}\s|[-*+•]\s|\d+[.)]\s)", new):
        reasons.append("do not add Markdown heading or list markers; return plain block text")
    return reasons


# ---------- main ----------

def _apply_safe(text: str, suggestions: list[Suggestion]) -> tuple[str, list[str]]:
    fixes = []
    for s in sorted((s for s in suggestions if s.safe and s.start is not None), key=lambda s: s.start, reverse=True):
        if text[s.start:s.end] == s.excerpt and s.replacement is not None:
            text = text[:s.start] + s.replacement + text[s.end:]
            fixes.append(f"{s.excerpt} → {s.replacement}")
    return text, list(reversed(fixes))


def _document(blocks: list[Block], texts: dict[int, str]) -> str:
    return "\n\n".join(Block(b.id, b.kind, texts[b.id], b.level, b.section, b.marker).markdown() for b in blocks)


def _labelled(ids: list[int], texts: dict[int, str]) -> str:
    return "\n\n".join(f"[block {i}] {texts[i]}" for i in ids)


def apply_corrections(
    report: ProofreadReport,
    client: ChatClient | None = None,
    verifier: Verifier | None = None,
    verify: bool = True,
    max_passes: int = 2,
) -> ApplyResult:
    profile = resolve_profile(report.audience, report.tone)
    blocks = {b.id: b for b in report.blocks}
    texts = {b.id: b.text for b in report.blocks}
    changes = {b.id: BlockChange(b.id, b.kind, b.section, b.text, b.text, "unchanged") for b in report.blocks}
    warnings: list[str] = []

    # 1. Safe fixes, in code.
    for bid, block in blocks.items():
        mine = [s for s in report.suggestions if s.block == bid]
        fixed, fixes = _apply_safe(texts[bid], mine)
        if fixes:
            texts[bid] = fixed
            changes[bid].safe_fixes = fixes
            changes[bid].status = "safe-fixed"

    remaining = [s for s in report.suggestions if not s.safe]
    section_notes = {s.section for s in remaining if s.block is None}
    targets = sorted({s.block for s in remaining if s.block is not None}
                     | {b.id for b in report.blocks if b.section in section_notes and b.kind not in ("heading", "code")})
    has_block_issue = {s.block for s in remaining if s.block is not None}

    doc_words = G.auto_dictionary(_document(report.blocks, texts))
    baseline = {i: block_problems(texts[i], blocks[i].kind, profile, doc_words) for i in targets}

    pending = list(targets)
    feedback: dict[int, str] = {}
    passes = 0
    accepted_any = False
    last_verification: Verification | None = None
    if pending:
        client = client or ChatClient.from_env()
        if verify and verifier is None:
            verifier = LLMVerifier()

    while pending and passes < max_passes:
        passes += 1
        prompt_suggestions = [s for s in remaining
                              if (s.block in pending) or (s.block is None and any(blocks[i].section == s.section for i in pending))]
        prompt = report.model_prompt(prompt_suggestions, texts, {i: feedback[i] for i in pending if i in feedback})
        if not prompt:
            break
        data = client.chat_json(SYSTEM, prompt, SCHEMA)
        returned: dict[int, str] = {}
        for item in data.get("blocks") or []:
            try:
                returned[int(item["id"])] = str(item["text"]).strip()
            except (KeyError, TypeError, ValueError):
                continue
        if ignored := sorted(set(returned) - set(pending)):
            warnings.append(f"pass {passes}: model returned blocks that were not asked for: {ignored}")

        candidates: dict[int, str] = {}
        rejected: list[int] = []
        for bid in pending:
            new = returned.get(bid)
            if new is None or new == texts[bid]:
                if bid in has_block_issue:
                    feedback[bid] = "you returned this block unchanged, but it has listed problems"
                    changes[bid].reasons = [feedback[bid]]
                    rejected.append(bid)
                continue
            reasons = guard(texts[bid], new, blocks[bid].kind)
            if not reasons:
                e0, w0, t0 = baseline[bid]
                e1, w1, t1 = block_problems(new, blocks[bid].kind, profile, doc_words)
                if e1 > e0:
                    reasons.append(f"introduced spelling/grammar errors ({e0} → {e1})")
                if w1 > w0:
                    reasons.append(f"introduced style problems ({w0} → {w1})")
                if bid in has_block_issue and not reasons and t1 >= t0:
                    reasons.append(f"did not reduce the listed problems ({t0} → {t1})")
            if reasons:
                feedback[bid] = "; ".join(reasons)
                changes[bid].reasons = reasons
                rejected.append(bid)
            else:
                candidates[bid] = new

        if verify and candidates:
            ids = sorted(candidates)
            proposed = {**texts, **candidates}
            v = verifier.compare(_labelled(ids, texts), _labelled(ids, proposed))
            last_verification = v
            if not v.equivalent:
                # Find which blocks changed meaning.
                for bid in ids:
                    vb = verifier.compare(texts[bid], candidates[bid])
                    if not vb.equivalent:
                        reasons = [f"meaning changed: {d[:160]}" for d in vb.differences[:3]]
                        feedback[bid] = "; ".join(reasons)
                        changes[bid].reasons = reasons
                        rejected.append(bid)
                        del candidates[bid]
                if candidates:
                    last_verification = verifier.compare(_labelled(sorted(candidates), texts),
                                                         _labelled(sorted(candidates), {**texts, **candidates}))
                    if not last_verification.equivalent:
                        # Still failing together: accept none of this pass's corrections.
                        reason = "meaning check failed for this pass's corrections taken together"
                        for bid in list(candidates):
                            feedback[bid] = reason
                            changes[bid].reasons = [reason]
                            rejected.append(bid)
                        candidates.clear()

        for bid, new in candidates.items():
            texts[bid] = new
            changes[bid].status = "corrected"
            changes[bid].reasons = []
            accepted_any = True
        pending = sorted(set(rejected))

    for bid in pending:
        changes[bid].status = "rejected" if changes[bid].status == "unchanged" else changes[bid].status
        if changes[bid].status == "safe-fixed":
            changes[bid].reasons = ["model correction rejected, kept safe fixes only: " + "; ".join(changes[bid].reasons)]

    for c in changes.values():
        c.after = texts[c.id]

    text = _document(report.blocks, texts)
    after = proofread(text, report.audience, report.tone, is_url=False) if text else report
    verified = None
    if accepted_any and verify:
        verified = last_verification.equivalent if last_verification else None
    return ApplyResult(
        text=text, before=report, after=after,
        changes=[c for c in changes.values() if c.status != "unchanged" or c.reasons],
        passes=passes, verified=verified, verification=last_verification, warnings=warnings,
    )
