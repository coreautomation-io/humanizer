"""Phrase and pattern lists for spotting machine-sounding prose.

Each entry maps a regex (case-insensitive, word-bounded where it matters)
to a short hint the rewriter can act on. Keep hints concrete: they are
passed to the model verbatim.
"""

from __future__ import annotations

# Words and phrases LLMs overuse. Value = suggested direction.
AI_VOCAB: dict[str, str] = {
    r"\bdelv(e|es|ed|ing)\b": "use 'look at', 'dig into', or cut",
    r"\ba (powerful|versatile|comprehensive)( and \w+)? (tool|platform|solution|framework)\b": "cut the sales label; say what it does",
    r"\b(straightforward|simple), (efficient|fast|quick),? and \w+\b": "cut the adjective pile; state one concrete fact or nothing",
    r"\btapestry\b": "cut the metaphor; say what you mean",
    r"\btestament to\b": "say 'shows' or 'proves'",
    r"\bcrucial\b": "use 'key', 'important', or cut",
    r"\bpivotal\b": "use 'key' or cut",
    r"\brobust\b": "use 'strong', 'reliable', or be specific",
    r"\bseamless(ly)?\b": "use 'smooth', or cut",
    r"\bleverag(e|es|ed|ing)\b": "use 'use'",
    r"\butiliz(e|es|ed|ing)\b": "use 'use'",
    r"\bfacilitat(e|es|ed|ing)\b": "use 'help' or 'make easier'",
    r"\bfurthermore\b": "cut, or use 'also'",
    r"\bmoreover\b": "cut, or use 'also'",
    r"\badditionally\b": "cut, or use 'also'",
    r"\bin today'?s(?: (?:fast-paced|digital|modern|ever-changing|rapidly evolving|competitive|interconnected))+ (world|landscape|age|era|environment)\b": "cut the throat-clearing opener",
    r"\bever[- ](evolving|changing)\b": "cut or be specific",
    r"\b(it'?s|it is) (worth noting|important to note|important to remember) that\b": "cut; just state the point",
    r"\bnavigat(e|es|ing) the (complexities|landscape|challenges)\b": "say what the reader actually has to do",
    r"\blandscape\b": "name the actual market, field, or situation",
    r"\brealm\b": "use 'area' or 'field', or cut",
    r"\bfoster(s|ed|ing)?\b": "use 'build', 'encourage', or 'grow'",
    r"\bembark(s|ed|ing)? on\b": "use 'start' or 'begin'",
    r"\bunlock(s|ed|ing)? (the |their |your |its |our )?(full |true )?(potential|power)\b": "cut it; name a concrete improvement only if the text already states one",
    r"\belevat(e|es|ed|ing)\b": "use 'improve' or 'raise'",
    r"\bgame[- ]chang(er|ing)\b": "cut it; state the impact only if the text already gives it",
    r"\bcutting[- ]edge\b": "use 'new' or name the feature",
    r"\bstreamlin(e|es|ed|ing)\b": "use 'simplify' or 'speed up'",
    r"\bempower(s|ed|ing)?\b": "use 'lets' or 'helps', or cut",
    r"\bholistic\b": "use 'complete' or 'overall', or cut",
    r"\bsynerg(y|ies|istic)\b": "cut it",
    r"\bparadigm\b": "use 'model' or 'approach'",
    r"\bmyriad\b": "use 'many'",
    r"\bplethora\b": "use 'many' or 'a lot of'",
    r"\bmeticulous(ly)?\b": "use 'careful', or cut",
    r"\bintricat(e|ies)\b": "use 'complex' or 'detailed', or be specific",
    r"\bnuanced?\b": "say what the nuance is",
    r"\bresonat(e|es|ed|ing)\b": "cut it",
    r"\bunderscor(e|es|ed|ing)\b": "use 'shows' or 'highlights'",
    r"\bboast(s|ed|ing)?\b": "use 'has'",
    r"\ba (wide|broad|diverse) (range|array|variety) of\b": "use 'many' or list them",
    r"\bat the end of the day\b": "cut",
    r"\bin (conclusion|summary)\b": "cut; end on the point itself",
    r"\bultimately\b": "usually cut",
    r"\bessentially\b": "usually cut",
    r"\bnotably\b": "usually cut",
    r"\b(commitment|dedication) to (innovation|excellence)\b": "cut the corporate-values closer; end on a concrete fact or next step",
    r"\binnovation, excellence\b": "cut the corporate-values list",
    r"\bkey takeaways?\b": "cut the label; state the point",
    r"\bdive (into|deeper)\b": "use 'look at' or cut",
    r"\bdeep dive\b": "use 'close look' or 'review'",
}

# Chatbot framing that never belongs in delivered text.
CHATBOT_FRAMING: dict[str, str] = {
    r"^\s*(certainly|absolutely|of course|sure)[!,.]": "delete the chatbot acknowledgement",
    r"\bgreat question\b": "delete",
    r"\bcongratulations\b": "delete; say what the reader can do next, if anything",
    r"\bin this (chapter|section|guide|article|tutorial),? (we|you) will\b": "delete the preview; start with the first real point",
    r"\bi hope this helps\b": "delete",
    r"\blet me know if you (have any|need any|'?d like)\b": "delete the offer",
    r"\bfeel free to\b": "delete or rephrase as a direct instruction",
    r"\bas an ai\b": "delete",
    r"\blet'?s (dive|delve|explore|take a look|break (it|this) down)\b": "delete the signpost; start with the content",
    r"\bhere'?s (a|the) (breakdown|overview|rundown)\b": "delete the signpost",
    r"\bi'?d be happy to\b": "delete",
    # Style instructions leaking into the text as content.
    r"\bno (fluff|hype|filler|jargon|nonsense)\b": "delete: this comments on the writing instead of saying something",
    r"\bjust (the )?(results|facts)\b\.?\s*$": "delete the slogan-style closer",
    r"\b(that'?s|here'?s) the (result|bottom line|short version)\b": "delete the framing",
    r"\b(straight|right) to the point\b": "delete",
    r"\bplain and simple\b": "delete",
}

# Hedging stacks that make text sound evasive.
HEDGES: dict[str, str] = {
    r"\b(may|might|could) potentially\b": "pick one: 'may' or 'could'",
    r"\bcould possibly\b": "use 'could'",
    r"\barguably\b": "commit to the claim or cut it",
    r"\bit (can|could) be argued that\b": "state the claim directly",
    r"\bto some extent\b": "be specific or cut",
    r"\bin many ways\b": "name one way or cut",
    r"\bgenerally speaking\b": "cut",
}

# "It's not X, it's Y" / "not just X, but Y" contrast template.
CONTRAST_TEMPLATE = (
    r"\b(?:is|was|are|were|it'?s|that'?s|this is)(?:n'?t| not) (?:just |only |merely |simply |about )?[^.;!?]{1,60}?(?:[,;:]|\s[—–-]{1,2})\s*(?:it'?s|it is|it was|they'?re|but|rather)\b"
    r"|\b(?:is|was|are|were)(?:n'?t| not) (?:just|only|merely|simply) [^.;!?]{1,60}?\.\s+(?:it|they) (?:was|is|were|are)\b"
    r"|\bnot (?:just|only|merely) [^.;!?]{1,60}?,? but(?: also)?\b"
)

# "X, Y, and Z" lists inside prose.
TRIPLET = r"\b[\w'-]+(?: [\w'-]+){0,3}, [\w'-]+(?: [\w'-]+){0,3},? and [\w'-]+"

# Rough passive-voice detector: be-verb + past participle.
PASSIVE = r"\b(is|are|was|were|be|been|being)\s+(\w+ly\s+)?\w+(ed|en)\b"
