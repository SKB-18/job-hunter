"""Command line access to the bridge, for use without the Lumen UI.

    python -m lumen_bridge.cli generate --jd jd.txt --company Quora --title "SWE, ML Platform"
    python -m lumen_bridge.cli revise   --slug Quora_SweMlPlatform --assessment review.md
    python -m lumen_bridge.cli score    --slug Quora_SweMlPlatform
    python -m lumen_bridge.cli list
    python -m lumen_bridge.cli doctor
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Resume text carries arrows (->) and other non-ASCII glyphs, and Windows
# terminals default stdout to cp1252, not UTF-8. Without this, printing a
# scored resume (cli.py score) crashes with UnicodeEncodeError the moment an
# arrow lands in an `evidence` string.
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def _read(value: str | None) -> str:
    """Treat the argument as a file path if it exists, else as literal text."""
    if not value:
        return ""
    p = Path(value)
    return p.read_text(encoding="utf-8") if p.exists() else value


def cmd_generate(args) -> int:
    from . import generate
    job = {
        "title": args.title, "company": args.company,
        "location": args.location or "", "url": args.url or "",
        "description": _read(args.jd),
    }
    if not job["description"].strip():
        print("error: --jd is empty", file=sys.stderr)
        return 2
    result = generate.generate_resume(job, base=args.base)
    print(f"\nmatch {result['match_score']:.0f}%")
    if result.get("base_resume"):
        print(f"base  {result['base_resume']}")
    layout = result["layout"]
    if layout.get("compression"):
        print(f"note  compressed to level {layout['compression']} "
              f"({layout.get('compression_label')}) to stay within 2 pages")
    if layout.get("note"):
        print(f"note  {layout['note']}")
    print(f"yaml  {result['yaml_path']}")
    print(f"pdf   {result['pdf_path']}")
    return 0 if not result["outstanding"] else 1


def cmd_revise(args) -> int:
    from . import revise
    result = revise.revise_resume(args.slug, _read(args.assessment))
    print(f"\nmatch {result['match_before']:.0f}% -> {result['match_score']:.0f}% "
          f"(revision {result['revision']})")
    print(f"pdf   {result['pdf_path']}")
    return 0 if not result["outstanding"] else 1


def cmd_score(args) -> int:
    from . import match_score, store
    record = store.get_resume(args.slug)
    if not record:
        print(f"error: no resume named {args.slug!r}", file=sys.stderr)
        return 2
    job = {k: record[k] for k in ("title", "company", "location", "url", "description")}
    yaml_text = Path(record["yaml_path"]).read_text(encoding="utf-8")
    print(match_score.format_report(match_score.score(job, yaml_text)))
    return 0


def cmd_list(args) -> int:
    from . import store
    rows = store.list_resumes(args.limit)
    if not rows:
        print("No resumes generated yet.")
        return 0
    for r in rows:
        score = f"{r['match_score']:.0f}%" if r["match_score"] else "  - "
        print(f"{score:>5}  rev{r['revision']}  {r['slug']:<45} {r['updated_at']}")
    return 0


def cmd_doctor(args) -> int:
    """Check that everything the bridge depends on is actually present."""
    from . import config as cfg
    ok = True

    def check(label: str, passed: bool, detail: str = "") -> None:
        nonlocal ok
        ok = ok and passed
        print(f"  [{'ok ' if passed else 'FAIL'}] {label}" + (f" - {detail}" if detail else ""))

    print("paths")
    check("resumes/ (YAML output)", cfg.RESUMES_DIR.is_dir(), str(cfg.RESUMES_DIR))
    check("rendercv_output/resumes/ (PDF output)", cfg.PDF_DIR.is_dir(), str(cfg.PDF_DIR))
    check("check_technically_sound.py", cfg.SOUNDNESS_CHECKER.exists())
    check("sort_projects_by_date.py", cfg.PROJECT_SORTER.exists())
    check("project pool", cfg.PROJECT_POOL.exists())

    print("tooling")
    try:
        import fitz
        check("PyMuPDF (page-fill measurement)", True, fitz.__doc__.split("\n")[0][:40])
    except ImportError:
        check("PyMuPDF (page-fill measurement)", False, "pip install pymupdf")
    import shutil as _sh
    check("rendercv", _sh.which("rendercv") is not None or _module("rendercv"))
    theme_ok, theme_detail = _engineeringclassic_theme_status()
    check("engineeringclassic theme (Typst compatibility)", theme_ok, theme_detail)

    print("azure openai")
    s = cfg.azure_settings()
    check("config.yaml endpoint", bool(s["endpoint"]), str(cfg.LUMEN_CONFIG))
    check("config.yaml deployment", bool(s["deployment"]))
    check("AZURE_OPENAI_API_KEY", bool(s["api_key"]), str(cfg.LUMEN_ENV))

    print("\nready" if ok else "\nnot ready - fix the FAIL lines above")
    return 0 if ok else 1


def _module(name: str) -> bool:
    import importlib.util
    return importlib.util.find_spec(name) is not None


# rendercv 2.3 ships this comparison against the string "dictionary", but modern
# Typst returns a type value, so the branch never fires and the template falls
# through to `page.margin * 4` - "cannot multiply dictionary with integer", every
# render failing. The working install was hand-patched at some point; a pip
# reinstall silently reverts it, and the failure surfaces as a misleading
# "content does not fit 2 pages". Checking it here makes that visible.
THEME_BROKEN = 'type(page.margin) == "dictionary"'
THEME_FIXED = "type(page.margin) == dictionary"


def _engineeringclassic_preamble():
    import importlib.util
    spec = importlib.util.find_spec("rendercv")
    if not spec or not spec.origin:
        return None
    from pathlib import Path
    path = (Path(spec.origin).parent / "themes" / "engineeringclassic"
            / "Preamble.j2.typ")
    return path if path.exists() else None


def _engineeringclassic_theme_status() -> tuple[bool, str]:
    path = _engineeringclassic_preamble()
    if path is None:
        return False, "rendercv theme not found"
    text = path.read_text(encoding="utf-8", errors="replace")
    if THEME_BROKEN in text:
        return False, (f"patch needed in {path}: replace "
                       f'{THEME_BROKEN!r} with {THEME_FIXED!r}')
    if THEME_FIXED in text:
        return True, "type comparison patched for current Typst"
    return True, "no margin-type comparison found; assuming compatible"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="lumen_bridge")
    sub = parser.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("generate", help="build a resume from a job description")
    g.add_argument("--jd", required=True, help="path to a JD file, or the JD text itself")
    g.add_argument("--company", required=True)
    g.add_argument("--title", required=True)
    g.add_argument("--location")
    g.add_argument("--url")
    g.add_argument(
        "--base",
        help="'auto' retargets the closest existing workspace resume, 'off' writes "
             "fresh, or pass a slug to start from a specific one "
             "(default: config.BASE_RESUME_MODE)",
    )
    g.set_defaults(fn=cmd_generate)

    r = sub.add_parser("revise", help="apply a senior recruiter assessment")
    r.add_argument("--slug", required=True)
    r.add_argument("--assessment", required=True, help="path to the review, or the text itself")
    r.set_defaults(fn=cmd_revise)

    s = sub.add_parser("score", help="re-score an existing resume against its JD")
    s.add_argument("--slug", required=True)
    s.set_defaults(fn=cmd_score)

    l = sub.add_parser("list", help="list generated resumes")
    l.add_argument("--limit", type=int, default=50)
    l.set_defaults(fn=cmd_list)

    d = sub.add_parser("doctor", help="check paths, tooling and credentials")
    d.set_defaults(fn=cmd_doctor)

    args = parser.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
