"""
save_to_sqlite.py
UPSERTs deduped jobs into jobs.db and logs run stats in job_runs.
"""
import json
import os
import sqlite3
from datetime import datetime

# ── Path resolution ─────────────────────────────────────────────────────────
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTPUT_DIR = os.path.join(BASE_DIR, "output")
DB_DIR = os.path.join(BASE_DIR, "db")
os.makedirs(DB_DIR, exist_ok=True)

DEDUPED_INPUT = os.path.join(OUTPUT_DIR, "deduped_jobs.json")
DB_PATH = os.path.join(DB_DIR, "jobs.db")


def init_db(conn: sqlite3.Connection):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS jobs (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            source          TEXT,
            source_job_id   TEXT,
            company         TEXT,
            title           TEXT,
            location        TEXT,
            url             TEXT UNIQUE,
            description     TEXT,
            posted_at       TEXT,
            normalized_key  TEXT,
            status          TEXT DEFAULT 'new',
            run_date        TEXT,
            ai_score        REAL,
            ai_reason       TEXT,
            is_top_pick     INTEGER DEFAULT 0,
            dismissed       INTEGER DEFAULT 0
        )
    """)
    # Migrate existing databases that lack the new columns
    existing = {row[1] for row in conn.execute("PRAGMA table_info(jobs)").fetchall()}
    for col, default in [("is_top_pick", "0"), ("dismissed", "0")]:
        if col not in existing:
            conn.execute(f"ALTER TABLE jobs ADD COLUMN {col} INTEGER DEFAULT {default}")
    # Seniority tier drives board ordering: new-grad and entry ahead of
    # early-mid. tier_rank defaults to the early-mid slot so a row written
    # before this column existed never outranks a genuine new-grad posting.
    if "seniority_tier" not in existing:
        conn.execute("ALTER TABLE jobs ADD COLUMN seniority_tier TEXT")
    if "tier_rank" not in existing:
        conn.execute("ALTER TABLE jobs ADD COLUMN tier_rank INTEGER DEFAULT 2")
    if "min_years_required" not in existing:
        conn.execute("ALTER TABLE jobs ADD COLUMN min_years_required INTEGER")
    # Postings that explicitly refuse sponsorship never reach here - this marks
    # the ones that positively confirm it, so they can sort ahead of the merely
    # silent ones without excluding anybody.
    if "h1b_friendly" not in existing:
        conn.execute("ALTER TABLE jobs ADD COLUMN h1b_friendly INTEGER DEFAULT 0")
    # LinkedIn's Easy Apply facet. Worth knowing per posting: applying is one
    # click rather than a portal account, so it changes how the day is spent.
    if "easy_apply" not in existing:
        conn.execute("ALTER TABLE jobs ADD COLUMN easy_apply INTEGER DEFAULT 0")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS job_runs (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            run_date        TEXT,
            source          TEXT,
            new_jobs        INTEGER,
            duplicate_jobs  INTEGER
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS applied_jobs (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            source_job_id   TEXT UNIQUE,
            title           TEXT,
            company         TEXT,
            url             TEXT,
            applied_at      TEXT
        )
    """)
    conn.commit()


def _resume_backed_urls() -> set:
    """URLs of every job a resume has already been built for.

    Empty set when the bridge is absent - Lumen must run without it, and "no
    resume store" means "nothing built yet", not an error.
    """
    try:
        from lumen_bridge import store as bridge_store
        return {r["url"] for r in bridge_store.list_resumes(100000) if r.get("url")}
    except Exception:  # noqa: BLE001 - a save must never fail on the bridge
        return set()


def sweep_ineligible(conn: sqlite3.Connection) -> int:
    """Re-apply today's eligibility rules to jobs already in the table.

    The scrape-time filter only ever sees a posting once, on the day it was
    fetched, so every later improvement to the rules leaves the rows stored
    before it untouched. That is how 49 postings that explicitly refuse visa
    sponsorship stayed live and reachable long after the sponsorship regex
    learned to catch them - and each one costs a ranking call, possibly a whole
    resume build, for an opening that can never be taken.

    Also retires postings with no description. Those cannot be filtered on
    sponsorship, seniority or clearance at all: a blank body is a posting whose
    requirements were never read, not one without any.

    Runs on every save, so a rule fixed once is applied to the whole table
    rather than only to what arrives afterwards.
    """
    import filter_jobs as FJ

    # The same bar the resume builder applies (lumen_bridge MIN_SCOREABLE_DESCRIPTION).
    #
    # This swept at 200 while the builder refuses anything under 400, so
    # postings between the two passed the sweep, reached the board, were ranked,
    # were queued for a build and only then failed with "there is nothing to
    # score this resume against". Two thresholds for one question is one too
    # many; a posting the builder cannot use is not a lead.
    min_description = 400
    try:
        from lumen_bridge import config as bridge_config
        min_description = bridge_config.MIN_SCOREABLE_DESCRIPTION
    except Exception:  # noqa: BLE001 - Lumen must run without the bridge present
        pass

    # Reinstate anything barred only for having no description that has since
    # acquired one. backfill_descriptions.py recovers those bodies days later,
    # and without this the sweep's verdict would outlive the fact it rested on -
    # a posting would sit dismissed forever with a full description attached.
    # Restored to undecided, not to eligible: the checks below run immediately
    # after and get the final say now there is text to judge.
    conn.execute(
        "UPDATE jobs SET dismissed = 0, "
        "ai_reason = REPLACE(COALESCE(ai_reason, ''), ' [BARRED: no_description]', '') "
        "WHERE COALESCE(dismissed, 0) = 1 "
        "  AND COALESCE(ai_reason, '') LIKE '%[BARRED: no_description]%' "
        "  AND LENGTH(TRIM(COALESCE(description, ''))) >= ?", (min_description,)
    )

    # A job with a resume already built is never swept.
    #
    # The sweep exists to stop wasted work, and once the resume exists the work
    # is spent - barring the job afterwards destroys the lead without refunding
    # anything. 778 postings had been ranked eligible, given a resume, then
    # disqualified by a later rule change, which is why the dashboard total came
    # out below the number of resumes on disk. Rule changes apply to what has
    # not been built yet; they do not reach backwards.
    built_urls = _resume_backed_urls()

    swept = 0
    rows = conn.execute(
        "SELECT id, title, description, url FROM jobs WHERE COALESCE(dismissed, 0) = 0"
    ).fetchall()
    for job_id, title, description, url in rows:
        if url and url in built_urls:
            continue
        body = (description or "").strip()
        if len(body) < min_description:
            reason = "no_description"
        elif FJ.requires_no_sponsorship(title or "", body):
            reason = "no_sponsorship"
        elif FJ.requires_phd_only(title or "", body):
            reason = "phd_only"
        elif FJ.is_not_full_time(title or "", body):
            reason = "not_full_time"
        else:
            continue
        conn.execute(
            "UPDATE jobs SET dismissed = 1, "
            "ai_reason = COALESCE(ai_reason, '') || ? WHERE id = ?",
            (f" [BARRED: {reason}]", job_id),
        )
        swept += 1
    if swept:
        conn.commit()
    return swept


def save_jobs(jobs: list | None = None, run_date: str | None = None) -> int:
    if jobs is None:
        with open(DEDUPED_INPUT, encoding="utf-8") as f:
            jobs = json.load(f)

    if run_date is None:
        run_date = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")

    conn = sqlite3.connect(DB_PATH)
    init_db(conn)

    new_count = 0
    dup_count = 0
    cross_run_dups = 0
    source_stats: dict[str, int] = {}

    # dedupe_jobs only collapses duplicates WITHIN one run, and the table's only
    # uniqueness constraint is the URL - so the same opening relisted under a new
    # URL is stored again on the next scrape. That is how two identical Cisco
    # "Software Engineer, Backend (Hybrid)" rows ended up in the database,
    # colliding on one resume slug. The normalized key already carries company,
    # title and location, so it identifies the posting across URL changes.
    existing_keys = {
        key: stored_url
        for key, stored_url in conn.execute(
            "SELECT normalized_key, url FROM jobs WHERE TRIM(COALESCE(normalized_key,'')) != ''"
        )
    }

    for job in jobs:
        source = job.get("source", "unknown")
        url = job.get("url", "")
        if not url:
            # Skip jobs with no URL â€” can't dedup them reliably
            continue

        # Only a DIFFERENT url under a known key is a duplicate. The same url is
        # the same posting coming round again, and must fall through to the
        # upsert so its run_date and tier are refreshed.
        key = job.get("normalized_key", "")
        if key and existing_keys.get(key, url) != url:
            cross_run_dups += 1
            continue
        if key:
            existing_keys[key] = url
        try:
            conn.execute(
                """
                INSERT INTO jobs
                    (source, source_job_id, company, title, location, url,
                     description, posted_at, normalized_key, run_date, status,
                     seniority_tier, tier_rank, min_years_required, h1b_friendly,
                     easy_apply)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', ?, ?, ?, ?, ?)
                ON CONFLICT(url) DO UPDATE SET
                    title             = excluded.title,
                    -- Never replace a description we have with one we do not.
                    -- Scrape rows routinely carry an empty description (the
                    -- board returned a card, not a body), and blindly copying
                    -- that over destroyed descriptions recovered by the
                    -- backfill - a re-run silently made those jobs unbuildable
                    -- again, because the whole resume is targeted off this text.
                    description       = CASE
                        WHEN TRIM(COALESCE(excluded.description, '')) = ''
                        THEN jobs.description
                        ELSE excluded.description END,
                    run_date          = excluded.run_date,
                    status            = 'new',
                    seniority_tier    = excluded.seniority_tier,
                    tier_rank         = excluded.tier_rank,
                    min_years_required = excluded.min_years_required,
                    h1b_friendly      = excluded.h1b_friendly,
                    -- Only ever set, never cleared: the non-Easy-Apply pass
                    -- returns the same posting without the facet, and that is
                    -- absence of evidence, not evidence it is not Easy Apply.
                    easy_apply        = MAX(COALESCE(jobs.easy_apply, 0),
                                            COALESCE(excluded.easy_apply, 0)),
                    ai_score          = NULL,
                    ai_reason         = NULL
                """,
                (
                    source,
                    job.get("source_job_id", ""),
                    job.get("company", ""),
                    job.get("title", ""),
                    job.get("location", ""),
                    url,
                    job.get("description", ""),
                    job.get("posted_at", ""),
                    job.get("normalized_key", ""),
                    run_date,
                    job.get("seniority_tier"),
                    job.get("tier_rank", 2),
                    job.get("min_years_required"),
                    1 if job.get("h1b_friendly") else 0,
                    1 if job.get("easy_apply") else 0,
                ),
            )
            new_count += 1
            source_stats[source] = source_stats.get(source, 0) + 1
        except sqlite3.IntegrityError:
            dup_count += 1

    for source, count in source_stats.items():
        conn.execute(
            "INSERT INTO job_runs (run_date, source, new_jobs, duplicate_jobs) VALUES (?, ?, ?, ?)",
            (run_date, source, count, dup_count),
        )

    conn.commit()
    swept = sweep_ineligible(conn)
    conn.close()

    if swept:
        print(f"[sqlite] Swept {swept} stored job(s) that no longer pass the "
              f"eligibility rules.")
    print(f"[sqlite] Saved {new_count} jobs ({dup_count} integrity conflicts, "
          f"{cross_run_dups} already stored under another URL) â†’ jobs.db")
    return new_count


if __name__ == "__main__":
    save_jobs()

