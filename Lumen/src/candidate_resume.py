"""Adapter: point Lumen's resume builder at the Resume workspace rulebook.

Lumen's own src/build_all_resumes.py is written for a different candidate and a
conflicting rulebook (one forced page, 6.6pt font, exactly two bullets per
project, no achievements section, output into Lumen/resumes/). It is left in
place untouched; this module is what the API and CLI now call instead.

    python src/candidate_resume.py --jobs-file output/top25_jobs.json
    python src/candidate_resume.py --jobs-file output/_custom_job.json --json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# The bridge lives in the Resume workspace, one level above Lumen/.
WORKSPACE = Path(__file__).resolve().parent.parent.parent
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from lumen_bridge import generate, revise, store  # noqa: E402


def normalize(job: dict) -> dict:
    """Accept either Lumen's scraped shape or the Generate-page shape."""
    return {
        "title": (job.get("title") or job.get("position") or "").strip(),
        "company": (job.get("company") or job.get("companyName") or "").strip(),
        "location": (job.get("location") or "").strip(),
        "url": (job.get("url") or "").strip(),
        "description": (job.get("description") or job.get("descriptionText") or "").strip(),
    }


def build_one(job: dict, *, log=print, base: str | None = None) -> dict:
    return generate.generate_resume(normalize(job), log=log, base=base)


def build_many(jobs: list[dict], *, log=print, base: str | None = None) -> list[dict]:
    return generate.generate_batch([normalize(j) for j in jobs], log=log, base=base)


def apply_assessment(slug: str, assessment: str, *, log=print) -> dict:
    return revise.revise_resume(slug, assessment, log=log)


def build_all(jobs_file: str | Path | None = None, *, limit: int | None = None,
              log=print) -> list[dict]:
    """Pipeline entry point: build a resume for every ranked job.

    run_pipeline used to call build_all_resumes.build_all here - Lumen's legacy
    builder, which is written for a different candidate and the opposite
    rulebook (one forced page, a metric bolted onto every bullet, output into
    Lumen/resumes/). It only ever appeared harmless because it died instantly on
    a base CV path that did not exist. Naming this module in STEPS is what makes
    the pipeline and the dashboard's "Generate all resumes" button build the
    same way.
    """
    path = Path(jobs_file) if jobs_file else (WORKSPACE / "Lumen" / "output" / "top25_jobs.json")
    if not path.exists():
        log(f"  [candidate_resume] no ranked jobs at {path}; nothing to build.")
        return []
    jobs = json.loads(path.read_text(encoding="utf-8"))
    if limit:
        jobs = jobs[:limit]
    if not jobs:
        log("  [candidate_resume] ranked job list is empty; nothing to build.")
        return []
    log(f"  [candidate_resume] building {len(jobs)} resume(s) against the workspace rulebook")
    return build_many(jobs, log=log)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--jobs-file", help="JSON array of jobs")
    ap.add_argument("--job-index", type=int, help="build only this index")
    ap.add_argument("--limit", type=int, help="build only the first N")
    ap.add_argument("--slug", help="revise this existing resume instead")
    ap.add_argument("--assessment", help="senior recruiter assessment file or text")
    ap.add_argument("--base", help="'auto' retargets the closest existing workspace "
                                   "resume, 'off' writes fresh, or a slug to pin one")
    ap.add_argument("--json", action="store_true", help="emit the result as JSON on stdout")
    args = ap.parse_args()

    # Progress goes to stderr so --json keeps stdout clean for the caller.
    log = (lambda *a: print(*a, file=sys.stderr, flush=True)) if args.json else print

    if args.slug:
        if not args.assessment:
            print("error: --assessment is required with --slug", file=sys.stderr)
            return 2
        text = Path(args.assessment).read_text(encoding="utf-8") \
            if Path(args.assessment).exists() else args.assessment
        result = apply_assessment(args.slug, text, log=log)
        if args.json:
            print(json.dumps(_serializable(result), ensure_ascii=False))
        return 0 if not result["outstanding"] else 1

    if not args.jobs_file:
        print("error: pass --jobs-file or --slug", file=sys.stderr)
        return 2

    jobs = json.loads(Path(args.jobs_file).read_text(encoding="utf-8"))
    if args.job_index is not None:
        jobs = [jobs[args.job_index]]
    elif args.limit:
        jobs = jobs[:args.limit]

    results = build_many(jobs, log=log, base=args.base)
    if args.json:
        print(json.dumps([_serializable(r) for r in results], ensure_ascii=False))
    return 0 if results else 1


def _serializable(result: dict) -> dict:
    """Drop the full YAML body from API payloads - it is on disk already."""
    out = {k: v for k, v in result.items() if k != "yaml"}
    out["yaml_present"] = bool(result.get("yaml"))
    return out


if __name__ == "__main__":
    raise SystemExit(main())
