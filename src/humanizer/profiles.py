"""Audience and tone presets.

A Profile combines who is reading (audience) with how it should sound (tone).
Unknown audience/tone strings are accepted and passed to the model as free
text, with neutral numeric targets.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Audience:
    name: str
    description: str
    grade_min: float  # Flesch-Kincaid grade range the text should land in
    grade_max: float
    target_sentence_len: int  # average words per sentence
    allow_bullets: bool
    guidance: str


@dataclass(frozen=True)
class Tone:
    name: str
    guidance: str


AUDIENCES: dict[str, Audience] = {
    "general": Audience(
        "general", "A broad, non-specialist adult audience.",
        6, 9, 15, True,
        "Plain words. Explain any term a smart outsider would not know.",
    ),
    "executive": Audience(
        "executive", "Busy senior decision-makers.",
        8, 12, 16, True,
        "Lead with the conclusion or ask. Numbers over adjectives. Cut background they already know.",
    ),
    "technical": Audience(
        "technical", "Engineers and technical practitioners.",
        9, 14, 18, True,
        "Precise terms are fine; marketing language is not. Prefer concrete specifics, versions, and examples.",
    ),
    "customer": Audience(
        "customer", "Customers or end users of a product.",
        5, 8, 13, True,
        "Talk to them as 'you'. Focus on what they can do and what happens next. No internal jargon.",
    ),
    "academic": Audience(
        "academic", "Researchers and academic readers.",
        11, 16, 22, False,
        "Careful claims tied to evidence. Formal but not padded. Full paragraphs, not bullet lists.",
    ),
    "casual": Audience(
        "casual", "Friends, community, social or blog readers.",
        5, 8, 12, False,
        "Write like you talk. Contractions, short paragraphs, the occasional fragment.",
    ),
}

TONES: dict[str, Tone] = {
    "neutral": Tone("neutral", "Even and matter-of-fact. No hype, no warmth for its own sake."),
    "friendly": Tone("friendly", "Warm and approachable. Contractions. Speak to the reader directly."),
    "formal": Tone("formal", "Polished and professional, but still plain. No slang; no stiffness for its own sake."),
    "direct": Tone("direct", "Short and blunt. Say the point first. No softening or filler."),
    "persuasive": Tone("persuasive", "Confident and concrete. Make the case with specifics, not superlatives."),
    "empathetic": Tone("empathetic", "Acknowledge the reader's situation plainly before moving to what helps."),
}


@dataclass(frozen=True)
class Profile:
    audience: Audience
    tone: Tone
    voice_samples: tuple[str, ...] = field(default_factory=tuple)

    def describe(self) -> str:
        return (
            f"Audience: {self.audience.description} {self.audience.guidance}\n"
            f"Tone: {self.tone.guidance}\n"
            f"Target reading level: grade {self.audience.grade_min:g}-{self.audience.grade_max:g}. "
            f"Aim for about {self.audience.target_sentence_len} words per sentence on average, "
            "but vary lengths: mix short sentences with longer ones.\n"
            + ("Bullet lists are acceptable when the content is genuinely a list."
               if self.audience.allow_bullets
               else "Use paragraphs, not bullet lists.")
        )


def resolve_profile(
    audience: str = "general",
    tone: str = "neutral",
    voice_samples: list[str] | None = None,
) -> Profile:
    a = AUDIENCES.get(audience.lower().strip())
    if a is None:
        base = AUDIENCES["general"]
        a = Audience("custom", audience, base.grade_min, base.grade_max,
                     base.target_sentence_len, base.allow_bullets, "")
    t = TONES.get(tone.lower().strip()) or Tone("custom", tone)
    return Profile(a, t, tuple(voice_samples or ()))
