# humanizer

humanizer checks and rewrites AI-generated text so people can read it, tuned to the audience and tone you choose. It runs on your own machine with local models.

```console
$ humanize check docs/guide/01-install.md -a technical
docs/guide/01-install.md: FAIL | score 74/100 | audience: technical | 3 problem(s) to fix
1. [block 3, section "What you'll do"] ai-vocabulary: Replace overused AI vocabulary: 'robust' → use 'strong', 'reliable', or be specific
   flagged: "crew, a powerful and robust tool that seamlessly"
2. [block 5, section "Steps"] run-on: Break up sentences over 35 words.
   flagged: "First, you will need to ensure that you have Go installed on your system, because crew is"
3. [block 9, section "Check it worked"] chatbot-framing: Remove chatbot framing: 'Congratulations' → delete
   flagged: "Run `crew version`. Congratulations! You have successfully"
Fix only these problems. Keep every command, path, number and name as written.
```

## Highlights

- Finds the habits that make model output hard to read, and says exactly where they are and what to do.
- Checks need no model at all: same input, same report, in about a second.
- Rewrites never lose a number, a name, a link or a rule. Code checks every rewrite, and a second model call checks the meaning.
- Works with any local model server: Ollama, mlx, vLLM, LM Studio or llama.cpp.
- Built to be called by other programs and agents: CLI, Python library and HTTP API.

## Contents

- [Overview](#overview)
- [Features](#features)
- [Getting started](#getting-started)
- [Usage](#usage)
- [Examples](#examples)
- [Configuration](#configuration)
- [Architecture](#architecture)
- [Security](#security)
- [Contributing](#contributing)
- [Roadmap](#roadmap)
- [License](#license)
- [Acknowledgments](#acknowledgments)
- [Author](#author)

## Overview

Text from a language model is often hard to read. Sentences run the same length, the same stock words keep coming back, and rules get packed into one long sentence full of semicolons. Better prompts help a little, but the results change from one run to the next.

humanizer measures the text with fixed rules instead of asking a model whether it reads well. When the text fails, it gives the model the exact problems to fix, checks the rewrite, and keeps only a version that is better and still says the same thing. If no rewrite passes, you get your original text back.

It is meant to sit inside other tools. A program, an agent or a task runner such as [crew](https://github.com/coreautomation-io/crew) sends it text and gets back readable text or a list of fixes. It was written by rmoore2112.

## Features

- **Check:** a pass/fail gate for Markdown files, made for task runners and CI. Its output is short enough to hand straight to a model for a retry.
- **Lint:** a 0 to 100 score with specific problems: overused AI words, chatbot phrases, run-on sentences, sentences that are all the same length, and a reading level that misses the audience.
- **Rewrite (`fix`):** model rewrites guided by the lint report, with retries until the text passes.
- **Restructure:** decision logic packed into prose becomes "when this applies" followed by one list item per case.
- **Meaning check:** a second model call lists the original's rules and facts and confirms each one in the rewrite, with a quote that code checks.
- **Proofread:** a report on a web page or a document, with a ready-made prompt for a model to correct it.
- **Apply:** corrects a proofread document with your model and checks every corrected block before keeping it.
- **Spelling and grammar:** checked locally with [Harper](https://writewithharper.com). Simple typos are fixed without a model.
- **Audiences and tones:** presets such as `technical`, `executive` and `customer`, or a description in your own words.

## Getting started

### Prerequisites

- Python 3.11 or later and [uv](https://docs.astral.sh/uv/)
- For `fix` and `--apply`: a local model server, either [Ollama](https://ollama.com) or any server with an OpenAI-compatible API
- Optional: Harper for spelling and grammar (`brew install harper`)

`check`, `lint` and `proofread` need no model server.

Tested on macOS.

### Install

```bash
git clone <repository-url> humanizer
cd humanizer
uv tool install --editable .
```

This puts two commands on your PATH: `humanize` and `crew-check-humanize`. With `--editable`, changes to the source take effect without reinstalling.

### Quick start

Check a file. This needs no model:

```bash
humanize check README.md -a technical
```

To rewrite text, point humanizer at your model server, then run `fix`:

```bash
export HUMANIZER_PROVIDER=ollama
export HUMANIZER_MODEL=qwen3:latest
humanize fix draft.md -a customer -t friendly
```

## Usage

### Command line

```bash
humanize check docs/*.md -a technical          # exit 0 = pass, 1 = fix needed, 2 = missing file
humanize lint draft.md -a executive            # score only
humanize fix draft.md -a executive -t direct   # rewritten text to stdout, report to stderr
humanize fix draft.md -s my_email.txt          # imitate a sample of your own writing
humanize proofread https://example.com -a customer
humanize proofread page.md --apply -o fixed.md
humanize profiles                              # list audiences and tones
```

Add `--json` to any of these for the full result.

### Python

```python
from humanizer import humanize, lint, resolve_profile

result = humanize(llm_output, audience="technical", tone="neutral")
print(result.text, result.after.score, result.ambiguities)

report = lint(text, resolve_profile("executive"))
```

### HTTP API

```bash
humanize serve --port 8077

curl -s localhost:8077/humanize -H 'content-type: application/json' \
  -d '{"text": "Certainly! In today'\''s fast-paced landscape...", "audience": "executive", "tone": "direct"}'
```

Endpoints: `POST /humanize`, `POST /lint`, `POST /proofread`, `GET /profiles` and `GET /health`. Interactive docs are at `/docs`.

The [guide](docs/guide.md) covers every option and response format, with the details of proofread and apply.

## Examples

### Gate writing tasks in crew

crew splits big work into small tasks for a local model and decides when a task is done by running checks. Add humanizer to a recipe's checks:

```yaml
recipes:
  chapter:
    params: [file]
    edit: ["docs/guide/{file}.md"]
    check:
      - crew check doc-links {edit}
      - "crew check humanize {edit} -a technical"
```

The model writes the chapter and the check scores it. When the check fails, crew hands its output to the next attempt. In testing, a 35B model fixed a failing chapter in one retry.

### Untangle packed rules

A paragraph like this one is flagged as packed logic:

```text
The time stop. Close At Dte, 21 by default, is above 0 and the days to expiration are at or below it.
Three answers: profitable on the midpoint, close; below minus Breakeven Band Percent (10) and
underwater, defend, which means roll while Enabled (Rolling) is on and rolls are left under Max Rolls
(2; 0 means no limit), else a warning that holds under assign, else close; ...
```

`humanize fix -a technical` restructures it:

```markdown
The time stop fires when *Close At Dte* (default 21) is above 0 and days to expiration are at or below it.

- **Profitable on the midpoint:** close.
- **Below minus *Breakeven Band Percent* (default 10) and underwater:** defend. Defense means:
  1. Roll, while *Enabled (Rolling)* is on and rolls remain under *Max Rolls* (default 2; 0 means no limit).
  2. If rolling is unavailable, issue a warning that holds under assign.
  3. If that is not possible, close.
```

Phrases the model had to interpret come back in `ambiguities`, so you can confirm them.

### Proofread a published page

```bash
humanize proofread https://example.com -a customer            # report
humanize proofread https://example.com -a customer --prompt   # a prompt to hand to any model
humanize proofread https://example.com --apply -o fixed.md    # corrected Markdown
```

## Configuration

### Environment variables

| Variable | Meaning | Default |
|---|---|---|
| `HUMANIZER_PROVIDER` | `ollama`, or `openai` for any OpenAI-compatible server | `ollama` |
| `HUMANIZER_BASE_URL` | Model server URL | `http://localhost:11434` for Ollama |
| `HUMANIZER_MODEL` | Model name | `qwen3:latest` |
| `HUMANIZER_API_KEY` | Bearer token, if the server needs one | none |
| `HUMANIZER_VERIFY_*` | The same four settings for the meaning check | the main settings |
| `HUMANIZER_GRAMMAR` | `0` turns off spelling and grammar checks | on, if Harper is installed |
| `HUMANIZER_DIALECT` | English variant: `us`, `uk`, `au`, `ca` or `in` | `us` |
| `HUMANIZER_DICTIONARY` | Your own word list, one word per line | `~/.config/humanizer/dictionary.txt` |

The meaning check is the harder job, so it can use a stronger model through the `HUMANIZER_VERIFY_*` settings.

**Model size matters.** In testing, an 8B model handled ordinary text but could not reliably restructure dense rules or check them. A 35B model with about 3B active parameters handled both, in about 20 seconds per document.

### Project terms

Put product names and jargon in `humanizer-terms.txt` at the root of the repository, one per line. `humanize check` finds it from any file below that folder, so these words aren't flagged as misspellings.

### Audiences and tones

Audiences: `general`, `executive`, `technical`, `customer`, `academic` and `casual`. Tones: `neutral`, `friendly`, `formal`, `direct`, `persuasive` and `empathetic`. Each audience sets a target reading level and sentence length, and says whether lists suit it.

Free text works for either one:

```bash
humanize fix notes.md -a "hospital nurses on night shift" -t "calm and reassuring"
```

### Tuning

- Phrases to flag, each with a hint for the model, are in `src/humanizer/patterns.py`.
- Penalties and limits are in `src/humanizer/lint.py`. Any problem with a penalty of 5 or more fails the text, as does a score under 85.
- Audience presets are in `src/humanizer/profiles.py`.

## Architecture

Every rewrite goes through the same loop:

1. **Lint.** Fixed rules score the text and list its problems. No model is involved.
2. **Rewrite.** The model gets the audience, the tone, the exact problems and the names it must keep word for word.
3. **Guard.** Code rejects a rewrite that drops or changes a number, name, link or piece of code, or invents a number.
4. **Meaning check.** A second model call confirms that every rule and fact in the original is still there and that nothing new was added.
5. **Retry.** The loop repeats until the text passes or runs out of attempts. You get the best accepted version, or the original.

```
src/humanizer/
├── lint.py        # fixed rules and the 0-100 score
├── patterns.py    # phrases to flag, with hints
├── profiles.py    # audiences and tones
├── grammar.py     # Harper spelling and grammar, safe fixes
├── rewrite.py     # rewrite prompts
├── verify.py      # meaning check
├── pipeline.py    # the lint, rewrite, guard, verify loop
├── proofread.py   # page and document reports
├── apply.py       # model corrections for proofread reports
├── check.py       # pass/fail gate
├── llm.py         # Ollama and OpenAI-compatible clients
├── cli.py         # humanize command
└── api.py         # HTTP API
tests/             # offline tests with fake models
docs/guide.md      # full reference
```

## Security

- Text goes only to the model servers you configure. humanizer has no cloud service of its own.
- Pass the API key as `HUMANIZER_API_KEY` in the environment. Never commit it or write it into project files.
- Proofread fetches only `http` and `https` URLs and reads at most 5 MB per page.
- The HTTP API binds to `127.0.0.1` by default and has no login. Don't expose it beyond your machine or a network you trust.

Report a security problem to the author privately, not in a public issue.

## Contributing

1. Create a branch: `git checkout -b feature/short-name`
2. Make your change, with a test for it.
3. Run the tests: `uv run pytest`
4. Open a pull request that says what changed and why.

The tests use fake models and run offline in a few seconds. `HUMANIZER_LIVE=1 uv run pytest` also runs a dense-logic case against your configured models.

When you add a pattern to `patterns.py`, add a test with a real example, and check that the hint tells the model what to do instead.

## Roadmap

- [ ] Send short, simple text to a small model and dense text to a large one
- [ ] Split long documents into sections for small models
- [ ] Proofread a whole site, not one page at a time
- [ ] Have the meaning check catch a fallback that ends up covering the wrong cases

## License

No license has been chosen yet, so all rights are reserved by the author. Add a `LICENSE` file before sharing the project.

## Acknowledgments

- [Harper](https://writewithharper.com) for local spelling and grammar checks
- [FastAPI](https://fastapi.tiangolo.com) and [Uvicorn](https://www.uvicorn.org) for the HTTP API
- [httpx](https://www.python-httpx.org) for model and web requests
- [crew](https://github.com/coreautomation-io/crew), whose small-task approach shaped `humanize check`

## Author

rmoore2112
