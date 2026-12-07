import httpx
import pytest
from fastapi.testclient import TestClient

from humanizer import grammar as G
from humanizer.proofread import blocks_from_html, blocks_from_text, proofread

needs_harper = pytest.mark.skipif(G.harper_path() is None, reason="harper-cli not installed")

PAGE = """<!doctype html><html><head><title>Acme  Tools</title><style>p{}</style></head><body>
<nav><a href="/">Home</a><a href="/x">Pricing</a></nav>
<main>
  <h1>Acme <em>helps</em> you ship</h1>
  <p>It writes <a href="/csv">CSV</a> and <b>Parquet</b>. Leverage it to delve into your data.</p>
  <a class=btn>Join the launch group</a><a class=btn>See what it does</a>
  <h2>Features</h2>
  <ul><li>Fast exports</li><li>Scheduled runs</li></ul>
  <script>var x = "not text";</script>
</main>
<footer><p>Copyright 2026</p></footer>
</body></html>"""


def test_html_extraction_prefers_main_and_skips_chrome():
    title, blocks = blocks_from_html(PAGE)
    assert title == "Acme Tools"
    texts = [b.text for b in blocks]
    assert texts == ["Acme helps you ship",
                     "It writes CSV and Parquet. Leverage it to delve into your data.",
                     "Join the launch group See what it does",
                     "Features", "Fast exports", "Scheduled runs"]
    assert [b.kind for b in blocks][:2] == ["heading", "paragraph"]
    assert blocks[4].section == "Features" and blocks[4].kind == "list-item"


def test_inline_joins_keep_punctuation():
    _, blocks = blocks_from_html("<main><p>Use the <a>link</a>. A <b>bold</b>word, <em>it</em>'s fine.</p></main>")
    assert blocks[0].text == "Use the link. A bold word, it's fine."


def test_text_blocks():
    blocks = blocks_from_text("# Title\n\nFirst line\ncontinues here.\n\n- item one\n- item two\n")
    assert [(b.kind, b.text) for b in blocks] == [
        ("heading", "Title"), ("paragraph", "First line continues here."),
        ("list-item", "item one"), ("list-item", "item two")]
    assert blocks[2].section == "Title"


def test_style_suggestions_map_to_blocks_and_prompt():
    r = proofread("# Notes\n\nShort intro here today.\n\nFurthermore, teams can leverage the annual plan to save money.\n")
    cats = {(s.block, s.category) for s in r.suggestions}
    assert (3, "ai-vocabulary") in cats
    prompt = r.model_prompt()
    assert "[block 3]" in prompt and "[block 2]" not in prompt          # only affected blocks
    assert prompt.rstrip().endswith("including only blocks you changed.")


def test_clean_text_has_empty_prompt():
    r = proofread("We shipped the export on Tuesday. It writes CSV and Parquet files for every account.")
    assert r.suggestions == [] and r.model_prompt() == ""


def test_url_fetch(monkeypatch):
    class FakeStream:
        def __init__(self, *a, **k):
            self.headers = {"content-type": "text/html; charset=utf-8"}
            self.encoding = "utf-8"
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def raise_for_status(self): pass
        def iter_bytes(self): yield PAGE.encode()

    monkeypatch.setattr(httpx, "stream", FakeStream)
    r = proofread("https://example.com/")
    assert r.title == "Acme Tools" and r.source == "https://example.com/"
    assert any(s.category == "ai-vocabulary" for s in r.suggestions)


def test_rejects_non_http_urls():
    from humanizer.proofread import fetch
    with pytest.raises(ValueError):
        fetch("file:///etc/passwd")


@needs_harper
def test_harper_issues_map_to_blocks(monkeypatch):
    monkeypatch.setenv("HUMANIZER_GRAMMAR", "1")
    r = proofread("# Notes\n\nAll good here.\n\nWe recieved alot of requests for the the export.\n")
    found = {(s.block, s.excerpt, s.replacement, s.safe) for s in r.suggestions if s.category in ("spelling", "grammar")}
    assert (3, "recieved", "received", True) in found
    assert (3, "the the", "the", True) in found
    assert any(b == 3 and e == "alot" for b, e, _, _ in found)


@needs_harper
def test_product_terms_not_flagged(monkeypatch):
    monkeypatch.setenv("HUMANIZER_GRAMMAR", "1")
    text = ("# Screener\n\nThetaPress finds candidates across your watchlists.\n\n"
            "## Bots\n\nThe bot’s rules come from your watchlists and the screener.\n")
    r = proofread(text)
    assert not [s for s in r.suggestions if s.category == "spelling"], r.suggestions
    assert any("ThetaPress" in n for n in r.notes)


def test_api_proofread_validation_and_text():
    from humanizer.api import app
    c = TestClient(app)
    assert c.post("/proofread", json={}).status_code == 422
    assert c.post("/proofread", json={"url": "https://x.io", "text": "y"}).status_code == 422
    r = c.post("/proofread", json={"text": "Furthermore, we leverage robust tools to delve into data."})
    assert r.status_code == 200
    body = r.json()
    assert body["summary"].get("ai-vocabulary") and body["model_prompt"].startswith("You are proofreading")


def test_code_tags_kept_as_code_and_not_flagged():
    _, blocks = blocks_from_html("<main><p>Set <code>notify_only</code> to warn instead of closing the position.</p></main>")
    assert blocks[0].text == "Set `notify_only` to warn instead of closing the position."
    r = proofread("<main><p>Set <code>notify_only</code> to warn instead of closing the position.</p></main>")
    assert not [s for s in r.suggestions if s.category == "unformatted-identifiers"]
    r = proofread("<main><p>Set notify_only to warn instead of closing the position.</p></main>")
    assert [s for s in r.suggestions if s.category == "unformatted-identifiers"]
