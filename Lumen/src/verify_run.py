"""
verify_run.py
Audits the last pipeline run and answers two questions the dashboard cannot:

  1. Are the fetched jobs sound?   (real URLs, descriptions, titles that
     actually match the selected categories, no duplicates, not stale)
  2. Are the scores trustworthy?   (every ranked job actually evaluated, scores
     in range, no job carrying the "never scored" sentinel into the top picks)

Exists because a run once reported success while 31 of its 100 "top picks" had
never been scored at all - they inherited the passing threshold from a failed
API call. A green pipeline log is not evidence that the output is usable.

Usage:
    python src/verify_run.py            # summary
    python src/verify_run.py --verbose  # list every offending job
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timedelta

_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
_BASE_DIR = os.path.dirname(_SRC_DIR)
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

DB_PATH = os.path.join(_BASE_DIR, "db", "jobs.db")
RANKED = os.path.join(_BASE_DIR, "output", "top25_jobs.json")

# Kept in sync with ai_ranker.SCORING_FAILED; imported when available so the
# two cannot drift apart silently.
try:
    from ai_ranker import SCORING_FAILED
except Exception:                                    # pragma: no cover
    SCORING_FAILED = "Scoring failed"


class Check:
    """One named assertion about the run, with the offending rows attached."""

    def __init__(self, name: str, offenders: list, total: int, fatal: bool = True,
                 note: str = ""):
        self.name = name
        self.offenders = offenders
        self.total = total
        self.fatal = fatal
        self.note = note

    @property
    def ok(self) -> bool:
        return not self.offenders

    def render(self, verbose: bool) -> str:
        if self.ok:
            head = f"  PASS  {self.name}"
        else:
            mark = "FAIL" if self.fatal else "WARN"
            pct = f" ({len(self.offenders) * 100 // self.total}%)" if self.total else ""
            head = f"  {mark}  {self.name}: {len(self.offenders)}/{self.total}{pct}"
        if self.note:
            head += f"\n          {self.note}"
        if verbose and self.offenders:
            for row in self.offenders[:15]:
                head += f"\n          - {row}"
            if len(self.offenders) > 15:
                head += f"\n          ... and {len(self.offenders) - 15} more"
        return head


def _label(row: sqlite3.Row) -> str:
    return f"{(row['title'] or '?')[:58]} @ {row['company'] or '?'}"


def verify(verbose: bool = False) -> int:
    if not os.path.exists(DB_PATH):
        print(f"No database at {DB_PATH}. Run the pipeline first.")
        return 2

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    jobs = [dict(r) for r in conn.execute(
        "SELECT * FROM jobs WHERE run_date = (SELECT MAX(run_date) FROM jobs)"
    )]
    last_run = conn.execute("SELECT MAX(run_date) FROM jobs").fetchone()[0]
    conn.close()

    if not jobs:
        print("No jobs from the last run. Nothing to verify.")
        return 2

    total = len(jobs)
    print("=" * 68)
    print(f"  Run verification - {last_run}  ({total} jobs)")
    print("=" * 68)

    checks: list[Check] = []

    # ── Job integrity ───────────────────────────────────────────────
    checks.append(Check(
        "every job has a title and company",
        [j["id"] for j in jobs if not (j["title"] or "").strip()
         or not (j["company"] or "").strip()],
        total,
    ))
    checks.append(Check(
        "every job has an http(s) apply URL",
        [_label(j) for j in jobs if not str(j["url"] or "").startswith("http")],
        total,
    ))

    thin = [_label(j) for j in jobs if len((j["description"] or "").strip()) < 200]
    checks.append(Check(
        "job descriptions are substantive (>=200 chars)",
        thin, total, fatal=False,
        note="Thin descriptions still score, but the model is judging a title "
             "with little else to go on.",
    ))

    urls = Counter(str(j["url"]).strip().lower() for j in jobs if j["url"])
    checks.append(Check(
        "no duplicate apply URLs",
        [f"{u}  (x{n})" for u, n in urls.items() if n > 1],
        total,
    ))

    # Titles should reflect what the categories asked for.
    try:
        from categories import title_keywords
        import fetch_jobs
        fragments = [f.lower() for f in title_keywords(fetch_jobs.load_config())]
        off_target = [
            _label(j) for j in jobs
            if fragments and not any(f in (j["title"] or "").lower() for f in fragments)
        ]
        checks.append(Check(
            "job titles match the selected categories",
            off_target, total, fatal=False,
            note="These slipped past the title filter; check the taxonomy if the "
                 "count is high.",
        ))
    except Exception as exc:
        print(f"  SKIP  category match check unavailable ({exc})")

    # ── Score integrity ─────────────────────────────────────────────
    unscored = [_label(j) for j in jobs if j["ai_score"] is None]
    checks.append(Check(
        "every job was actually evaluated",
        unscored, total, fatal=False,
        note="Unscored jobs are excluded from the ranking rather than given a "
             "default. Re-run to retry them.",
    ))

    sentinel = [_label(j) for j in jobs
                if SCORING_FAILED.split(" - ")[0] in (j["ai_reason"] or "")]
    checks.append(Check(
        "no job carries a fabricated score",
        sentinel, total, fatal=False,
        note="A scored job should never also be flagged as failed.",
    ))

    out_of_range = [
        f"{_label(j)} -> {j['ai_score']}" for j in jobs
        if j["ai_score"] is not None and not (1 <= float(j["ai_score"]) <= 10)
    ]
    checks.append(Check("scores are within 1-10", out_of_range, total))

    no_reason = [
        _label(j) for j in jobs
        if j["ai_score"] is not None and len((j["ai_reason"] or "").strip()) < 10
    ]
    checks.append(Check(
        "every score carries a written justification", no_reason, total, fatal=False,
    ))

    # ── Top picks ───────────────────────────────────────────────────
    picks = [j for j in jobs if j["is_top_pick"]]
    bad_picks = [_label(j) for j in picks if j["ai_score"] is None
                 or SCORING_FAILED.split(" - ")[0] in (j["ai_reason"] or "")]
    checks.append(Check(
        "no unscored job reached the top picks",
        bad_picks, len(picks) or 1,
        note="This is the failure that shipped 31 unscored jobs into a top-100.",
    ))

    if os.path.exists(RANKED):
        with open(RANKED, encoding="utf-8") as f:
            ranked = json.load(f)
        bad_ranked = [
            f"{(j.get('title') or '?')[:58]} @ {j.get('company')}"
            for j in ranked
            if j.get("ai_score") is None
            or SCORING_FAILED.split(" - ")[0] in (j.get("ai_reason") or "")
        ]
        checks.append(Check(
            "top25_jobs.json (what resumes are built from) is clean",
            bad_ranked, len(ranked) or 1,
        ))

    # ── Freshness ───────────────────────────────────────────────────
    try:
        age = datetime.now() - datetime.strptime(str(last_run)[:19], "%Y-%m-%d %H:%M:%S")
        if age > timedelta(days=2):
            checks.append(Check(
                "run is recent", [f"last run was {age.days} days ago"], 1, fatal=False,
            ))
    except (ValueError, TypeError):
        pass

    # ── Report ──────────────────────────────────────────────────────
    print("\nJOB INTEGRITY")
    for c in checks[:5]:
        print(c.render(verbose))
    print("\nSCORE INTEGRITY")
    for c in checks[5:]:
        print(c.render(verbose))

    scored_now = [j for j in jobs if j["ai_score"] is not None]
    if scored_now:
        dist = Counter(int(j["ai_score"]) for j in scored_now)
        print("\nSCORE DISTRIBUTION")
        for score in sorted(dist, reverse=True):
            bar = "#" * min(40, dist[score])
            print(f"  {score:2}/10  {dist[score]:4}  {bar}")
        avg = sum(j["ai_score"] for j in scored_now) / len(scored_now)
        print(f"  mean {avg:.2f} over {len(scored_now)} evaluated job(s)")

    failed = [c for c in checks if not c.ok and c.fatal]
    warned = [c for c in checks if not c.ok and not c.fatal]
    print("\n" + "=" * 68)
    if failed:
        print(f"  VERDICT: {len(failed)} check(s) FAILED, {len(warned)} warning(s)")
    elif warned:
        print(f"  VERDICT: all critical checks passed, {len(warned)} warning(s)")
    else:
        print("  VERDICT: all checks passed")
    print("=" * 68)
    return 1 if failed else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--verbose", "-v", action="store_true",
                        help="List the offending jobs for each failed check")
    args = parser.parse_args()
    sys.exit(verify(verbose=args.verbose))
