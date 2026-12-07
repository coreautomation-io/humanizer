import pytest

from humanizer import grammar as G
from humanizer.apply import apply_corrections, guard
from humanizer.proofread import proofread
from humanizer.verify import Verification

needs_harper = pytest.mark.skipif(G.harper_path() is None, reason="harper-cli not installed")

DOC = ("# Pricing\n\nPlans are billed monthly.\n\n"
       "Furthermore, teams can leverage the annual plan to save 15% on the plan.\n")
FIXED = "Teams can also use the annual plan to save 15%."


class FakeClient:
    """Returns the given JSON responses in order; records prompts."""
    def __init__(self, *responses):
        self.responses = list(responses)
        self.prompts = []

    def chat_json(self, system, user, schema):
        self.prompts.append(user)
        return self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]


class FakeVerifier:
    def __init__(self, ok=True):
        self.ok = ok
        self.calls = []

    def compare(self, original, candidate):
        self.calls.append((original, candidate))
        return Verification(self.ok, [] if self.ok else ["added claim not in the original: x"], 1)


def blocks(*items):
    return {"blocks": [{"id": i, "text": t} for i, t in items]}


def test_guard():
    assert guard("Save 15% today.", "Save today.", "paragraph") == ["dropped numbers: 15%"]
    assert "added numbers" in guard("Save today.", "Save 20% today.", "paragraph")[0]
    assert "names" in guard("Use Max Rolls here.", "Use rolls here.", "paragraph")[0]
    assert "line breaks" in guard("First.", "First.\nSecond.", "paragraph")[0]
    assert "short heading" in guard("Pricing", "Pricing for every team, plan and budget we offer today", "heading")[0]
    assert "Markdown" in guard("Fast exports", "- Fast exports", "list-item")[0]
    assert guard("Plans cost $20.", "Plans cost $20 a month.", "paragraph") == []


def test_correction_accepted_and_document_rebuilt():
    report = proofread(DOC)
    client, ver = FakeClient(blocks((3, FIXED))), FakeVerifier()
    res = apply_corrections(report, client=client, verifier=ver)
    assert res.changed and res.passes == 1 and res.verified is True
    assert res.text == f"# Pricing\n\nPlans are billed monthly.\n\n{FIXED}"
    [c] = res.changes
    assert (c.id, c.status) == (3, "corrected")
    assert "[block 3]" in client.prompts[0] and "[block 2]" not in client.prompts[0]


def test_guard_rejection_retries_with_reason():
    report = proofread(DOC)
    client = FakeClient(blocks((3, "Teams can also use the annual plan to save money.")),  # dropped 15%
                        blocks((3, FIXED)))
    res = apply_corrections(report, client=client, verifier=FakeVerifier())
    assert "dropped numbers: 15%" in client.prompts[1]
    assert res.passes == 2 and res.changes[0].status == "corrected"


def test_rejected_after_max_passes_keeps_original():
    report = proofread(DOC)
    bad = blocks((3, "Teams can also use the annual plan to save money."))
    res = apply_corrections(report, client=FakeClient(bad), verifier=FakeVerifier(), max_passes=2)
    assert res.text == DOC.strip()
    assert res.changes[0].status == "rejected" and "dropped numbers" in res.changes[0].reasons[0]
    assert not res.changed and res.verified is None


def test_meaning_check_rejects():
    report = proofread(DOC)
    res = apply_corrections(report, client=FakeClient(blocks((3, FIXED))), verifier=FakeVerifier(ok=False), max_passes=1)
    assert res.changes[0].status == "rejected"
    assert "meaning changed" in res.changes[0].reasons[0]


def test_correction_that_does_not_help_is_rejected():
    report = proofread(DOC)
    same_problem = "Furthermore, teams can leverage the yearly plan to save 15% on the plan."
    res = apply_corrections(report, client=FakeClient(blocks((3, same_problem))), verifier=FakeVerifier(), max_passes=1)
    assert res.changes[0].status == "rejected"
    assert "did not reduce" in res.changes[0].reasons[0]


def test_unrequested_blocks_ignored():
    report = proofread(DOC)
    res = apply_corrections(report, client=FakeClient(blocks((3, FIXED), (2, "Plans are billed yearly."))),
                            verifier=FakeVerifier())
    assert "Plans are billed monthly." in res.text
    assert any("not asked for" in w for w in res.warnings)


def test_no_problems_means_no_model_call():
    class NoClient:
        def chat_json(self, *a):
            raise AssertionError("model should not be called")
    report = proofread("We shipped the export on Tuesday. It writes CSV and Parquet files for every account.")
    res = apply_corrections(report, client=NoClient(), verifier=FakeVerifier())
    assert not res.changed and res.passes == 0


@needs_harper
def test_safe_fixes_applied_in_code(monkeypatch):
    monkeypatch.setenv("HUMANIZER_GRAMMAR", "1")

    class NoClient:
        def chat_json(self, *a):
            raise AssertionError("model should not be called")

    report = proofread("We recieved the export request and shipped the the feature on Tuesday for every account.")
    assert all(s.safe for s in report.suggestions)
    res = apply_corrections(report, client=NoClient(), verifier=FakeVerifier())
    assert res.text == "We received the export request and shipped the feature on Tuesday for every account."
    assert res.changes[0].status == "safe-fixed"
    assert res.changes[0].safe_fixes == ["recieved → received", "the the → the"]
