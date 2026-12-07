"""HTTP API.

Run:  humanize serve   (or: uvicorn humanizer.api:app)
"""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from .lint import lint
from .pipeline import humanize
from .profiles import AUDIENCES, TONES, resolve_profile
from .llm import ChatClient
from .rewrite import LLMRewriter
from .verify import LLMVerifier

app = FastAPI(
    title="humanizer",
    version="0.1.0",
    description="Rewrite LLM output so it reads like a person wrote it, for a given audience and tone.",
)


class HumanizeRequest(BaseModel):
    text: str = Field(..., min_length=1, description="Text to rewrite (Markdown OK).")
    audience: str = Field("general", description=f"Preset ({', '.join(AUDIENCES)}) or free-text description.")
    tone: str = Field("neutral", description=f"Preset ({', '.join(TONES)}) or free-text description.")
    voice_samples: list[str] = Field(default_factory=list, description="Optional writing samples to imitate.")
    max_passes: int = Field(3, ge=1, le=6)
    force: bool = Field(False, description="Rewrite even if the text already passes lint.")
    verify: bool = Field(True, description="Run a second model call to confirm the rewrite keeps the original's rules and facts.")
    model: str | None = Field(None, description="Override the rewrite model (default from HUMANIZER_MODEL).")


class ProofreadRequest(BaseModel):
    url: str | None = Field(None, description="Page to fetch and proofread (http/https).")
    text: str | None = Field(None, description="Text to proofread instead of a URL: HTML, Markdown or plain.")
    audience: str = "general"
    tone: str = "neutral"
    apply: bool = Field(False, description="Correct the text with the configured model; every correction is checked.")
    verify: bool = Field(True, description="With apply: run the meaning check on each correction.")
    max_passes: int = Field(2, ge=1, le=4, description="With apply: attempts per block.")


class LintRequest(BaseModel):
    text: str = Field(..., min_length=1)
    audience: str = "general"
    tone: str = "neutral"


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "rewriter": ChatClient.from_env().describe(),
            "verifier": ChatClient.from_env("VERIFY").describe()}


@app.get("/profiles")
def profiles() -> dict:
    return {
        "audiences": {k: {"description": a.description, "grade": [a.grade_min, a.grade_max],
                          "guidance": a.guidance} for k, a in AUDIENCES.items()},
        "tones": {k: t.guidance for k, t in TONES.items()},
    }


@app.post("/lint")
def lint_endpoint(req: LintRequest) -> dict:
    return lint(req.text, resolve_profile(req.audience, req.tone)).to_dict()


@app.post("/proofread")
def proofread_endpoint(req: ProofreadRequest) -> dict:
    """Check published content and return suggestions plus a ready-made prompt
    (`model_prompt`) that asks a model to correct the affected blocks."""
    from .proofread import proofread
    if bool(req.url) == bool(req.text):
        raise HTTPException(status_code=422, detail="give exactly one of 'url' or 'text'")
    try:
        report = proofread(req.url or req.text, req.audience, req.tone, is_url=bool(req.url))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except RuntimeError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
    if not req.apply:
        return report.to_dict()
    from .apply import apply_corrections
    try:
        result = apply_corrections(report, verify=req.verify, max_passes=req.max_passes)
    except RuntimeError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
    return {**result.to_dict(), "report": report.to_dict()}


@app.post("/humanize")
def humanize_endpoint(req: HumanizeRequest) -> dict:
    rewriter, verifier = LLMRewriter(model=req.model), LLMVerifier()
    try:
        result = humanize(
            req.text, req.audience, req.tone, req.voice_samples,
            max_passes=req.max_passes, rewriter=rewriter, verifier=verifier,
            verify=req.verify, force=req.force,
        )
    except RuntimeError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
    return result.to_dict()
