import pytest

from humanizer import grammar as G
from humanizer import humanize, lint, resolve_profile

HAS_HARPER = G.harper_path() is not None
needs_harper = pytest.mark.skipif(not HAS_HARPER, reason="harper-cli not installed")


def gi(kind, rule, matched, suggestions, start=0):
    return G.GrammarIssue(rule, kind, start, start + len(matched), "msg", matched, suggestions)


# ---------- pure logic (no Harper needed) ----------

def test_parse_suggestion():
    assert G.parse_suggestion("Replace with: “tomorrow”") == "tomorrow"
    assert G.parse_suggestion('Replace with: "a lot"') == "a lot"
    assert G.parse_suggestion("something else") is None


def test_parse_harper_json_skips_readability():
    out = '''Note: blah
[{"file": "d.md", "lint_count": 2, "lints": [
 {"rule": "LongSentences", "kind": "Readability", "span": {"char_start": 0, "char_end": 5}, "message": "long", "suggestions": [], "matched_text": "x"},
 {"rule": "SpellCheck", "kind": "Spelling", "span": {"char_start": 6, "char_end": 13}, "message": "sp", "suggestions": ["Replace with: “tomorrow”"], "matched_text": "tomorow"}
]}]'''
    issues = G.parse_harper_json(out)
    assert [(i.rule, i.start, i.suggestions) for i in issues] == [("SpellCheck", 6, ["tomorrow"])]


def test_safe_fix_policy():
    assert G.safe_fix(gi("Spelling", "SpellCheck", "tomorow", ["tomorrow", "tomorrows"])) == "tomorrow"
    assert G.safe_fix(gi("Spelling", "SpellCheck", "recieved", ["received"])) == "received"   # transposition
    assert G.safe_fix(gi("Repetition", "RepeatedWords", "the the", ["the"])) == "the"
    # never auto-change capitalized words, acronyms, distant suggestions, split words, or grammar
    assert G.safe_fix(gi("Spelling", "SpellCheck", "Breakeven", ["Brakemen"])) is None
    assert G.safe_fix(gi("Spelling", "SpellCheck", "DTE", ["DATE"])) is None
    assert G.safe_fix(gi("Spelling", "SpellCheck", "qwzxv", ["quiz"])) is None
    assert G.safe_fix(gi("Typo", "SplitWords", "breakeven", ["break even"])) is None
    assert G.safe_fix(gi("Grammar", "TheirToTheyre", "Their", ["They're"])) is None
    assert G.safe_fix(gi("Spelling", "SpellCheck", "teh", ["the"])) is None                    # too short to trust
    assert G.safe_fix(gi("Spelling", "SpellCheck", "screener", ["screen"])) is None            # 2 edits: a real word


def test_autofix_applies_right_to_left_and_keeps_rest():
    text = "We recieved it tomorow. Their done."
    issues = [gi("Spelling", "SpellCheck", "recieved", ["received"], 3),
              gi("Spelling", "SpellCheck", "tomorow", ["tomorrow"], 15),
              gi("Grammar", "TheirToTheyre", "Their", ["They're"], 24)]
    fixed, fixes, remaining = G.autofix(text, issues)
    assert fixed == "We received it tomorrow. Their done."
    assert fixes == ["recieved → received", "tomorow → tomorrow"]
    assert [r.rule for r in remaining] == ["TheirToTheyre"]


def test_auto_dictionary_reads_a_possessive_heading():
    words = G.auto_dictionary("## The model's guidelines\n\nText.\n")
    assert "" not in words and "s" not in words
    assert "guidelines" in words


def test_auto_dictionary():
    words = G.auto_dictionary("Close At Dte uses DTE and Breakeven Band Percent.")
    assert {"DTE", "Dte", "Breakeven", "breakeven", "Band"} <= set(words)


# ---------- real Harper ----------

@needs_harper
def test_lint_reports_spelling_and_grammar(monkeypatch):
    monkeypatch.setenv("HUMANIZER_GRAMMAR", "1")
    rep = lint("Their going to the store tomorow with the the team.")
    assert {"grammar", "spelling"} <= rep.codes
    assert rep.stats["grammar_check"] == "harper"


@needs_harper
def test_domain_terms_not_flagged(monkeypatch):
    monkeypatch.setenv("HUMANIZER_GRAMMAR", "1")
    text = "When *Close At Dte* hits 21, the DTE rule closes it near *Breakeven Band Percent*."
    assert "spelling" not in lint(text, resolve_profile("technical")).codes


@needs_harper
def test_user_dictionary(monkeypatch, tmp_path):
    monkeypatch.setenv("HUMANIZER_GRAMMAR", "1")
    text = "The omlx server answers fast."
    assert "spelling" in lint(text).codes
    d = tmp_path / "dict.txt"
    d.write_text("# my terms\nomlx\n")
    monkeypatch.setenv("HUMANIZER_DICTIONARY", str(d))
    assert "spelling" not in lint(text).codes


@needs_harper
def test_typos_fixed_without_model_when_style_passes(monkeypatch):
    monkeypatch.setenv("HUMANIZER_GRAMMAR", "1")

    class NoModel:
        def rewrite(self, *a, **k):
            raise AssertionError("model should not be called")

    text = ("We shipped the export feature on Tuesday. It writes CSV and Parquet.\n\n"
            "Most teams asked for this after the March outage, when they had no way to pull their data out "
            "quickly. Now they can. The export runs in the background and emails a link when it's done, which "
            "for a typical account takes about four minutes. We recieved good feedback from the the first teams.")
    res = humanize(text, rewriter=NoModel(), verify=False)
    assert res.changed and res.passes == 0
    assert "received good feedback from the first teams" in res.text
    assert res.fixes == ["recieved → received", "the the → the"]


# ---------- false-alarm filters ----------

def test_identifier_pattern():
    found = {m.group(0) for m in G.IDENTIFIER.finditer(
        "Set notify_only, see wheel.order.placed, e.g. this, i.e. that, and call_stop_loss.")}
    assert found == {"notify_only", "wheel.order.placed", "call_stop_loss"}


def test_filter_drops_flags_in_code_names_settings_and_list_items():
    text = "- the open short put positions;\n\nUse Min Credit here. Under notify_only only the bot warns. Their done."
    def at(word, rule, kind="Grammar"):
        i = text.index(word)
        return G.GrammarIssue(rule, kind, i, i + len(word), "m", word, [])
    issues = [at("the open", "SentenceCapitalization"),          # list item continuing a sentence
              at("Min", "ExpandMinimum", "WordChoice"),          # inside a setting name
              at("only only", "RepeatedWords", "Repetition"),    # overlaps a code name
              at("Their", "TheirToTheyre")]                      # real error: kept
    assert [i.rule for i in G.filter_issues(text, issues)] == ["TheirToTheyre"]


@needs_harper
def test_real_harper_wheel_style_text_is_quiet(monkeypatch):
    monkeypatch.setenv("HUMANIZER_GRAMMAR", "1")
    text = ("The run checks:\n\n- the open short put positions on the underlying;\n- whether any order is working.\n\n"
            "Each new order must clear Min Credit, and Cooldown Hours must pass. The log line is wheel.order.placed, and "
            "under notify_only only the bot warns.")
    rep = lint(text, resolve_profile("technical"))
    assert not ({"grammar", "spelling", "word-choice"} & rep.codes), [i.instruction() for i in rep.issues]
    assert "unformatted-identifiers" in rep.codes


@needs_harper
def test_model_sizes_and_units_not_flagged(monkeypatch):
    monkeypatch.setenv("HUMANIZER_GRAMMAR", "1")
    assert not G.check("A 35B model beat the 8B model, with a 5 MB limit on each page.").issues


@needs_harper
def test_lowercase_term_at_sentence_start(monkeypatch):
    monkeypatch.setenv("HUMANIZER_GRAMMAR", "1")
    text = "The tool runs locally. humanizer checks each file in turn."
    assert any(i.rule == "SentenceCapitalization" for i in G.check(text).issues)
    assert not G.check(text, extra_words=["humanizer"]).issues
    assert not G.check("Install it with uv on any machine you use.", extra_words=["uv"]).issues


@needs_harper
def test_values_with_digits_not_spellchecked(monkeypatch):
    monkeypatch.setenv("HUMANIZER_GRAMMAR", "1")
    assert not G.check("Timeouts default to 5s, and the range fd7a:115c:a1e0::/48 is refused.").issues
