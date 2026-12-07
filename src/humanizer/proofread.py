"""Proofread published content and produce suggestions for a model to apply.

Input: a URL, HTML, Markdown or plain text. No model is called here: the
checks are Harper (spelling/grammar) plus the style linter, so results are
fast and repeatable. The output includes `model_prompt`, a ready-made request
that hands only the affected blocks and their problems to a model and asks
for corrected text back as JSON.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser

import httpx

from . import grammar as G
from .lint import Issue, lint
from .profiles import Profile, resolve_profile

MAX_BYTES = 5_000_000
USER_AGENT = "humanizer-proofread/0.1"

# Checks that make sense on a single block vs. across a section.
BLOCK_CODES = {"chatbot-framing", "ai-vocabulary", "hedging", "contrast-template", "dense-logic",
               "run-on", "inline-settings", "unformatted-identifiers"}
SECTION_CODES = {"monotone-rhythm", "long-sentences", "reading-level-high", "reading-level-low",
                 "rule-of-three", "dash-overuse", "passive-voice", "repetitive-openers", "exclamations", "emoji"}


# ---------- extraction ----------

@dataclass
class Block:
    id: int
    kind: str  # heading | paragraph | list-item | code | table (code and tables are kept, never checked)
    text: str
    level: int = 0  # heading level
    section: str = ""
    marker: str = "-"  # list-item marker as written ("-", "1.")

    @property
    def prose(self) -> bool:
        return self.kind not in ("code", "table")

    def markdown(self) -> str:
        if self.kind == "heading":
            return "#" * max(1, self.level) + " " + self.text
        if self.kind == "list-item":
            return f"{self.marker or '-'} " + self.text
        return self.text


_SKIP = {"script", "style", "noscript", "svg", "template", "iframe", "nav", "footer", "form", "button", "select", "head"}
_BLOCK = {"p", "li", "blockquote", "figcaption", "td", "th", "dd", "dt", "summary", "caption",
          "div", "section", "article", "main", "header", "aside", "ul", "ol", "table", "tr", "br", "hr",
          "h1", "h2", "h3", "h4", "h5", "h6"}
_VOID = {"br", "hr", "img", "input", "meta", "link", "source", "wbr"}
_CODE_TAGS = {"code", "kbd", "samp", "tt"}
_JOIN = "\x00"  # marks an inline-tag boundary; becomes a space only between two letters


class _Extractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.skip = 0
        self.buf: list[str] = []
        self.raw: list[tuple[str, int, str, bool]] = []  # kind, level, text, in_main
        self.title = ""
        self._in_title = False
        self.in_main = 0
        self.saw_main = False

    def _kind(self) -> tuple[str, int]:
        for tag in reversed(self.stack):
            if len(tag) == 2 and tag[0] == "h" and tag[1].isdigit():
                return "heading", int(tag[1])
            if tag == "li":
                return "list-item", 0
        return "paragraph", 0

    def _flush(self) -> None:
        text = "".join(self.buf)
        text = re.sub(rf"(?<=\w){_JOIN}+(?=\w)", " ", text).replace(_JOIN, "")
        text = re.sub(r"\s+", " ", text).strip()
        self.buf = []
        if text:
            kind, level = self._kind()
            self.raw.append((kind, level, text, self.in_main > 0))

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self._in_title = True
        if self.skip or tag in _SKIP:
            if tag not in _VOID:
                self.skip += 1
            return
        if tag in _BLOCK:
            self._flush()
        elif tag in _CODE_TAGS:
            self.buf.append("`")
        else:
            self.buf.append(_JOIN)
        if tag in ("main", "article"):
            self.in_main += 1
            self.saw_main = True
        if tag not in _VOID:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if self.skip:
            if tag in _SKIP or tag not in _VOID:
                self.skip -= 1
            return
        if tag in _BLOCK:
            self._flush()
        elif tag in _CODE_TAGS:
            self.buf.append("`")
        else:
            self.buf.append(_JOIN)
        if tag in ("main", "article") and self.in_main:
            self.in_main -= 1
        # pop to the matching tag (HTML is often not well nested)
        if tag in self.stack:
            while self.stack and self.stack.pop() != tag:
                pass

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if not self.skip:
            self.buf.append(data)


def blocks_from_html(html: str) -> tuple[str, list[Block]]:
    p = _Extractor()
    p.feed(html)
    p.close()
    p._flush()
    raw = [r for r in p.raw if r[3]] if p.saw_main else p.raw
    return re.sub(r"\s+", " ", p.title).strip(), _finish(raw)


_MD_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_MD_BULLET = re.compile(r"^\s*([-*+•]|\d+[.)])\s+(.*)$")
_MD_FENCE = re.compile(r"^\s*(```|~~~)")
_MD_TABLE = re.compile(r"^\s*\|")


def blocks_from_text(text: str) -> list[Block]:
    raw: list[tuple] = []
    para: list[str] = []
    fence: list[str] = []
    table: list[str] = []
    continuing = False  # the previous line was part of a list item

    def flush():
        if para:
            raw.append(("paragraph", 0, " ".join(s.strip() for s in para), True))
            para.clear()
        if table:
            raw.append(("table", 0, "\n".join(table), True))
            table.clear()

    for line in text.splitlines():
        was_item = continuing
        continuing = False
        if fence:
            fence.append(line)
            if _MD_FENCE.match(line) and line.strip().startswith(fence[0].strip()[:3]):
                raw.append(("code", 0, "\n".join(fence), True))
                fence = []
            continue
        if (raw and raw[-1][0] == "list-item" and not para and not table and line.strip()
                and not _MD_FENCE.match(line) and not _MD_HEADING.match(line) and not _MD_BULLET.match(line)
                and was_item):
            # A wrapped list item: the next line continues it, indented or not.
            kind, level, text, flag, marker = raw[-1]
            raw[-1] = (kind, level, f"{text} {line.strip()}", flag, marker)
            continuing = True
        elif _MD_TABLE.match(line) and not para:
            table.append(line)
        elif _MD_FENCE.match(line):
            flush()
            fence = [line]
        elif not line.strip():
            flush()
        elif m := _MD_HEADING.match(line):
            flush()
            raw.append(("heading", len(m.group(1)), m.group(2).strip(), True))
        elif m := _MD_BULLET.match(line):
            flush()
            raw.append(("list-item", 0, m.group(2).strip(), True, m.group(1)))
            continuing = True
        else:
            para.append(line)
    flush()
    if fence:  # unclosed fence: keep it as code
        raw.append(("code", 0, "\n".join(fence), True))
    return _finish(raw)


def _finish(raw: list[tuple[str, int, str, bool]]) -> list[Block]:
    blocks: list[Block] = []
    section = ""
    for kind, level, text, _, *rest in raw:
        if blocks and blocks[-1].text == text and kind != "code":
            continue  # repeated text (e.g. a heading echoed in a label)
        if kind == "heading":
            section = text
        blocks.append(Block(len(blocks) + 1, kind, text, level, section, rest[0] if rest else "-"))
    return blocks


def fetch(url: str, timeout: float = 20.0) -> tuple[str, str]:
    """Download a page. Returns (content_type, body)."""
    if not re.match(r"^https?://", url):
        raise ValueError("only http(s) URLs are supported")
    try:
        with httpx.stream("GET", url, timeout=timeout, follow_redirects=True,
                          headers={"User-Agent": USER_AGENT, "Accept": "text/html,text/plain,text/markdown"}) as r:
            r.raise_for_status()
            chunks, size = [], 0
            for chunk in r.iter_bytes():
                size += len(chunk)
                if size > MAX_BYTES:
                    raise ValueError(f"page is larger than {MAX_BYTES // 1_000_000} MB")
                chunks.append(chunk)
            body = b"".join(chunks).decode(r.encoding or "utf-8", errors="replace")
            return r.headers.get("content-type", ""), body
    except httpx.HTTPError as e:
        raise RuntimeError(f"could not fetch {url}: {e}") from e


# ---------- report ----------

@dataclass
class Suggestion:
    id: int
    block: int | None  # None = applies to the whole section
    section: str
    category: str
    severity: str  # error | warning | suggestion
    issue: str
    excerpt: str = ""
    replacement: str | None = None
    safe: bool = False  # a mechanical fix that can be applied without judgment
    start: int | None = None  # character offsets of `excerpt` within the block (spelling/grammar only)
    end: int | None = None

    def to_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class ProofreadReport:
    source: str
    title: str
    blocks: list[Block]
    suggestions: list[Suggestion]
    score: int
    stats: dict
    grammar_check: str
    audience: str = "general"
    tone: str = "neutral"
    notes: list[str] = field(default_factory=list)

    @property
    def summary(self) -> dict:
        out: dict[str, int] = {}
        for s in self.suggestions:
            out[s.category] = out.get(s.category, 0) + 1
        return out

    @property
    def affected_blocks(self) -> list[Block]:
        ids = {s.block for s in self.suggestions if s.block is not None}
        sections = {s.section for s in self.suggestions if s.block is None}
        return [b for b in self.blocks if b.id in ids or (b.section in sections and b.prose and b.kind != "heading")]

    def model_prompt(self, suggestions: list[Suggestion] | None = None, texts: dict[int, str] | None = None,
                     feedback: dict[int, str] | None = None) -> str:
        """A self-contained request for a model to correct the affected blocks.

        `suggestions` restricts the problems listed (default: all), `texts`
        overrides block text (e.g. after safe fixes), and `feedback` adds a
        note per block (e.g. why a previous correction was rejected)."""
        suggestions = self.suggestions if suggestions is None else suggestions
        texts, feedback = texts or {}, feedback or {}
        if not suggestions:
            return ""
        by_block: dict[int, list[Suggestion]] = {}
        section_notes: dict[str, list[Suggestion]] = {}
        for s in suggestions:
            if s.block is None:
                section_notes.setdefault(s.section, []).append(s)
            else:
                by_block.setdefault(s.block, []).append(s)
        prof = resolve_profile(self.audience, self.tone)
        lines = [
            "You are proofreading published web content. Correct the numbered blocks below.",
            "",
            "Rules:",
            "- Fix every listed error. Apply 'safe' fixes exactly as given.",
            "- For other suggestions, use judgment: fix them if it improves the text without changing meaning.",
            "- Keep every fact, number, name, product term and link. Do not add claims.",
            "- When you cut hype, do not replace it with a new benefit or promise; if the text gives no concrete impact, just cut it.",
            "- Keep each block's role: a heading stays a short heading, a list item stays one item.",
            "- Change only what the problems call for; leave correct text alone.",
            "",
            f"Reader and tone:\n{prof.describe()}",
            "",
            f"Source: {self.source}" + (f" ({self.title})" if self.title else ""),
            "",
        ]
        sections = set(section_notes)
        for b in self.blocks:
            if b.id not in by_block and not (b.section in sections and b.prose and b.kind != "heading"):
                continue
            lines.append(f"[block {b.id}] ({b.kind}{', section: ' + b.section if b.section and b.kind != 'heading' else ''})")
            lines.append(texts.get(b.id, b.text))
            if b.id in feedback:
                lines.append(f"  - [previous correction rejected] {feedback[b.id]}")
            for s in by_block.get(b.id, []):
                fix = f" → {s.replacement!r}" if s.replacement else ""
                tag = "safe fix" if s.safe else s.severity
                ex = f' "{s.excerpt}"' if s.excerpt else ""
                lines.append(f"  - [{tag}] {s.category}:{ex} {s.issue}{fix}")
            lines.append("")
        for section, notes in section_notes.items():
            lines.append(f"[section: {section or '(top of page)'}] applies to all its blocks")
            lines.extend(f"  - [{s.severity}] {s.category}: {s.issue}" for s in notes)
            lines.append("")
        lines.append('Return JSON only: {"blocks": [{"id": <block number>, "text": "<corrected text>"}]}, '
                     "including only blocks you changed.")
        return "\n".join(lines)

    def to_dict(self) -> dict:
        return {
            "source": self.source,
            "title": self.title,
            "score": self.score,
            "grammar_check": self.grammar_check,
            "summary": self.summary,
            "stats": self.stats,
            "notes": self.notes,
            "suggestions": [s.to_dict() for s in self.suggestions],
            "blocks": [{"id": b.id, "kind": b.kind, "section": b.section, "text": b.text} for b in self.blocks],
            "model_prompt": self.model_prompt(),
        }


def _common_words(doc: str) -> list[str]:
    """Words Harper already knows: no need to list them as assumed terms."""
    exe = G.harper_path()
    if not exe:
        return []
    import subprocess
    words = sorted(set(re.findall(r"[A-Za-z]+", doc)))
    try:
        out = subprocess.run([exe, "lint", "--format", "json", "--quiet", "--only", "SpellCheck",
                              "-u", "/dev/null", "-f", "/nonexistent"],
                             input=" ".join(words), capture_output=True, text=True, timeout=60).stdout
        unknown = {i.matched for i in G.parse_harper_json(out)}
    except (subprocess.TimeoutExpired, OSError, ValueError):
        return words
    return [w for w in words if w not in unknown]


def _severity(issue: Issue) -> str:
    if issue.code in ("spelling", "grammar"):
        return "error"
    return "warning" if issue.penalty >= 5 else "suggestion"


def _strip_ellipsis(s: str) -> str:
    return s.strip("…").strip()


def _restore_code(excerpt: str, text: str) -> str:
    """The linter replaces inline code with CODE; map an excerpt back to the
    block's own words so it can be found in the source."""
    if "CODE" not in excerpt:
        return excerpt
    pattern = r"\s+".join(re.escape(w) for w in excerpt.split()).replace("CODE", r"`[^`\n]+`")
    m = re.search(pattern, text)
    return m.group(0) if m else excerpt


_HTML_START = re.compile(
    r"^\s*<(!doctype|html|head|body|main|article|section|header|footer|aside|nav|div|p|h[1-6]|ul|ol|li|dl"
    r"|table|blockquote|figure|pre|span|a|strong|em)\b", re.IGNORECASE)
_MARKDOWN_SIGNS = re.compile(r"^(#{1,6}\s|```|~~~)", re.MULTILINE)


def looks_like_html(source: str) -> bool:
    """A whole page or a fragment (<section>, <ul>, ...). A file that opens
    with HTML but has Markdown headings or fences (a GitHub README with a
    centered logo) stays Markdown."""
    return bool(_HTML_START.match(source)) and not _MARKDOWN_SIGNS.search(source)


def proofread(source: str, audience: str = "general", tone: str = "neutral",
              profile: Profile | None = None, is_url: bool | None = None,
              terms: list[str] | None = None) -> ProofreadReport:
    """Proofread a URL or a block of text (HTML, Markdown or plain)."""
    profile = profile or resolve_profile(audience, tone)
    if is_url is None:
        is_url = bool(re.match(r"^https?://\S+$", source.strip()))
    title, notes = "", []
    if is_url:
        ctype, body = fetch(source.strip())
        if "html" in ctype or body.lstrip().startswith("<"):
            title, blocks = blocks_from_html(body)
        else:
            blocks = blocks_from_text(body)
        label = source.strip()
    else:
        if looks_like_html(source):
            title, blocks = blocks_from_html(source)
        else:
            blocks = blocks_from_text(source)
        label = "text"
    if not blocks:
        notes.append("no readable text found (the page may build its content with JavaScript)")

    suggestions: list[Suggestion] = []

    def add(**kw):
        suggestions.append(Suggestion(id=len(suggestions) + 1, **kw))

    # Build the document once, remembering where each block sits, so one
    # Harper run can be mapped back to blocks.
    parts, spans, pos = [], [], 0
    for b in blocks:
        if not b.prose:
            continue
        md = b.markdown()
        offset = len(md) - len(b.text)  # heading/bullet prefix
        spans.append((pos + offset, pos + len(md), b))
        parts.append(md)
        pos += len(md) + 2
    doc = "\n\n".join(parts)

    grammar_status = "off"
    if G.enabled() and doc:
        g = G.check(doc, extra_words=terms)
        grammar_status = "harper" if g.available else (g.error or "unavailable")
        assumed = sorted({w for w in G.auto_dictionary(doc) if w[0].isupper() or not w.endswith("s")}
                         & set(re.findall(r"[A-Za-z]+", doc)) - set(_common_words(doc)))
        if assumed:
            notes.append("treated as names/terms (not spell-checked): " + ", ".join(assumed[:40]))
        for gi in g.issues:
            owner = next((b for a, z, b in spans if a <= gi.start < z), None)
            if owner is None:
                continue
            fix = G.safe_fix(gi)
            block_start = next(a for a, z, b in spans if b is owner)
            add(block=owner.id, section=owner.section, category=gi.group,
                severity="error" if gi.group in ("spelling", "grammar") else "suggestion",
                issue=gi.message, excerpt=gi.matched,
                replacement=fix or (gi.suggestions[0] if gi.suggestions else None), safe=fix is not None,
                start=gi.start - block_start, end=gi.end - block_start)

    # Phrase- and sentence-level style problems, per block.
    for b in blocks:
        if b.kind in ("heading", "code", "table") or len(b.text.split()) < 4:
            continue
        for issue in lint(b.text, profile, grammar=False).issues:
            if issue.code in BLOCK_CODES:
                excerpt = _restore_code(_strip_ellipsis(issue.excerpts[0]), b.text) if issue.excerpts else ""
                add(block=b.id, section=b.section, category=issue.code, severity=_severity(issue),
                    issue=issue.message, excerpt=excerpt)

    # Rhythm, reading level and patterns that only show across a section.
    sections: dict[str, list[Block]] = {}
    for b in blocks:
        if b.kind not in ("heading", "code", "table"):
            sections.setdefault(b.section, []).append(b)
    for name, members in sections.items():
        text = "\n\n".join(m.markdown() for m in members)
        if len(text.split()) < 25:
            continue
        for issue in lint(text, profile, grammar=False).issues:
            if issue.code in SECTION_CODES:
                add(block=None, section=name, category=issue.code, severity=_severity(issue),
                    issue=issue.message, excerpt="; ".join(_strip_ellipsis(e) for e in issue.excerpts[:2]))

    order = {"error": 0, "warning": 1, "suggestion": 2}
    suggestions.sort(key=lambda s: (order[s.severity], s.block or 10**6))
    for i, s in enumerate(suggestions, 1):
        s.id = i

    whole = lint(doc, profile, grammar=False) if doc else None
    errors = sum(1 for s in suggestions if s.severity == "error")
    warnings_n = sum(1 for s in suggestions if s.severity == "warning")
    score = max(0, (whole.score if whole else 100) - min(30, 3 * errors + warnings_n))
    stats = {**(whole.stats if whole else {}), "blocks": len(blocks)}
    return ProofreadReport(label, title, blocks, suggestions, score, stats, grammar_status,
                           profile.audience.name, profile.tone.name, notes)
