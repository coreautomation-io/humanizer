"""Meaning check: does a rewrite keep the original's rules?

A single holistic "are these the same?" question is too open for a small
model: it nitpicks wording or misses dropped branches. Instead:

1. Extract the original's rules once, as separate when → then items, with
   fallback chains expanded into one rule per branch. (Cached per original.)
2. For each rule, ask whether the rewrite states it, and require an exact
   quote from the rewrite as evidence.
3. Check every quote in code. Claimed support with a quote that isn't in
   the rewrite counts as missing.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Protocol


from .llm import ChatClient


@dataclass
class Rule:
    id: int
    when: str
    then: str

    def __str__(self) -> str:
        return f"when {self.when} → {self.then}"


@dataclass
class RuleCheck:
    rule: Rule
    supported: bool
    quote: str = ""
    reason: str = ""


@dataclass
class Verification:
    equivalent: bool
    differences: list[str] = field(default_factory=list)
    rules_checked: int = 0
    checks: list[RuleCheck] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "equivalent": self.equivalent,
            "differences": self.differences,
            "rules_checked": self.rules_checked,
            "rules": [{"when": c.rule.when, "then": c.rule.then, "supported": c.supported,
                       "quote": c.quote, "reason": c.reason} for c in self.checks],
        }


class Verifier(Protocol):
    def compare(self, original: str, candidate: str) -> Verification: ...


# ---------- prompts ----------

EXTRACT_SYSTEM = "You turn a text into a complete, literal list of the substantive rules and facts it states, skipping rhetoric and filler. You do not interpret, improve, or add anything."

EXTRACT_SCHEMA = {
    "type": "object",
    "properties": {"rules": {"type": "array", "items": {
        "type": "object",
        "properties": {"when": {"type": "string"}, "then": {"type": "string"}},
        "required": ["when", "then"],
    }}},
    "required": ["rules"],
}


def build_extract_prompt(original: str) -> str:
    return f"""List every rule and fact in the TEXT as separate items, each with "when" (the condition) and "then" (the result).

- Expand fallback chains. "If X do A, else if Y do B, else C" becomes three items: when X → A; when not X and Y → B; when not X and not Y → C. Repeat any outer condition in every item.
- When the whole rule only applies under some trigger, make that its own item (then: "the rule applies").
- Default values are items too (when: "<setting> is not set", then: "<setting> is <value>").
- Statements that something does NOT matter are items too (when: "<thing> is set", then: "it has no effect on <what>").
- Plain facts with no condition use when: "always".
- Only list SUBSTANCE: conditions, actions, numbers, names, dates, defaults, specific outcomes, and concrete claims a reader could check.
- SKIP rhetoric that a good editor may cut: hype and intensifiers ("transformative", "nothing short of", "seamlessly"), opinions and value statements ("our commitment to excellence"), generic claims ("cloud is crucial to stay competitive"), and filler. Keep the concrete fact inside a hyped sentence (e.g. "costs fell 23%") but drop the hype around it.
- Use the text's own words. If a phrase is unclear, copy it as written. Do not merge items.

Example.
<example_text>
Auto Heat, on by default, runs when the room is below Target (20). If the window is open, it pauses; otherwise it heats while Boost is on and boosts remain under Max Boosts (3), else it heats slowly. Eco Mode does not affect this.
</example_text>
<example_rules>
{{"rules": [
 {{"when": "Auto Heat is not set", "then": "Auto Heat is on"}},
 {{"when": "Target is not set", "then": "Target is 20"}},
 {{"when": "Max Boosts is not set", "then": "Max Boosts is 3"}},
 {{"when": "Auto Heat is on and the room is below Target", "then": "the rule applies"}},
 {{"when": "the rule applies and the window is open", "then": "it pauses"}},
 {{"when": "the rule applies and the window is not open and Boost is on and boosts remain under Max Boosts", "then": "it heats (boost)"}},
 {{"when": "the rule applies and the window is not open and (Boost is off or no boosts remain)", "then": "it heats slowly"}},
 {{"when": "Eco Mode is set", "then": "it has no effect on this rule"}}
]}}
</example_rules>

Now do the same for this text.
<text>
{original}
</text>

Return JSON only."""


CHECK_SYSTEM = "You check whether a REWRITE states specific rules. Different wording, formatting and order are fine. Changed conditions, results, values or dropped branches are not."

CHECK_SCHEMA = {
    "type": "object",
    "properties": {
        "added_claims": {"type": "array", "items": {
            "type": "object",
            "properties": {"claim": {"type": "string"}, "quote": {"type": "string"}},
            "required": ["claim", "quote"],
        }},
        "checks": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "id": {"type": "integer"},
            "supported": {"type": "boolean"},
            "quote": {"type": "string"},
            "reason": {"type": "string"},
        },
        "required": ["id", "supported", "quote", "reason"],
    }}},
    "required": ["checks", "added_claims"],
}


def build_check_prompt(candidate: str, rules: list[Rule], original: str = "") -> str:
    listed = "\n".join(f"{r.id}. when {r.when} → {r.then}" for r in rules)
    orig = f"<original>\n{original}\n</original>\n\n" if original else ""
    return f"""{orig}<rewrite>
{candidate}
</rewrite>

<rules>
{listed}
</rules>

For EACH numbered rule, decide whether the REWRITE states it: the same condition leads to the same result, with the same values.
A rule is NOT supported if the rewrite leaves it out, attaches the result to a different condition, drops part of the condition, or changes a value.
For each rule return:
- id: the rule number
- supported: true or false
- quote: the exact words from the REWRITE that state this rule, copied character for character (empty if not supported)
- reason: if not supported, what is missing or different (otherwise empty)

Then list added_claims: concrete claims, benefits, promises or facts in the REWRITE that the ORIGINAL does not state or clearly imply. For each give the claim and the exact words from the REWRITE (quote), copied character for character.
Do NOT list: rewording of something the original says, removed or toned-down hype, clarifications of terms the original uses, or structure (lists, headings). Leave added_claims empty if there are none.
Return JSON only."""


# ---------- quote grounding ----------

def _norm(s: str) -> str:
    s = s.translate(str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "—": "-", "–": "-"}))
    s = re.sub(r"[*_`]", "", s)
    return re.sub(r"\s+", " ", s).strip().lower()


def quote_in(quote: str, text: str) -> bool:
    """True if every part of `quote` (split on ellipses) appears in `text`."""
    hay = _norm(text)
    parts = [p.strip(" .,;:\"'") for p in re.split(r"\.\.\.|…", _norm(quote))]
    parts = [p for p in parts if len(p) >= 4]
    return bool(parts) and all(p in hay for p in parts)


def evaluate(rules: list[Rule], raw_checks: list[dict], candidate: str,
             added: list[dict] | None = None) -> Verification:
    by_id = {c.get("id"): c for c in raw_checks}
    checks: list[RuleCheck] = []
    for r in rules:
        c = by_id.get(r.id)
        if c is None:
            checks.append(RuleCheck(r, False, reason="not checked"))
            continue
        supported, quote, reason = bool(c.get("supported")), c.get("quote", "") or "", c.get("reason", "") or ""
        if supported and not quote_in(quote, candidate):
            supported, reason = False, f"claimed support, but the quote is not in the rewrite: {quote[:80]!r}"
        checks.append(RuleCheck(r, supported, quote if supported else "", reason))
    diffs = [f"{c.rule}: {c.reason or 'not stated in rewrite'}" for c in checks if not c.supported]
    # Added claims count only when grounded in a real quote from the rewrite.
    for a in added or []:
        quote, claim = (a.get("quote") or "").strip(), (a.get("claim") or "").strip()
        if quote and quote_in(quote, candidate):
            diffs.append(f"added claim not in the original: {claim or quote} (\"{quote[:100]}\")")
    return Verification(bool(rules) and not diffs, diffs, len(rules), checks)


# ---------- model-backed implementation ----------

class LLMVerifier:
    """Meaning check using the VERIFY backend (falls back to the main one)."""

    def __init__(self, client: ChatClient | None = None, model: str | None = None):
        self.client = client or ChatClient.from_env("VERIFY")
        if model:
            self.client.model = model
        self._rules: dict[str, list[Rule]] = {}

    @property
    def model(self) -> str:
        return self.client.model

    def _call(self, system: str, user: str, schema: dict) -> dict:
        try:
            return self.client.chat_json(system, user, schema)
        except RuntimeError as e:
            raise RuntimeError(f"meaning check failed: {e}") from e

    def rules_for(self, original: str) -> list[Rule]:
        key = hashlib.sha256(original.encode()).hexdigest()
        if key not in self._rules:
            data = self._call(EXTRACT_SYSTEM, build_extract_prompt(original), EXTRACT_SCHEMA)
            self._rules[key] = [Rule(i, r["when"].strip(), r["then"].strip())
                                for i, r in enumerate(data.get("rules") or [], 1)
                                if r.get("when", "").strip() and r.get("then", "").strip()]
        return self._rules[key]

    def compare(self, original: str, candidate: str) -> Verification:
        rules = self.rules_for(original)
        if not rules:
            return Verification(False, ["could not extract any rules from the original"])
        data = self._call(CHECK_SYSTEM, build_check_prompt(candidate, rules, original), CHECK_SCHEMA)
        return evaluate(rules, data.get("checks") or [], candidate, data.get("added_claims") or [])


OllamaVerifier = LLMVerifier  # backwards-compatible name

__all__ = ["LLMVerifier", "OllamaVerifier", "Rule", "RuleCheck", "Verification", "Verifier", "evaluate", "quote_in"]
