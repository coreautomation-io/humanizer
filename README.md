# humanizer

Rewrites LLM output so it reads like a person wrote it, for a given audience and tone. Runs on local models (Ollama or any OpenAI-compatible server).

## How it works

1. **Lint (no AI involved).** Deterministic checks score the text from 0 to 100 and list specific problems: overused AI vocabulary, chatbot framing, "it's not X, it's Y" contrasts, too many dashes, three-item lists, sentence lengths that are all the same, reading level that misses the audience, bullet and heading overuse, passive voice, and hedging. It also catches **packed decision logic**: conditions, semicolons and else-chains crammed into one sentence. The same input always gets the same report.
2. **Rewrite.** The model gets the audience and tone profile, the exact problems found, the names it must keep word for word, and optional samples of your writing. When packed logic is found, the model is told to **restructure** instead: when the rule applies, then one list item per case, with fallbacks as numbered steps in order.
3. **Guard (no AI involved).** A rewrite is rejected and retried if it drops or alters code, a URL, a number or a multi-word name ("Put Action", "Max Rolls"), or if it **invents** a number or count. In structured text, a fallback pulled out of its case ("- Else close") is a hard fail.
4. **Meaning check.** A second model call lists the original's substantive rules and facts (when → then, with fallback chains expanded). It skips hype and filler, which a rewrite may cut. For each rule it confirms the rewrite states it, citing an exact quote that code checks against the rewrite. Every pass is compared with the original, so meaning can't drift from pass to pass.
5. **Re-lint and retry** until the text passes or `max_passes` is reached.

The best accepted version is returned, which is the original if no rewrite was accepted. Text that already passes is returned untouched. Phrases the rewriter had to guess at come back in `ambiguities`.

## Setup

```bash
uv sync
```

Models are configured with environment variables. The meaning check is the harder job and can use a stronger model; each `HUMANIZER_VERIFY_*` setting falls back to the matching `HUMANIZER_*` one.

| Variable | Meaning | Default |
|---|---|---|
| `HUMANIZER_PROVIDER` | `ollama` or `openai` (any OpenAI-compatible server: mlx, vLLM, LM Studio, llama.cpp) | `ollama` |
| `HUMANIZER_BASE_URL` | server URL | `http://localhost:11434` for Ollama |
| `HUMANIZER_MODEL` | model name | `qwen3:latest` |
| `HUMANIZER_API_KEY` | bearer token, if the server needs one | none |
| `HUMANIZER_VERIFY_PROVIDER` / `_BASE_URL` / `_MODEL` / `_API_KEY` | the same settings, for the meaning check | the main settings |

Example: a 35B model on an mlx server for everything:

```bash
export HUMANIZER_PROVIDER=openai
export HUMANIZER_BASE_URL=http://<host>:8000
export HUMANIZER_MODEL=Qwen4-35B-A3B-oQ6e-mtp
export HUMANIZER_API_KEY=...
```

**Model size matters.** In testing, an 8B model handled ordinary text well but could not reliably restructure or check dense rule text. It dropped fallbacks and passed broken rewrites. A 35B model with about 3B parameters active per word handled both, at about 20 seconds per document.

### Spelling and grammar (Harper)

Spelling and grammar are checked locally by [Harper](https://writewithharper.com). Install it with `brew install harper`. Without it, everything else still works, and reports show `grammar_check: "harper-cli not installed"`.

- **Safe fixes are applied in code, with no model call,** even when the text needs no rewrite: lowercase misspellings one letter away from the suggestion ("recieved" → "received"), and repeated words ("the the"). Capitalized words and acronyms are never changed automatically. Applied fixes are listed in `fixes`.
- **Other grammar errors** go to the rewriter as issues.
- **Your terms are protected.** Acronyms, CamelCase names, words in multi-word names, words in short headings and words used more than once are treated as correct. Add your own terms to `~/.config/humanizer/dictionary.txt` (one per line), or point `HUMANIZER_DICTIONARY` at another file.
- Settings: `HUMANIZER_GRAMMAR=0` turns the check off, `HUMANIZER_DIALECT` picks the English variant (`us`, `uk`, `au`, `ca`, `in`), and `--no-grammar` turns it off for one CLI run.

Harper has fewer grammar rules than LanguageTool. For example, it misses "The plan cost $20".

## Proofread mode

Checks published content and returns suggestions, plus a ready-made prompt that asks a model to correct the affected blocks. The checks make no model calls (Harper plus the style rules), so they're fast and give the same result every time.

```bash
humanize proofread https://example.com -a customer           # readable report
humanize proofread page.md --json                            # full report
humanize proofread https://example.com --prompt | <your model> # hand the fixes to a model
```

```bash
curl -s localhost:8077/proofread -H 'content-type: application/json' \
  -d '{"url": "https://example.com", "audience": "customer"}'      # or {"text": "..."}
```

How it works: the page is fetched (http/https only, 5 MB limit) and its readable content is extracted. It reads `<main>`/`<article>` when present and skips navigation, scripts, forms and footers. The content is split into numbered blocks (headings, paragraphs, list items). Harper runs once over the page. The style rules run per block (AI vocabulary, packed logic, run-ons) and per section (rhythm, reading level, dashes).

Each suggestion has `block`, `section`, `category`, `severity` (`error`, `warning` or `suggestion`), `excerpt`, `replacement` and `safe` (a mechanical fix that needs no judgment). `notes` lists the words treated as names or terms, so you can check those by eye. `model_prompt` includes only the affected blocks and asks for `{"blocks": [{"id", "text"}]}` back.

Pages that build their content with JavaScript yield little or no text. The report says so in `notes`.

### Applying the fixes (`--apply`)

```bash
humanize proofread https://example.com -a customer --apply -o corrected.md
humanize proofread draft.md --apply --json            # corrected text plus a per-block record of changes
curl -s localhost:8077/proofread -H 'content-type: application/json' \
  -d '{"url": "https://example.com", "apply": true}'
```

It uses the model from your `HUMANIZER_*` settings, and the meaning check uses `HUMANIZER_VERIFY_*`.

1. **Safe fixes are applied in code first** (typos, repeated words). If nothing else needs fixing, no model is called.
2. **One model call** corrects the remaining problems. It sees only the affected blocks and returns JSON.
3. **Each corrected block is checked before it's kept.** It must not lose or invent numbers, or alter names or links. It must keep its role (a heading stays short, a list item stays one item). It must add no spelling, grammar or style problems and reduce the listed ones. It must pass the meaning check, which also rejects **added claims**, such as hype replaced with a benefit the text never stated.
4. **Rejected blocks get another attempt** with the reasons (`--passes`, default 2). After that, the block keeps its original text, with safe fixes only.

The output is the corrected content as Markdown, plus `changes`: each block's status (`safe-fixed`, `corrected` or `rejected`), before and after text, and reasons. For a URL it returns the page's content. It can't write back into your site's HTML. The model fixes only problems the checks found, so errors Harper misses (like "The plan cost $20") stay unless they're listed.

## Check mode (for crew, CI and other task runners)

`humanize check` is a pass/fail gate for Markdown files. It makes no model calls and takes about a second. It exits 1 when a file needs work and prints a short, specific list of what to fix, so a model retrying the task can act on it directly.

```bash
humanize check docs/guide/*.md -a technical     # exit 0 = all pass, 1 = something to fix, 2 = missing file
humanize check ch.md --advice                   # also list the optional suggestions
humanize check ch.md --json
```

```
docs/guide/01-install.md: FAIL | score 74/100 | audience: technical | 3 problem(s) to fix
1. [block 3, section "What you'll do"] ai-vocabulary: Replace overused AI vocabulary: 'robust' → use 'strong', 'reliable', or be specific | ...
   flagged: "crew, a powerful and robust tool that seamlessly"
2. [block 5, section "Steps"] run-on: Break up sentences over 35 words.
   flagged: "First, you will need to ensure that you have Go installed on your system, because crew is"
Fix only these problems. Keep every command, path, number and name as written.
```

- **What fails:** spelling and grammar errors, any warning, and these at any severity: AI vocabulary, chatbot framing, the "not X, it's Y" template, packed decision logic and run-on sentences. Everything else is optional advice and doesn't fail the check.
- **Code is skipped.** Fenced code blocks and inline code are never checked as prose.
- **Project terms:** put product names and jargon, one per line, in `humanizer-terms.txt`. The check finds it by walking up from each file to the repository root. Add more lists with `--terms FILE`.
- **The output is capped** at 10 problems per file (`--max`), to keep retry feedback small.

### With crew

[crew](https://github.com/coreautomation-io/crew) splits big work into small tasks for a local model and decides when a task is done by running checks. Install humanizer as a tool, so crew can find it as a check plug-in:

```bash
uv tool install --editable /path/to/humanizer    # puts humanize and crew-check-humanize on PATH
```

Then add it to a recipe's checks. The model writes the chapter, the check scores it, and on a failure crew hands the check's output to the next attempt:

```yaml
vars:
  audience: technical
recipes:
  chapter:
    params: [file]
    edit: ["docs/guide/{file}.md"]
    context:
      - note: Write for {audience} readers. Short sentences, plain words, one idea per sentence.
    check:
      - grep -q '^## Steps' {edit}
      - crew check doc-links {edit}
      - "crew check humanize {edit} -a {audience}"
```

Commit `humanizer-terms.txt` to the repository, so the worker's checkout has it. A worker may only edit its task's files, so the check tells it to report an unknown term rather than "fixing" it.

The check covers how the prose reads, not whether it's correct. Keep crew's `review` task for accuracy. In testing, the 35B model fixed a failing chapter in one retry (about 3 seconds).

## Audiences and tones

## Audiences and tones

Audiences: `general`, `executive`, `technical`, `customer`, `academic`, `casual`
Tones: `neutral`, `friendly`, `formal`, `direct`, `persuasive`, `empathetic`

Free text works for either one, e.g. `-a "hospital nurses on night shift" -t "calm and reassuring"`. Run `humanize profiles` for details.

## CLI

```bash
humanize fix draft.md -a executive -t direct          # rewritten text → stdout, report → stderr
cat draft.md | humanize fix -a customer -t friendly -q
humanize fix draft.md -s my_email1.txt -s my_email2.txt   # imitate your voice
humanize fix draft.md --json                          # full result as JSON
humanize fix draft.md --no-verify                     # skip the meaning check (faster, less safe)
humanize fix draft.md --verify-model <name>           # override the meaning-check model
humanize lint draft.md -a technical                   # score only; exit code 1 if it fails
```

## HTTP API

```bash
humanize serve --port 8077
```

```bash
curl -s localhost:8077/humanize -H 'content-type: application/json' -d '{
  "text": "Certainly! In today'\''s fast-paced landscape...",
  "audience": "executive",
  "tone": "direct",
  "voice_samples": [],
  "max_passes": 3
}'
```

Response:

```json
{
  "text": "…rewritten…",
  "changed": true,
  "passes": 2,
  "before": {"score": 17, "passed": false, "issues": [...], "stats": {...}},
  "after":  {"score": 100, "passed": true, "issues": [], "stats": {...}},
  "restructured": false,
  "verified": true,
  "verification": {"equivalent": true, "rules_checked": 5, "rules": [{"when": "...", "then": "...", "supported": true, "quote": "..."}]},
  "ambiguities": ["\"a warning that holds under assign\" → hold the position with a warning if set to accept assignment"],
  "warnings": ["pass 1: dropped numbers ['2.4'], retried"]
}
```

`verified` is `true` when the meaning check passed, and `null` when no check ran (verification off, or the text came back unchanged). A rewrite that fails the check is never returned.

Request fields: `text`, `audience`, `tone`, `voice_samples`, `max_passes` (1–6), `force`, `verify` (default true), `model`.

Other endpoints: `POST /lint` (score only, no model call), `GET /profiles`, `GET /health`. Interactive docs are at `/docs`.

## Python

```python
from humanizer import humanize, lint, resolve_profile

result = humanize(llm_output, audience="technical", tone="neutral")
result.text, result.after.score, result.warnings

report = lint(text, resolve_profile("executive"))
```

To use a different backend, pass `rewriter=` any object with `rewrite(text, profile, issues, feedback) -> str`, and `verifier=` any object with `compare(original, candidate) -> Verification`.

## Tuning

- Patterns live in `src/humanizer/patterns.py`. Add phrases you're tired of seeing, each with a hint that tells the model what to do instead.
- Penalties and thresholds live in `src/humanizer/lint.py`. Any issue with a penalty of 5 or more fails the text, and so does a score under 85.
- Audience presets (reading level, sentence length, whether bullets are allowed) live in `src/humanizer/profiles.py`.

## Tests

```bash
uv run pytest                      # offline: fake models
HUMANIZER_LIVE=1 uv run pytest     # also runs the dense-logic case against your configured models
```
