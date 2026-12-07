"""Model-backed rewriting. Any backend from humanizer.llm; any object with a
matching `rewrite` method can be swapped in (tests use a fake)."""

from __future__ import annotations

import os
import re
from typing import Protocol

from .lint import Issue
from .llm import ChatClient, strip_thinking
from .profiles import Profile

DEFAULT_MODEL = os.environ.get("HUMANIZER_MODEL", "qwen3:latest")

SYSTEM_PROMPT = """You are a sharp human editor. You rewrite drafts so they read like a thoughtful person wrote them for a specific reader.

Hard rules:
- Keep every fact, number, name, date, link, and claim. Add no new facts. Do not remove substantive points.
- Keep placeholders like [[KEEP_0]] exactly as written, in place.
- Output the rewritten text, then the assumptions section described at the end of the request. No preamble, no other notes, no quotation marks around the text.
- Keep roughly the same length or shorter. Cutting filler is good.
- Keep Markdown only where it helps the reader; otherwise use plain paragraphs.
- Never comment on the writing itself ("no fluff", "just the facts", "straight to the point"). The guidance below is for you, not the reader.
- Do not end with a slogan or a summary line. End on the last substantive point.
- When you cut hype ("game-changer", "testament to"), do not replace it with a new claim, benefit or promise the draft doesn't make. If the draft gives no concrete impact, just cut the hype.

How good human writing sounds:
- Varied rhythm: some short sentences. Some longer ones that carry a full thought.
- Concrete, plain words. "Use", not "leverage". "Shows", not "is a testament to".
- Start with the point. No throat-clearing openers, no summary closers that repeat what was said.
- Few dashes. Commas, periods, and parentheses do most of the work.
- Not everything comes in threes.
- Commit to claims; don't stack hedges.
- Active voice: say who does what."""


ASSUMPTIONS_MARKER = "===ASSUMPTIONS==="

RESTRUCTURE_INSTRUCTIONS = """## Restructure required
This draft packs decision logic into prose. Do not just split sentences; that breaks which condition leads to which action. Rebuild it:
- Start with one plain sentence saying when the rule applies (its trigger conditions and defaults).
- Then a bulleted list with one item per case. Each item: the condition in bold, a colon, then the action.
- When a case has fallbacks tried in order ("do A if possible, else B, else C"), write them as a numbered sub-list under that case, in the original order.
- Write setting names in italics with their defaults in parentheses, e.g. *Max Rolls* (default 2; 0 means no limit).
- End with any statement about what does NOT affect the rule, as its own sentence.
- Keep every case, every condition, every default value, and the order of fallbacks exactly. Never attach an action to a different condition than the original did."""

ASSUMPTIONS_INSTRUCTIONS = f"""## Assumptions
After the rewritten text, write a line containing only {ASSUMPTIONS_MARKER}
Under it, list each phrase from the draft whose meaning you were not sure of, one per line, as:
- "exact phrase from the draft" -> how you interpreted it
If every phrase was clear, write: none"""


class Rewriter(Protocol):
    def rewrite(self, text: str, profile: Profile, issues: list[Issue], feedback: str = "") -> str: ...


def split_assumptions(raw: str) -> tuple[str, list[str]]:
    """Separate the rewritten text from the model's list of assumptions."""
    if ASSUMPTIONS_MARKER not in raw:
        return raw.strip(), []
    text, _, tail = raw.partition(ASSUMPTIONS_MARKER)
    items = []
    for line in tail.splitlines():
        line = line.strip().lstrip("-*• ").strip()
        if "exact phrase from the draft" in line or "how you interpreted it" in line:
            continue  # the model echoed the format template
        if line and line.lower().rstrip(".") != "none":
            items.append(line.replace(" -> ", " → "))
    return text.strip(), items


def build_user_prompt(text: str, profile: Profile, issues: list[Issue], feedback: str = "") -> str:
    parts = ["## Reader and tone", profile.describe()]
    if profile.voice_samples:
        parts.append("## Voice to match\nMatch the rhythm, word choice, and formality of these samples (style only; do not copy content):")
        for i, s in enumerate(profile.voice_samples[:3], 1):
            parts.append(f"<sample {i}>\n{s.strip()[:1500]}\n</sample {i}>")
    if issues:
        parts.append("## Problems found in this draft (fix all of them)")
        parts.extend(f"- {i.instruction()}" for i in issues)
    if feedback:
        parts.append(f"## Your previous attempt was rejected\n{feedback}")
    if any(i.code == "dense-logic" for i in issues):
        parts.append(RESTRUCTURE_INSTRUCTIONS)
    parts.append(ASSUMPTIONS_INSTRUCTIONS)
    parts.append(f"## Draft\n<draft>\n{text}\n</draft>")
    parts.append(f"Rewrite the draft now. Output the rewritten text, then {ASSUMPTIONS_MARKER} and your assumptions.")
    return "\n\n".join(parts)


def clean_output(raw: str) -> str:
    out = strip_thinking(raw)
    out = re.sub(r"^</?draft>\s*|\s*</?draft>$", "", out).strip()
    # Drop a leading "Here is the rewritten text:" style line if the model adds one.
    out = re.sub(r"^(here('?s| is) (the|your) (rewritten|revised|edited)[^\n]*:)\s*\n", "", out, flags=re.IGNORECASE)
    if len(out) >= 2 and out[0] == out[-1] == '"':
        out = out[1:-1].strip()
    return out


class LLMRewriter:
    """Rewrites with any configured chat backend (see humanizer.llm)."""

    def __init__(self, client: ChatClient | None = None, temperature: float = 0.4, model: str | None = None):
        self.client = client or ChatClient.from_env()
        if model:
            self.client.model = model
        self.temperature = temperature

    @property
    def model(self) -> str:
        return self.client.model

    def rewrite(self, text: str, profile: Profile, issues: list[Issue], feedback: str = "") -> str:
        raw = self.client.chat(SYSTEM_PROMPT, build_user_prompt(text, profile, issues, feedback), self.temperature)
        return clean_output(raw)


OllamaRewriter = LLMRewriter  # backwards-compatible name
