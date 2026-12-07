import pytest


@pytest.fixture(autouse=True)
def _no_grammar_by_default(monkeypatch):
    """Keep tests hermetic and fast: Harper is off unless a test turns it on."""
    monkeypatch.setenv("HUMANIZER_GRAMMAR", "0")
    monkeypatch.setenv("HUMANIZER_DICTIONARY", "/nonexistent")
