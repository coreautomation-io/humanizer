from pathlib import Path

from humanizer.check import check_file, check_text, find_terms_file, is_blocking
from humanizer.cli import main
from humanizer.proofread import Suggestion, blocks_from_text

GOOD = """# Install crew

## What you'll do

You'll build crew from source and put it on your PATH. Then you'll check that it runs.

## Steps

1. Install Go 1.23 or later and git.
2. Build it:

```sh
cd crew && go build -o ~/bin/crew ./cmd/crew   # leverage the robust toolchain seamlessly
```

## Check it worked

Run `crew version`. It prints the version and the commit it was built from.
"""

AI = """# Install crew

## What you'll do

In this chapter, we will embark on installing crew, a powerful and robust tool that seamlessly empowers you.

## Check it worked

Run `crew version`. Congratulations! You are now ready to unlock its full potential.
"""


def test_good_chapter_passes_and_code_is_not_checked():
    r = check_text(GOOD, audience="technical")
    assert r.passed, r.format()


def test_ai_chapter_fails_with_actionable_output():
    r = check_text(AI, path="ch.md", audience="technical")
    assert not r.passed
    cats = {s.category for s in r.blocking}
    assert {"ai-vocabulary", "chatbot-framing"} <= cats
    out = r.format()
    assert out.startswith("ch.md: FAIL") and 'section "What you\'ll do"' in out
    assert "Keep every command" in out
    assert "Run `crew version`. Congratulations!" in out      # excerpt shows the real text, not a placeholder


def test_blocking_rules():
    s = lambda cat, sev: Suggestion(1, 1, "", cat, sev, "x")
    assert is_blocking(s("spelling", "error"))
    assert is_blocking(s("monotone-rhythm", "warning"))
    assert is_blocking(s("ai-vocabulary", "suggestion"))
    assert is_blocking(s("run-on", "suggestion"))
    assert not is_blocking(s("rule-of-three", "suggestion"))
    assert not is_blocking(s("word-choice", "suggestion"))


def test_output_capped():
    r = check_text(AI, audience="technical")
    assert "more; fix these first" in r.format(max_items=1)


def test_markdown_blocks_keep_code_and_list_markers():
    blocks = blocks_from_text(GOOD)
    code = [b for b in blocks if b.kind == "code"]
    assert len(code) == 1 and code[0].markdown().startswith("```sh") and code[0].markdown().endswith("```")
    steps = [b for b in blocks if b.kind == "list-item"]
    assert steps[0].markdown().startswith("1. ") and steps[1].markdown().startswith("2. ")


def test_terms_file_found_by_walking_up(tmp_path: Path):
    (tmp_path / ".git").mkdir()
    (tmp_path / "humanizer-terms.txt").write_text("# terms\nZorblax\n")
    sub = tmp_path / "docs" / "guide"
    sub.mkdir(parents=True)
    f = sub / "ch.md"
    f.write_text("Zorblax runs every task in a fresh session.")
    assert find_terms_file(f) == tmp_path / "humanizer-terms.txt"
    assert check_file(str(f)).terms_file == str(tmp_path / "humanizer-terms.txt")


def test_terms_search_stops_at_repo_root(tmp_path: Path):
    (tmp_path / "humanizer-terms.txt").write_text("x\n")
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    assert find_terms_file(repo / "a.md") is None


def test_cli_exit_codes(tmp_path: Path, capsys):
    good, bad = tmp_path / "good.md", tmp_path / "bad.md"
    good.write_text(GOOD)
    bad.write_text(AI)
    assert main(["check", str(good), "-a", "technical"]) == 0
    assert main(["check", str(good), str(bad), "-a", "technical"]) == 1
    assert main(["check", str(tmp_path / "missing.md")]) == 2
    out = capsys.readouterr().out
    assert "good.md: PASS" in out and "bad.md: FAIL" in out


def test_tables_kept_and_not_checked():
    md = "## Settings\n\n| Variable | Meaning |\n|---|---|\n| `X` | leverage the robust mlx vLLM thing, seamlessly |\n\nAfter the table."
    blocks = blocks_from_text(md)
    assert [b.kind for b in blocks] == ["heading", "table", "paragraph"]
    assert blocks[1].markdown() == "| Variable | Meaning |\n|---|---|\n| `X` | leverage the robust mlx vLLM thing, seamlessly |"
    assert check_text(md, audience="technical").passed


def test_wrapped_list_items_join_their_continuation_lines():
    md = ("## Steps\n\n1. Create a worktree of the repository and\n   start the worker inside it.\n"
          "2. Run the checks,\nthen read the report.\n\nA paragraph after a blank line.")
    blocks = blocks_from_text(md)
    assert [(b.kind, b.text) for b in blocks[1:]] == [
        ("list-item", "Create a worktree of the repository and start the worker inside it."),
        ("list-item", "Run the checks, then read the report."),
        ("paragraph", "A paragraph after a blank line.")]


FRAGMENT = """<section id="install">
  <h2>Install</h2>
  <p>Build crew from source and put it on your PATH. Then check that it runs.</p>
  <ul>
    <li>Install Go and git.</li>
    <li>Run <code>go build ./cmd/crew</code>.</li>
  </ul>
</section>"""


def test_html_fragment_is_parsed_as_html():
    from humanizer.proofread import looks_like_html, proofread
    assert looks_like_html(FRAGMENT)
    r = proofread(FRAGMENT, is_url=False)
    assert [(b.kind, b.text) for b in r.blocks] == [
        ("heading", "Install"),
        ("paragraph", "Build crew from source and put it on your PATH. Then check that it runs."),
        ("list-item", "Install Go and git."),
        ("list-item", "Run `go build ./cmd/crew`.")]


def test_markdown_opening_with_html_stays_markdown():
    from humanizer.proofread import looks_like_html
    readme = '<p align="center"><img src="logo.png"></p>\n\n# Tool\n\nSome text.'
    assert not looks_like_html(readme)
