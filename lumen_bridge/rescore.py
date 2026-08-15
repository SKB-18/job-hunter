"""Re-judge an existing resume against its job description.

WHY THIS EXISTS: a stored match score is only as good as the VERDICTS it was
computed from, and those verdicts were produced by whatever prompt was current
when the resume was built. When the rulebook is corrected, every resume built
before the correction keeps carrying the old judgement.

The 2026-08-13 education fix is the case in point. `prompts._EDUCATION_NOTE`
now states plainly that the candidate holds a completed bachelor's AND a
master's, so "Bachelor's degree required" is `met`. Resumes built before it were
scored by a model that had no such statement and hedged those lines to
`partial`: 182 degree lines across resumes scoring under 85 are verdicted below
`met` for a requirement that is actually satisfied.

This re-runs ONLY the scoring pass. It does not touch the resume content, the
YAML or the PDF - which is the entire point. A revise pass costs a full rebuild
and rewrites bullets that may already be good; re-scoring costs one model call
and corrects a judgement that was wrong about facts, not about the writing.

    python -m lumen_bridge.rescore --below 85 --limit 50
    python -m lumen_bridge.rescore --slug Stripe_SecurityEngineer
"""
from __future__ import annotations

import argparse
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import config as cfg
from . import match_score, store


def _candidates(below: float, limit: int | None, above: float = 0.0) -> list[dict]:
    """Resumes worth re-judging: scored, under `below`, with a usable JD.

    A resume with no real job description is skipped rather than re-scored -
    there is nothing to judge it against, and scoring it again would just
    reproduce the same meaningless number at the cost of a model call.
    """
    conn = sqlite3.connect(str(cfg.DB_PATH))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT slug, company, title, description, yaml_path, match_score
            FROM resumes
            WHERE match_score IS NOT NULL
              AND match_score < ?
              AND match_score >= ?
              AND LENGTH(COALESCE(description, '')) >= ?
            ORDER BY match_score DESC
            """,
            (below, above, cfg.MIN_SCOREABLE_DESCRIPTION),
        ).fetchall()
    finally:
        conn.close()
    out = [dict(r) for r in rows]
    return out[:limit] if limit else out


def rescore_one(row: dict) -> dict:
    """Re-score a single resume in place. Returns a before/after record."""
    yaml_path = Path(row["yaml_path"] or "")
    if not yaml_path.exists():
        return {"slug": row["slug"], "skipped": "yaml missing"}

    job = {"company": row["company"], "title": row["title"],
           "description": row["description"]}
    assessment = match_score.score(job, yaml_path.read_text(encoding="utf-8"))
    after = assessment.get("overall_match")
    if after is None:
        return {"slug": row["slug"], "skipped": "scorer returned no match"}

    # Persist the new verdicts alongside the new number. Storing the score
    # without the assessment would leave the two disagreeing, and the assessment
    # is what any later audit recomputes the score from.
    conn = sqlite3.connect(str(cfg.DB_PATH))
    try:
        import json
        conn.execute(
            "UPDATE resumes SET match_score = ?, assessment_json = ? WHERE slug = ?",
            (after, json.dumps(assessment, ensure_ascii=False), row["slug"]),
        )
        conn.commit()
    finally:
        conn.close()
    return {"slug": row["slug"], "before": row["match_score"], "after": after,
            "delta": round(after - row["match_score"], 1)}


def rescore(below: float = 85.0, limit: int | None = None,
            workers: int = 4, above: float = 0.0, log=print) -> list[dict]:
    rows = _candidates(below, limit, above)
    log(f"[rescore] {len(rows)} resume(s) in [{above:g}, {below:g}) with a usable JD")
    if not rows:
        return []

    started = time.time()
    results: list[dict] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(rescore_one, r): r for r in rows}
        for n, fut in enumerate(as_completed(futures), 1):
            try:
                res = fut.result()
            except Exception as exc:
                res = {"slug": futures[fut]["slug"], "skipped": str(exc)[:80]}
            results.append(res)
            if "skipped" in res:
                log(f"  [{n}/{len(rows)}] {res['slug'][:44]:46} SKIPPED ({res['skipped']})")
            else:
                arrow = "+" if res["delta"] > 0 else ""
                log(f"  [{n}/{len(rows)}] {res['slug'][:44]:46} "
                    f"{res['before']:.0f} -> {res['after']:.0f}  ({arrow}{res['delta']})")

    moved = [r for r in results if "delta" in r]
    up = [r for r in moved if r["delta"] > 0]
    down = [r for r in moved if r["delta"] < 0]
    log(f"\n[rescore] {len(moved)} re-scored in {time.time() - started:.0f}s: "
        f"{len(up)} up, {len(down)} down, {len(moved) - len(up) - len(down)} unchanged")
    if moved:
        log(f"[rescore] mean change {sum(r['delta'] for r in moved) / len(moved):+.1f} points")
    return results


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--below", type=float, default=85.0)
    ap.add_argument("--above", type=float, default=0.0)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--slug", help="re-score just this one")
    args = ap.parse_args()

    if args.slug:
        rec = store.get_resume(args.slug)
        if not rec:
            raise SystemExit(f"no resume for {args.slug}")
        print(rescore_one(dict(rec)))
    else:
        rescore(below=args.below, limit=args.limit, workers=args.workers,
                above=args.above)
