"""Revise the weakest resumes using the gaps their own assessment already found.

SCOPE IS DELIBERATELY NARROW - under 70% by default, not everything below the
85% build target. Measured on 2026-08-13:

  * Re-scoring alone does not help. The scorer is deterministic (four identical
    runs on one resume), so a changed score is a changed JUDGEMENT, not noise -
    and in the 80-84 band re-judging moved the mean DOWN 1.9 points. Those
    resumes were slightly over-rated, not under-rated. See `rescore.py`.
  * A revise pass genuinely lifts some: 84 -> 88 in 266s, while another stayed
    at 84 in 90s. Roughly half move, at about three minutes each.

At ~3 min a resume, all 578 under-85 would be ~30 hours of compute to move
numbers on resumes that may never be sent. The 141 under 70 are the ones where
the score reflects a real, fixable weakness rather than a near-miss, so that is
where the time is worth spending.

The assessment is built from the resume's OWN stored verdicts - the requirements
the scorer marked unmet and the gaps it called fixable - so the revision is
aimed at what actually cost the points, not at generic advice.

    python -m lumen_bridge.lift_low_scores --below 70 --limit 20
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import time
from pathlib import Path

from . import config as cfg
from . import revise

# More than this and the revision loses focus: the reviser is asked to close
# everything at once and closes nothing convincingly.
MAX_POINTS = 8


def assessment_from_stored(assessment: dict) -> str:
    """A recruiter-style assessment written from the scorer's own findings.

    Unmet REQUIRED lines come first - those are what the match percentage is
    actually penalising - then fixable gaps. A gap the scorer already marked
    unfixable is left out: asking for it invites invention, and the rulebook
    forbids claiming work that was never done.
    """
    lines: list[str] = []
    for key in ("required", "preferred"):
        for item in (assessment.get(key) or []):
            if item.get("verdict") != "met":
                text = str(item.get("item", "")).strip()
                if text:
                    lines.append(
                        f"- '{text}' is only {item.get('verdict')}. Evidence it "
                        f"directly with real work already done, or say plainly "
                        f"what is closest. Never invent it."
                    )
    for gap in (assessment.get("gaps") or []):
        if gap.get("fixable") and gap.get("fix"):
            lines.append(f"- {str(gap['fix']).strip()}")
    return "\n".join(lines[:MAX_POINTS])


def _candidates(below: float, limit: int | None) -> list[dict]:
    conn = sqlite3.connect(str(cfg.DB_PATH))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT slug, match_score, assessment_json
            FROM resumes
            WHERE match_score IS NOT NULL
              AND match_score < ?
              AND LENGTH(COALESCE(description, '')) >= ?
              AND assessment_json IS NOT NULL
            ORDER BY match_score ASC
            """,
            (below, cfg.MIN_SCOREABLE_DESCRIPTION),
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows][:limit] if limit else [dict(r) for r in rows]


def lift(below: float = 70.0, limit: int | None = None, log=print) -> list[dict]:
    """Revise every candidate, one at a time.

    Serial on purpose. Each revision is itself a full rebuild that already uses
    the shared render budget; running several at once oversubscribes the same
    budget and makes each one slower without finishing any sooner.
    """
    rows = _candidates(below, limit)
    log(f"[lift] {len(rows)} resume(s) under {below:g}% with a usable JD")
    results: list[dict] = []
    started = time.time()

    for n, row in enumerate(rows, 1):
        slug = row["slug"]
        try:
            stored = json.loads(row["assessment_json"] or "{}")
        except json.JSONDecodeError:
            stored = {}
        text = assessment_from_stored(stored)
        if not text.strip():
            log(f"  [{n}/{len(rows)}] {slug[:46]:48} SKIPPED (nothing actionable)")
            continue

        t0 = time.time()
        try:
            out = revise.revise_resume(slug, text, log=lambda *_: None)
            after = out.get("match_score")
            delta = None if after is None else round(after - row["match_score"], 1)
            results.append({"slug": slug, "before": row["match_score"],
                            "after": after, "delta": delta})
            log(f"  [{n}/{len(rows)}] {slug[:46]:48} "
                f"{row['match_score']:.0f} -> {after}  "
                f"({'+' if (delta or 0) > 0 else ''}{delta})  {time.time() - t0:.0f}s")
        except Exception as exc:
            log(f"  [{n}/{len(rows)}] {slug[:46]:48} FAILED ({str(exc)[:70]})")

    moved = [r for r in results if r.get("delta") is not None]
    up = [r for r in moved if r["delta"] > 0]
    log(f"\n[lift] {len(moved)} revised in {(time.time() - started) / 60:.0f} min: "
        f"{len(up)} improved")
    if moved:
        log(f"[lift] mean change {sum(r['delta'] for r in moved) / len(moved):+.1f} points")
        log(f"[lift] now at or above 70: {sum(1 for r in moved if (r['after'] or 0) >= 70)}")
    return results


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--below", type=float, default=70.0)
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args()
    lift(below=args.below, limit=args.limit)
