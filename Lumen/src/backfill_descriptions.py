"""Recover descriptions for stored LinkedIn jobs that were saved empty.

WHY THESE EXIST: fetch_linkedin_description used to return "" on any non-200,
including 429. The search phase backed off when rate limited; this one did not,
so a throttled description was stored as an empty string and the posting looked
like one that simply had no text. 455 of 1,994 stored LinkedIn jobs (23%) lost
their description that way.

That is not a cosmetic loss. A job with no description cannot be scored and
cannot produce a resume - lumen_bridge refuses anything under
MIN_SCOREABLE_DESCRIPTION - so each one is a job that was fetched, filtered,
stored, and then quietly wasted.

FREE. The guest endpoint costs nothing; no Apify credit is involved. It is
rate limited though, which is the whole reason these are empty, so this runs
deliberately slowly and serially rather than with a thread pool.

    python src/backfill_descriptions.py [--limit N] [--dry-run]
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time

_SRC = os.path.dirname(os.path.abspath(__file__))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import fetch_jobs  # noqa: E402

DB_PATH = os.path.join(os.path.dirname(_SRC), "db", "jobs.db")

# Slower than the fetcher's own pacing. These postings are empty BECAUSE of the
# rate limit, so hurrying is what produced the problem in the first place.
DELAY_SECONDS = 1.5


def pending(conn: sqlite3.Connection, limit: int | None = None) -> list:
    sql = ("SELECT id, source_job_id, title FROM jobs "
           "WHERE source = 'linkedin' "
           "  AND (description IS NULL OR TRIM(description) = '') "
           "  AND COALESCE(source_job_id, '') != '' "
           "ORDER BY id DESC")
    if limit:
        sql += f" LIMIT {int(limit)}"
    return conn.execute(sql).fetchall()


def backfill(limit: int | None = None, dry_run: bool = False) -> dict:
    conn = sqlite3.connect(DB_PATH)
    try:
        rows = pending(conn, limit)
        print(f"[backfill] {len(rows)} LinkedIn job(s) with no description.")
        if dry_run:
            for _, jid, title in rows[:20]:
                print(f"  would fetch {jid}  {title[:60]}")
            return {"pending": len(rows), "recovered": 0, "gone": 0}

        recovered = gone = 0
        for n, (row_id, job_id, title) in enumerate(rows, 1):
            text = fetch_jobs.fetch_linkedin_description(job_id)
            if text and text.strip():
                conn.execute("UPDATE jobs SET description = ? WHERE id = ?",
                             (text, row_id))
                conn.commit()          # commit per row: a rate-limit abort
                                       # must not discard the work already done
                recovered += 1
                mark = f"{len(text)} chars"
            else:
                gone += 1
                mark = "still empty (expired or removed)"
            print(f"  [{n}/{len(rows)}] {title[:50]:52} {mark}")
            time.sleep(DELAY_SECONDS)

        print(f"\n[backfill] recovered {recovered}, still empty {gone}.")
        return {"pending": len(rows), "recovered": recovered, "gone": gone}
    finally:
        conn.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    backfill(limit=args.limit, dry_run=args.dry_run)
