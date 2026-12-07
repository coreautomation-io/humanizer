"""humanizer: make LLM output read like a person wrote it."""

from .lint import Issue, LintReport, lint
from .pipeline import HumanizeResult, humanize
from .profiles import AUDIENCES, TONES, Profile, resolve_profile
from .llm import ChatClient
from .rewrite import LLMRewriter, OllamaRewriter
from .verify import LLMVerifier, OllamaVerifier, Verification

__all__ = [
    "AUDIENCES", "TONES", "HumanizeResult", "Issue", "LintReport",
    "ChatClient", "LLMRewriter", "LLMVerifier", "OllamaRewriter", "OllamaVerifier", "Profile", "Verification", "humanize", "lint", "resolve_profile",
]
