"""Command line.

  humanize fix  [FILE|-] [-a AUDIENCE] [-t TONE] [--json] [-o OUT]
  humanize lint [FILE|-] [-a AUDIENCE] [--json]
  humanize check FILE... [-a AUDIENCE] [--terms FILE]   (exit 1 if a file needs work)
  humanize profiles
  humanize serve [--host H] [--port P]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .lint import lint
from .pipeline import humanize
from .profiles import AUDIENCES, TONES, resolve_profile
from .rewrite import LLMRewriter
from .verify import LLMVerifier


def _read(src: str) -> str:
    return sys.stdin.read() if src == "-" else Path(src).read_text()


def _samples(paths: list[str] | None) -> list[str]:
    return [Path(p).read_text() for p in (paths or [])]


def _print_report(label: str, rep, out=sys.stderr) -> None:
    s = rep.stats
    print(f"{label}: score {rep.score}/100 ({'pass' if rep.passed else 'needs work'}) | "
          f"{s['words']} words, grade {s['reading_grade']}, avg sentence {s['avg_sentence_len']}, "
          f"variation {s['sentence_len_variation']}", file=out)
    for i in rep.issues:
        print(f"  -{i.penalty:>2}  {i.instruction()}", file=out)


def _proofread(args) -> int:
    from .proofread import proofread
    src = args.source
    is_url = src.startswith(("http://", "https://"))
    try:
        report = proofread(src if is_url else _read(src), args.audience, args.tone, is_url=is_url)
    except (RuntimeError, ValueError) as e:
        print(f"humanize: {e}", file=sys.stderr)
        return 3
    if args.apply:
        return _apply(report, args)
    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    elif args.prompt:
        print(report.model_prompt() or "No problems found.")
    else:
        s = report.stats
        print(f"{report.source}" + (f" — {report.title}" if report.title else ""))
        print(f"score {report.score}/100 | {s.get('blocks', 0)} blocks, {s.get('words', 0)} words | "
              f"spelling/grammar: {report.grammar_check}")
        for n in report.notes:
            print(f"note: {n}")
        if not report.suggestions:
            print("No problems found.")
        blocks = {b.id: b for b in report.blocks}
        for sg in report.suggestions:
            where = f"block {sg.block}" if sg.block else f"section '{sg.section or 'top'}'"
            fix = f" → {sg.replacement!r}" + (" (safe)" if sg.safe else "") if sg.replacement else ""
            ex = f' "{sg.excerpt}"' if sg.excerpt else ""
            print(f"\n{sg.id:>3}. [{sg.severity}] {sg.category} — {where}{ex}{fix}\n     {sg.issue}")
            if sg.block and sg.block in blocks:
                text = blocks[sg.block].text
                print(f"     in: {text[:140]}{'…' if len(text) > 140 else ''}")
    return 0 if not any(s.severity == "error" for s in report.suggestions) else 1


def _apply(report, args) -> int:
    from .apply import apply_corrections
    try:
        result = apply_corrections(report, verify=not args.no_verify, max_passes=args.passes)
    except RuntimeError as e:
        print(f"humanize: {e}", file=sys.stderr)
        return 3
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
        return 0
    if args.output:
        Path(args.output).write_text(result.text + "\n")
    else:
        print(result.text)
    err = sys.stderr
    check = {True: "passed", None: "not run", False: "failed"}[result.verified]
    print(f"\nscore {result.before.score} → {result.after.score} | passes: {result.passes} | meaning check: {check}", file=err)
    for c in result.changes:
        print(f"\nblock {c.id} ({c.kind}): {c.status}", file=err)
        for f in c.safe_fixes:
            print(f"  fixed: {f}", file=err)
        if c.status == "corrected":
            print(f"  before: {c.before}\n  after:  {c.after}", file=err)
        for r in c.reasons:
            print(f"  reason: {r}", file=err)
    if result.after.suggestions:
        print(f"\nstill open: {len(result.after.suggestions)} suggestion(s); run proofread on the output to see them", file=err)
    for w in result.warnings:
        print(f"warning: {w}", file=err)
    return 0


def _check(args) -> int:
    from .check import check_file
    results, missing = [], []
    for f in args.files:
        if not Path(f).is_file():
            missing.append(f)
            continue
        results.append(check_file(f, args.audience, args.tone, args.terms))
    for f in missing:
        print(f"humanize check: no such file: {f}", file=sys.stderr)
    if args.json:
        print(json.dumps([r.to_dict() for r in results], indent=2))
    else:
        for r in results:
            print(r.format(args.max))
            if args.advice and r.advice:
                print("Optional:")
                for s in r.advice[: args.max]:
                    where = f"block {s.block}" if s.block else f'section "{s.section}"'
                    print(f"  - [{where}] {s.category}: {s.issue}" + (f' ("{s.excerpt}")' if s.excerpt else ""))
    if missing:
        return 2
    return 0 if all(r.passed for r in results) else 1


def crew_check() -> int:
    """Entry point for `crew-check-humanize`, so crew runs it as `crew check humanize FILE...`."""
    return main(["check", *sys.argv[1:]])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="humanize", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("file", nargs="?", default="-", help="input file, or - for stdin (default)")
        p.add_argument("-a", "--audience", default="general", help=f"{', '.join(AUDIENCES)} or free text")
        p.add_argument("-t", "--tone", default="neutral", help=f"{', '.join(TONES)} or free text")
        p.add_argument("--json", action="store_true", help="print full JSON result to stdout")
        p.add_argument("--no-grammar", action="store_true", help="skip the Harper spelling/grammar check")

    f = sub.add_parser("fix", help="rewrite text")
    common(f)
    f.add_argument("-s", "--sample", action="append", help="file of your own writing to imitate (repeatable)")
    f.add_argument("-p", "--passes", type=int, default=3)
    f.add_argument("-m", "--model", help="override the rewrite model (default: HUMANIZER_MODEL)")
    f.add_argument("--verify-model", help="override the meaning-check model (default: HUMANIZER_VERIFY_MODEL)")
    f.add_argument("-o", "--output", help="write rewritten text here instead of stdout")
    f.add_argument("--force", action="store_true", help="rewrite even if the text already passes")
    f.add_argument("--no-verify", action="store_true", help="skip the meaning check (faster, less safe)")
    f.add_argument("-q", "--quiet", action="store_true", help="no report on stderr")

    lp = sub.add_parser("lint", help="score text without rewriting")
    common(lp)

    pr = sub.add_parser("proofread", help="check published content (URL, file or text) and suggest fixes")
    pr.add_argument("source", nargs="?", default="-", help="URL, file, or - for stdin (default)")
    pr.add_argument("-a", "--audience", default="general", help=f"{', '.join(AUDIENCES)} or free text")
    pr.add_argument("-t", "--tone", default="neutral", help=f"{', '.join(TONES)} or free text")
    pr.add_argument("--json", action="store_true", help="print the full report as JSON")
    pr.add_argument("--prompt", action="store_true", help="print only the model prompt (pipe it to a model)")
    pr.add_argument("--no-grammar", action="store_true", help="skip the Harper spelling/grammar check")
    pr.add_argument("--apply", action="store_true",
                    help="correct the text with your configured model; every correction is checked before it is kept")
    pr.add_argument("-o", "--output", help="with --apply: write the corrected text here instead of stdout")
    pr.add_argument("--no-verify", action="store_true", help="with --apply: skip the meaning check")
    pr.add_argument("-p", "--passes", type=int, default=2, help="with --apply: attempts per block (default 2)")

    ck = sub.add_parser("check", help="pass/fail gate for Markdown files (for crew, CI); exit 1 if any needs work")
    ck.add_argument("files", nargs="+", help="Markdown or text files")
    ck.add_argument("-a", "--audience", default="general", help=f"{', '.join(AUDIENCES)} or free text")
    ck.add_argument("-t", "--tone", default="neutral", help=f"{', '.join(TONES)} or free text")
    ck.add_argument("--terms", action="append", help="extra word list of names/terms (repeatable); "
                    "humanizer-terms.txt is found automatically")
    ck.add_argument("--max", type=int, default=10, help="problems to list per file (default 10)")
    ck.add_argument("--advice", action="store_true", help="also list the optional suggestions")
    ck.add_argument("--json", action="store_true")
    ck.add_argument("--no-grammar", action="store_true", help="skip the Harper spelling/grammar check")

    sub.add_parser("profiles", help="list audience and tone presets")

    sv = sub.add_parser("serve", help="run the HTTP API")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8077)

    args = ap.parse_args(argv)

    if args.cmd == "profiles":
        print("Audiences:")
        for k, a in AUDIENCES.items():
            print(f"  {k:<10} {a.description}  (grade {a.grade_min:g}-{a.grade_max:g})")
        print("Tones:")
        for k, t in TONES.items():
            print(f"  {k:<10} {t.guidance}")
        return 0

    if args.cmd == "serve":
        import uvicorn
        uvicorn.run("humanizer.api:app", host=args.host, port=args.port)
        return 0

    if getattr(args, "no_grammar", False):
        os.environ["HUMANIZER_GRAMMAR"] = "0"

    if args.cmd == "proofread":
        return _proofread(args)

    if args.cmd == "check":
        return _check(args)

    text = _read(args.file)
    if not text.strip():
        print("humanize: no input text", file=sys.stderr)
        return 2

    if args.cmd == "lint":
        rep = lint(text, resolve_profile(args.audience, args.tone))
        if args.json:
            print(json.dumps(rep.to_dict(), indent=2))
        else:
            _print_report("lint", rep, out=sys.stdout)
        return 0 if rep.passed else 1

    try:
        result = humanize(text, args.audience, args.tone, _samples(args.sample),
                          max_passes=args.passes, rewriter=LLMRewriter(model=args.model),
                          verifier=None if args.no_verify else LLMVerifier(model=args.verify_model),
                          verify=not args.no_verify, force=args.force)
    except RuntimeError as e:
        print(f"humanize: {e}", file=sys.stderr)
        return 3

    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    elif args.output:
        Path(args.output).write_text(result.text + "\n")
    else:
        print(result.text)

    if not args.quiet and not args.json:
        _print_report("before", result.before)
        _print_report("after ", result.after)
        print(f"passes: {result.passes} | restructured: {result.restructured} | "
              f"meaning check: {({True: 'passed', None: 'not run'}).get(result.verified, 'failed')}", file=sys.stderr)
        for f in result.fixes:
            print(f"fixed: {f}", file=sys.stderr)
        for a in result.ambiguities:
            print(f"assumed: {a}", file=sys.stderr)
        for w in result.warnings:
            print(f"warning: {w}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
