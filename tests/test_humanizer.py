import os

import pytest
from fastapi.testclient import TestClient

from humanizer import humanize, lint, resolve_profile
from humanizer.pipeline import added_numbers, missing_numbers, missing_terms, protect, restore
from humanizer.rewrite import build_user_prompt, clean_output, split_assumptions
from humanizer.verify import Rule, Verification, evaluate, quote_in

AI_TEXT = """Certainly! In today's fast-paced digital landscape, it's important to note that leveraging robust tools is crucial.
Our platform seamlessly empowers teams to unlock their full potential — and it's not just a tool, it's a game-changer.
Furthermore, it fosters collaboration, innovation, and growth. Moreover, it streamlines workflows, processes, and outcomes.
Additionally, it is a testament to our meticulous approach — one that resonates with users. I hope this helps!"""

HUMAN_TEXT = """We shipped the new export feature on Tuesday. It writes CSV and Parquet.

Most teams asked for this after the March outage, when they had no way to pull their data out quickly. Now they can. The export runs in the background and emails a link when it's done, which for a typical account takes about four minutes.

Two things are still missing. Scheduled exports land next sprint, and we haven't decided on retention for the generated files yet."""

# A realistic rewrite of AI_TEXT: same claims, no invented numbers.
AI_REWRITE = """Our platform helps teams work together and get more done.

People who use it notice how carefully it was built. It cuts the busywork out of their day, so they spend their time on the work that matters. Most teams see the difference within their first week."""


def codes(report):
    return {i.code for i in report.issues}


# ---------- lint ----------

def test_ai_text_scores_low_and_flags_expected_patterns():
    rep = lint(AI_TEXT)
    assert rep.score < 40
    assert not rep.passed
    assert {"chatbot-framing", "ai-vocabulary", "contrast-template", "dash-overuse"} <= codes(rep)


def test_human_text_passes():
    rep = lint(HUMAN_TEXT)
    assert rep.passed, [i.instruction() for i in rep.issues]
    assert rep.score >= 85


def test_lint_is_deterministic():
    assert lint(AI_TEXT).to_dict() == lint(AI_TEXT).to_dict()


def test_code_blocks_are_ignored():
    text = HUMAN_TEXT + "\n\n```python\n# leverage robust seamless synergy\nx = 1\n```\n"
    assert "ai-vocabulary" not in codes(lint(text))


def test_bullets_flagged_for_academic_audience():
    text = "Results were mixed.\n\n- Group A improved by 12%.\n- Group B did not change.\n"
    assert "bullets-not-allowed" in codes(lint(text, resolve_profile("academic")))
    assert "bullets-not-allowed" not in codes(lint(text, resolve_profile("technical")))


def test_contrast_template_variants_and_curly_quotes():
    for t in ["The move wasn\u2019t just a technical upgrade \u2014 it was a strategic shift.",
              "This isn't about speed, it's about trust.",
              "We offer not only speed but also trust.",
              "The migration wasn\u2019t just a technical upgrade. It was a strategic transformation."]:
        assert "contrast-template" in codes(lint(t)), t


def test_style_leakage_flagged():
    for t in ["Costs fell 23%. No fluff. Just results.", "That's the bottom line."]:
        assert "chatbot-framing" in codes(lint(t)), t


COLON_LIST = ("Each suggestion opens to its full case: the payoff, why it ranks where it does, "
              "how it fits your limits, and what could go wrong.")


def test_effective_length_of_colon_list():
    from humanizer.lint import effective_length
    assert effective_length(COLON_LIST) == 7 + 6          # lead-in + longest item
    # a colon followed by long clauses is not a scannable list
    long_clause = ("Note: the export runs in the background and emails a link when it finishes, "
                   "which for a typical account takes about four minutes to complete.")
    assert effective_length(long_clause) == len(long_clause.split())


def test_dense_logic_never_counts_as_a_list():
    from humanizer.lint import effective_length, words
    dense = [x for x in DTE_TEXT.split(". ") if x.startswith("Three answers")][0]
    assert effective_length(dense) == len(words(dense))
    assert {"long-sentences", "run-on", "dense-logic"} <= codes(lint(DTE_TEXT, resolve_profile("technical")))


def test_single_sentence_section_not_flagged_for_average():
    assert "long-sentences" not in codes(lint(COLON_LIST, resolve_profile("customer")))
    one_long = ("The platform keeps its database and your broker sign-in on the machine you run it on "
                "rather than on our servers, and paper accounts work the same way.")
    assert "long-sentences" not in codes(lint(one_long, resolve_profile("customer")))


def test_long_sentences_still_flagged_with_enough_sentences():
    s = ("The export runs in the background for every account and sends an email with a download link "
         "when the file is ready for you. ")
    assert "long-sentences" in codes(lint(s * 3, resolve_profile("customer")))


def test_colon_list_run_on_exempt_but_real_run_on_flagged():
    big_list = ("You can filter by: price, volume, open interest, implied volatility, delta, days to expiration, "
                "sector, earnings date, dividend date, spread width, and liquidity score.")
    assert "run-on" not in codes(lint(big_list))
    real = ("The export runs in the background and sends an email with a link when it finishes, which for a "
            "typical account takes about four minutes, although very large accounts with many years of history "
            "can take longer than that.")
    assert "run-on" in codes(lint(real))


def test_monotone_rhythm():
    text = " ".join(["The team reviewed the quarterly numbers in detail today."] * 8)
    assert "monotone-rhythm" in codes(lint(text))


def test_custom_audience_and_tone_accepted():
    p = resolve_profile("hospital nurses on night shift", "calm and reassuring")
    assert p.audience.name == "custom"
    assert "night shift" in p.describe()
    assert "reassuring" in p.describe()


# ---------- guards ----------

def test_protect_restore_roundtrip():
    text = "See https://example.com/a?b=1 and run `make test`.\n```\ncode\n```"
    masked, kept = protect(text)
    assert "https://" not in masked and "`" not in masked
    restored, missing = restore(masked, kept)
    assert restored == text and missing == []


def test_missing_numbers():
    assert missing_numbers("Revenue rose 12% to $4,500 in 2025.", "Revenue rose 12% to $4500.") == ["2025"]


def test_added_numbers():
    assert added_numbers("Three answers: a, b, c.", "Four outcomes:\n1. a\n2. b\n3. c") == ["4"]
    assert added_numbers("Max Rolls (2; 0 means no limit).", "*Max Rolls* (default 2; 0 means no limit)") == []
    assert added_numbers("It takes 3 steps.", "It takes three steps.") == []
    assert added_numbers("Pick the one you like.", "Pick one.") == []


def test_missing_terms():
    orig = "Put Action does not decide here. Rolls are left under Max Rolls (2)."
    assert missing_terms(orig, "*Action* has no effect. *Max Rolls* (default 2).") == ["Put Action"]
    assert missing_terms(orig, "*Put Action* has no effect. **Max Rolls** caps it.") == []
    # bold labels and headings are not names that must survive
    assert missing_terms("- **Cost Savings:** we cut costs 23%.\n## Next Steps", "Costs fell 23%.") == []


def test_names_sent_to_rewriter_up_front():
    res, rw = run(DTE_TEXT, DTE_GOOD, audience="technical")
    keep = [i for i in rw.calls[0]["issues"] if i.code == "keep-names"]
    assert keep and '"Put Action"' in keep[0].message and '"Max Rolls"' in keep[0].message


def test_altered_name_rejected():
    dropped_put = DTE_GOOD.replace("*Put Action*", "*Action*")
    res, rw = run(DTE_TEXT, dropped_put, DTE_GOOD, audience="technical")
    assert '"Put Action"' in rw.calls[1]["feedback"]
    assert res.text == DTE_GOOD


def test_orphan_fallback_flagged():
    flat = "- **Underwater:** roll.\n- **Else a warning:** warn.\n- **Else close:** close."
    nested = "- **Underwater:** defend.\n  1. Roll.\n  2. Otherwise, warn.\n  3. Otherwise, close."
    assert "orphan-fallback" in codes(lint(flat, structured=True))
    assert "orphan-fallback" not in codes(lint(nested, structured=True))


def test_assumption_template_echo_dropped():
    raw = 'Text.\n===ASSUMPTIONS===\n- "exact phrase from the draft" -> how you interpreted it\n- "x" -> y'
    assert split_assumptions(raw)[1] == ['"x" → y']


def test_clean_output_strips_think_and_preamble():
    raw = "<think>hmm</think>\nHere is the rewritten text:\nHello there."
    assert clean_output(raw) == "Hello there."


def test_prompt_includes_issues_and_samples():
    p = resolve_profile("executive", "direct", ["I write short. Very short."])
    rep = lint(AI_TEXT, p)
    prompt = build_user_prompt(AI_TEXT, p, rep.issues)
    assert "Problems found" in prompt and "chatbot-framing" in prompt
    assert "Very short." in prompt


# ---------- pipeline with fake rewriters ----------

class FixedRewriter:
    def __init__(self, *outputs):
        self.outputs = list(outputs)
        self.calls = []

    def rewrite(self, text, profile, issues, feedback=""):
        self.calls.append({"text": text, "feedback": feedback, "issues": issues})
        return self.outputs.pop(0) if len(self.outputs) > 1 else self.outputs[0]


class FakeVerifier:
    """Returns the given verdicts in order (True = equivalent)."""
    def __init__(self, *verdicts):
        self.verdicts = list(verdicts)
        self.calls = []

    def compare(self, original, candidate):
        self.calls.append((original, candidate))
        ok = self.verdicts.pop(0) if len(self.verdicts) > 1 else self.verdicts[0]
        return Verification(ok, [] if ok else ["defend: now attached to the wrong condition"], 5)


def run(text, *outputs, **kw):
    kw.setdefault("verify", False)
    rw = FixedRewriter(*outputs)
    return humanize(text, rewriter=rw, **kw), rw


def test_passing_text_is_not_rewritten():
    res, rw = run(HUMAN_TEXT, "should not be used")
    assert res.text == HUMAN_TEXT and not res.changed and rw.calls == []


def test_good_rewrite_is_accepted_and_stops_early():
    res, rw = run(AI_TEXT, AI_REWRITE, max_passes=3)
    assert res.changed and res.text == AI_REWRITE
    assert res.after.score > res.before.score
    assert len(rw.calls) == 1
    assert res.verified is None  # verification off


def test_worse_rewrite_returns_original():
    worse = AI_TEXT + " Let's dive in! Great question! Feel free to reach out."
    res, _ = run(AI_TEXT, worse, max_passes=2)
    assert res.text == AI_TEXT and not res.changed
    assert any("returning original" in w for w in res.warnings)


def test_dropped_numbers_trigger_retry_with_feedback():
    original = AI_TEXT + " Adoption grew 37% in 2025."
    good = AI_REWRITE + " Adoption grew 37% in 2025."
    res, rw = run(original, AI_REWRITE, good, max_passes=3)
    assert "37%" in rw.calls[1]["feedback"]
    assert res.text == good


def test_lost_placeholder_rejected():
    original = AI_TEXT + " Docs: https://example.com/docs"
    res, rw = run(original, AI_REWRITE, AI_REWRITE + " Docs: [[KEEP_0]]", max_passes=3)
    assert "[[KEEP_0]]" in rw.calls[1]["feedback"]
    assert res.text.endswith("https://example.com/docs")


# ---------- meaning check and assumptions ----------

def test_meaning_change_rejected_then_retried_from_original():
    v = FakeVerifier(False, True)
    res, rw = run(AI_TEXT, AI_REWRITE, verify=True, verifier=v, max_passes=3)
    assert len(v.calls) == 2
    assert all(orig == AI_TEXT for orig, _ in v.calls)          # always compared with the original
    assert "wrong condition" in rw.calls[1]["feedback"]
    assert rw.calls[1]["text"] == AI_TEXT                        # retried from the original draft
    assert res.changed and res.verified is True


def test_never_verified_returns_original():
    res, _ = run(AI_TEXT, AI_REWRITE, verify=True, verifier=FakeVerifier(False), max_passes=2)
    assert res.text == AI_TEXT and not res.changed
    assert any("meaning changed" in w and "wrong condition" in w for w in res.warnings)


def test_assumptions_split_and_reported():
    raw = AI_REWRITE + '\n\n===ASSUMPTIONS===\n- "holds under assign" -> hold and warn when set to accept assignment\n'
    res, _ = run(AI_TEXT, raw)
    assert "===ASSUMPTIONS===" not in res.text
    assert res.ambiguities == ['"holds under assign" → hold and warn when set to accept assignment']


def test_assumptions_none():
    assert split_assumptions("Text.\n===ASSUMPTIONS===\nnone") == ("Text.", [])
    assert split_assumptions("Text without marker.") == ("Text without marker.", [])


def test_quote_in_normalizes_markdown_quotes_and_ellipses():
    text = "- **Underwater:** defend it.\n  1. Roll, if *Rolling* is enabled\u2026"
    assert quote_in("Underwater: defend it", text)
    assert quote_in("underwater: defend it ... roll, if rolling is enabled", text)
    assert not quote_in("Underwater: close it", text)
    assert not quote_in("", text)


def test_evaluate_rejects_unsupported_and_fabricated_quotes():
    rules = [Rule(1, "profitable", "close"), Rule(2, "underwater and no rolls left", "warn"), Rule(3, "x", "y")]
    cand = "Profitable: close it. Underwater: roll."
    v = evaluate(rules, [
        {"id": 1, "supported": True, "quote": "Profitable: close it", "reason": ""},
        {"id": 2, "supported": True, "quote": "Underwater: warn", "reason": ""},   # fabricated quote
    ], cand)                                                                       # rule 3 never checked
    assert not v.equivalent and v.rules_checked == 3
    assert [c.supported for c in v.checks] == [True, False, False]
    assert "quote is not in the rewrite" in v.checks[1].reason
    assert v.checks[2].reason == "not checked"
    assert evaluate([], [], cand).equivalent is False  # nothing checked = not trusted


def test_evaluate_added_claims_must_be_grounded():
    rules = [Rule(1, "always", "costs fell 23%")]
    cand = "Costs fell 23%. Customers love it."
    ok = [{"id": 1, "supported": True, "quote": "Costs fell 23%", "reason": ""}]
    v = evaluate(rules, ok, cand, [{"claim": "customers love it", "quote": "Customers love it"}])
    assert not v.equivalent and "added claim" in v.differences[0]
    v = evaluate(rules, ok, cand, [{"claim": "made up", "quote": "not in the text at all"}])  # ungrounded: ignored
    assert v.equivalent


# ---------- dense decision logic (the "time stop" paragraph) ----------

DTE_TEXT = (
    "Close At Dte, 21 by default, is above 0 and the days to expiration are at or below it. "
    "Three answers: profitable on the midpoint, close; below minus Breakeven Band Percent (10) and underwater, "
    "defend, which means roll while Enabled (Rolling) is on and rolls are left under Max Rolls (2; 0 means no limit), "
    "else a warning that holds under assign, else close; between the stop\u2019s loss and minus the band, near breakeven, "
    "close, or a warning that holds under assign. Put Action does not decide here: the time stop rolls on the rolling "
    "switch and the roll budget alone."
)

DTE_GOOD = """The time stop applies when *Close At DTE* is above 0 (default 21) and the position has that many days or fewer left to expiration.

- **Profitable at the midpoint:** close the position.
- **Near breakeven** (loss smaller than *Breakeven Band Percent*, default 10): close it, or hold it with a warning if it is set to assign.
- **Underwater** (loss beyond the band): defend it.
  1. Roll, if *Rolling* is enabled and rolls remain under *Max Rolls* (default 2; 0 means no limit).
  2. Otherwise hold with a warning, if it is set to assign.
  3. Otherwise close.

*Put Action* has no effect here. The time stop decides whether to roll from the Rolling switch and the roll budget alone."""

# What the tool produced before this change: sentences split, logic broken.
DTE_BAD_SPLIT = ("Close at DTE, 21 by default, is above 0, with days to expiration at or below it. Three outcomes: "
                 "profitable on the midpoint, close; below minus Breakeven Band Percent (10), and underwater. Defend means "
                 "roll while Enabled (Rolling) is on and rolls are left under Max Rolls (2; 0 means no limit). Else, a warning "
                 "holds under assign, else close. Between the stop's loss and minus the band, near breakeven, close, or a "
                 "warning holds under assign. Put Action doesn't decide here. The time stop rolls on the rolling switch and "
                 "the roll budget alone.")


def test_dense_logic_is_a_hard_fail():
    rep = lint(DTE_TEXT, resolve_profile("technical"))
    assert {"dense-logic", "inline-settings"} <= codes(rep)
    assert not rep.passed


def test_bad_split_still_flagged():
    assert "dense-logic" in codes(lint(DTE_BAD_SPLIT, resolve_profile("technical")))


def test_structured_rewrite_passes_in_structured_mode():
    rep = lint(DTE_GOOD, resolve_profile("academic"), structured=True)  # even where bullets are normally banned
    assert rep.passed, [i.instruction() for i in rep.issues]


def test_restructure_instructions_sent_for_dense_logic():
    p = resolve_profile("technical")
    prompt = build_user_prompt(DTE_TEXT, p, lint(DTE_TEXT, p).issues)
    assert "Restructure required" in prompt and "numbered sub-list" in prompt
    assert "Restructure required" not in build_user_prompt(AI_TEXT, p, lint(AI_TEXT, p).issues)


def test_pipeline_restructures_dense_logic():
    v = FakeVerifier(False, True)
    res, rw = run(DTE_TEXT, DTE_BAD_SPLIT, DTE_GOOD, audience="technical", verify=True, verifier=v)
    assert res.text == DTE_GOOD and res.restructured and res.verified is True
    assert res.after.passed


def fallback_order_ok(text: str) -> bool:
    """In the underwater case: roll, then warning, then close."""
    t = text.lower()
    i = t.find("max rolls")
    w = t.find("warn", i)
    c = t.find("close", w)
    return -1 < i < w < c


def test_fallback_order_helper():
    assert fallback_order_ok(DTE_GOOD)


@pytest.mark.skipif(not os.environ.get("HUMANIZER_LIVE"), reason="set HUMANIZER_LIVE=1 to run against Ollama")
def test_live_dte_rewrite():
    res = humanize(DTE_TEXT, audience="technical", tone="neutral", max_passes=4)
    print("\n" + res.text, res.ambiguities, res.warnings, sep="\n")
    if res.changed:
        assert res.verified is True
        assert "dense-logic" not in res.after.codes
        assert fallback_order_ok(res.text)
        for value in ("21", "10", "2", "0"):
            assert value in res.text


# ---------- API ----------

def test_api_lint_and_profiles():
    from humanizer.api import app
    c = TestClient(app)
    assert "executive" in c.get("/profiles").json()["audiences"]
    r = c.post("/lint", json={"text": AI_TEXT, "audience": "executive"})
    assert r.status_code == 200 and r.json()["passed"] is False


def test_tail_of_longer_list_is_not_a_triplet():
    from humanizer.lint import lint as _lint
    text = ("Audiences are general, executive, technical, customer, academic and casual. "
            "Tones are neutral, friendly, formal, direct, persuasive and empathetic. "
            "Pick one of each for every run you make with the tool today.")
    assert "rule-of-three" not in _lint(text).codes
