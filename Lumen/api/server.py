"""
FastAPI backend for the Lumen job-hunting dashboard.
The Next.js frontend proxies /api/* to this server at port 8000.

Run:  python api/server.py
"""

import json
import os
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid
from datetime import datetime
from functools import lru_cache

from pathlib import Path
from typing import Any, Dict, List, Optional

import uvicorn
import yaml
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel

# When this worker imported the rulebook. Compared against lumen_bridge file
# mtimes so a rule edited after startup is reported as stale rather than
# silently ignored - the reloader used to handle this, but restarting mid-build
# destroyed the running builds it was meant to help.
_STARTED_AT = time.time()

# ── Paths ────────────────────────────────────────────────────
BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "db" / "jobs.db"
CONFIG_PATH = BASE_DIR / "config.yaml"
PROFILE_PATH = BASE_DIR / "profile.txt"
# The base CV lives in the workspace, not in Lumen/. Pointing this at BASE_DIR
# meant the Settings page's YAML editor read a file that was never there and a
# save dropped a stray copy inside Lumen/ that nothing else ever read.
YAML_PATH = BASE_DIR.parent / os.getenv("BASE_YAML_NAME", "Candidate_Name_CV.yaml")
ENV_PATH = BASE_DIR / ".env"
OUTPUT_DIR = BASE_DIR / "output"

# The Resume workspace sits one level above Lumen/ and owns the resume rules.
WORKSPACE = BASE_DIR.parent
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

load_dotenv(ENV_PATH)

# ── FastAPI app ──────────────────────────────────────────────
app = FastAPI(title="Lumen Job Dashboard API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def _no_store(request, call_next):
    """Every response reports live state, so none of it may be cached.

    Sending no Cache-Control at all leaves a GET *heuristically* cacheable, and
    browsers take that offer: the dashboard's 30s poll fired on schedule but the
    request never left the machine, so the job count and average score sat
    frozen at whatever they were when the tab was opened. The client now also
    sends `cache: "no-store"`, but saying it here as well means anything else
    that talks to this API - a proxy, a second tab, curl - gets the same
    guarantee without having to know to ask.
    """
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    return response


# ── Pydantic models ─────────────────────────────────────────
class ApplyBody(BaseModel):
    title: str
    company: str
    url: str
    source_job_id: str
    # The resume this was applied with, when the caller knows it. The Generate
    # page ticks a duplicate posting straight after building for it, and without
    # this the applied row would not say which resume went out.
    resume_slug: str = ""


class DismissBody(BaseModel):
    """Dismissing a posting from the board, where no resume need exist yet."""
    title: str
    company: str
    url: str
    source_job_id: str
    reason: Optional[str] = None


class GenerateResumeBody(BaseModel):
    title: str
    company: str
    location: str
    url: str
    description: str
    assessment: Optional[str] = None   # optional senior recruiter notes up front
    # "auto" retargets the closest existing workspace resume, "off" writes
    # fresh, or pass a slug to start from a specific one.
    base: Optional[str] = None


class ReviseResumeBody(BaseModel):
    slug: str
    assessment: str


class ExtractBody(BaseModel):
    description: str


class ProfileBody(BaseModel):
    content: str


class YamlBody(BaseModel):
    content: str


class KeysBody(BaseModel):
    """Credentials from the Settings page.

    The UI sends lowercase names (`azure_api_key`) while `.env` uses the
    canonical variable names (`AZURE_OPENAI_API_KEY`). Both are accepted: for a
    while only the uppercase form was declared here, so every save from the UI
    returned 200 and wrote nothing at all.

    Endpoint and deployment are configuration, not secrets, so they are routed
    to config.yaml rather than .env.

    OPENAI_API_KEY is deliberately NOT accepted. Only two legacy scripts read
    it, and there it takes priority over Azure - so setting it would silently
    divert them off the working Azure deployment to api.openai.com.
    """
    model_config = {"extra": "allow"}

    AZURE_OPENAI_API_KEY: Optional[str] = None
    APIFY_TOKEN: Optional[str] = None
    ADZUNA_APP_ID: Optional[str] = None
    ADZUNA_APP_KEY: Optional[str] = None

    azure_api_key: Optional[str] = None
    apify_token: Optional[str] = None
    adzuna_id: Optional[str] = None
    adzuna_key: Optional[str] = None

    azure_endpoint: Optional[str] = None
    azure_deployment: Optional[str] = None


# UI field name -> the .env variable it actually sets.
ENV_KEY_ALIASES = {
    "azure_api_key": "AZURE_OPENAI_API_KEY",
    "apify_token": "APIFY_TOKEN",
    "adzuna_id": "ADZUNA_APP_ID",
    "adzuna_key": "ADZUNA_APP_KEY",
}
ENV_KEYS = set(ENV_KEY_ALIASES.values())


# ── DB helpers ───────────────────────────────────────────────
def get_db() -> sqlite3.Connection:
    # sqlite will create the file but not its folder, so on a fresh checkout
    # every jobs/stats/applied endpoint returned 500 with "unable to open
    # database file" until a scrape happened to create db/ first.
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    # Wait for a writer instead of failing in front of the user.
    #
    # The default timeout is 5 seconds and the default journal mode locks
    # readers out for the whole of a write transaction, so while the ranker was
    # checkpointing, every dashboard request returned HTTP 500 "database is
    # locked". WAL (set below, and a persistent property of the file) lets
    # readers work straight through a write; the timeout covers the brief
    # exclusive moments WAL still needs.
    conn = sqlite3.connect(str(DB_PATH), timeout=30)
    conn.row_factory = sqlite3.Row
    # busy_timeout ONLY. It is a per-connection setting and needs no lock.
    #
    # `PRAGMA journal_mode=WAL` was here too, and that one has to take a lock on
    # the database to change the mode - even when the mode is already WAL and
    # nothing will change. With the ranker committing continuously, every
    # request queued behind that writer before it could read anything: /api/stats
    # went from 0.34s to 4.4s and the whole dashboard felt broken. The journal
    # mode is a persistent property of the FILE, so it is set once at startup
    # (see _set_journal_mode) rather than re-asserted on every request.
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def _set_journal_mode() -> None:
    """Put the jobs database into WAL, once, at startup.

    WAL lets readers work straight through a write. Without it a writer locks
    readers out completely and the dashboard returns "database is locked"; with
    it re-asserted per request, readers instead queue behind the writer for the
    lock the pragma itself needs. Once, here, is the only correct place.
    """
    try:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(DB_PATH), timeout=30)
        try:
            mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            if (mode or "").lower() != "wal":
                conn.execute("PRAGMA journal_mode=WAL")
        finally:
            conn.close()
    except sqlite3.Error as e:
        print(f"[server] could not set journal mode: {e}")


_set_journal_mode()


def ensure_jobs_table(conn: sqlite3.Connection):
    """The scraper owns this table; create an empty one so the UI works before
    the first pipeline run instead of 500ing on "no such table: jobs".

    This MUST stay identical to src/save_to_sqlite.init_db. It did not: the stub
    declared `score`/`reason` and omitted `posted_at`, `normalized_key` and
    `status`. Opening the dashboard before the first scrape therefore created a
    table of the wrong shape, and because the scraper only issues CREATE TABLE
    IF NOT EXISTS, every later run died on "table jobs has no column named
    posted_at" - the whole pipeline could fetch thousands of jobs and never save
    one. The server's own queries already read ai_score/ai_reason, so the stub
    disagreed even with the code beside it.
    """
    conn.execute(
        """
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
        """
    )
    # Repair databases already carrying the wrong shape.
    existing = {row[1] for row in conn.execute("PRAGMA table_info(jobs)").fetchall()}
    for col, ddl in [
        ("posted_at", "TEXT"), ("normalized_key", "TEXT"),
        ("status", "TEXT DEFAULT 'new'"), ("run_date", "TEXT"),
        ("ai_score", "REAL"), ("ai_reason", "TEXT"),
        ("is_top_pick", "INTEGER DEFAULT 0"), ("dismissed", "INTEGER DEFAULT 0"),
    ]:
        if col not in existing:
            conn.execute(f"ALTER TABLE jobs ADD COLUMN {col} {ddl}")
    conn.commit()


def ensure_applied_jobs_table(conn: sqlite3.Connection):
    ensure_jobs_table(conn)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS applied_jobs (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            source_job_id   TEXT UNIQUE,
            title           TEXT,
            company         TEXT,
            url             TEXT,
            applied_at      TEXT,
            description     TEXT,
            platform        TEXT,
            status          TEXT,
            error           TEXT,
            resume_slug     TEXT
        )
        """
    )
    # `description` feeds filter_jobs.posting_fingerprint, which is how an
    # application is recognised when the same opening is re-listed later under a
    # different URL. Without the body stored, only the URL and source id can
    # match and a re-post slips back into the results.
    existing = {row[1] for row in conn.execute("PRAGMA table_info(applied_jobs)")}
    # `resume_slug` is what lets the applied view show the PDF that was actually
    # sent, rather than only the posting link.
    for col, ddl in [("description", "TEXT"), ("platform", "TEXT"),
                     ("status", "TEXT"), ("error", "TEXT"),
                     ("resume_slug", "TEXT")]:
        if col not in existing:
            conn.execute(f"ALTER TABLE applied_jobs ADD COLUMN {col} {ddl}")
    conn.commit()


def ensure_dismissed_table(conn: sqlite3.Connection):
    """Resumes deliberately passed over: overqualified, wrong domain, not wanted.

    Kept apart from applied_jobs because they mean opposite things. Merging them
    would either hide a dismissal inside the applied count - inflating the one
    number that has to stay true - or leave dismissed rows sitting in the
    Resumes list forever, which is the clutter this exists to remove.

    A dismissal is reversible, so the row carries a reason and a timestamp
    rather than deleting anything. Nothing on disk is touched: the YAML and PDF
    stay exactly where they are, in case the decision is reconsidered.
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS dismissed_resumes (
            slug          TEXT PRIMARY KEY,
            url           TEXT,
            title         TEXT,
            company       TEXT,
            reason        TEXT,
            dismissed_at  TEXT
        )
        """
    )
    conn.commit()


# ── Config helpers ───────────────────────────────────────────
def load_config() -> dict:
    if CONFIG_PATH.exists():
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    return {}


def _ranker_min_score() -> float:
    """The score at or above which ai_ranker considers a job a candidate.

    Read from config.yaml rather than hardcoded, so moving the bar in the UI
    moves the reported average with it instead of silently disagreeing.
    """
    try:
        return float((load_config().get("ai_ranking") or {}).get("min_score", 5))
    except (TypeError, ValueError):
        return 5.0


def _merge_preserving_comments(document, cfg: dict):
    """Copy `cfg` into a ruamel document, touching only what actually changed.

    Reassigning a key detaches the comments ruamel binds to that node, so an
    unchanged key must be left completely alone. Nested maps are merged rather
    than replaced: assigning a whole `azure_openai:` block would drop the
    comments sitting on its individual lines the first time a key was saved.
    """
    for key, value in cfg.items():
        current = document.get(key) if hasattr(document, "get") else None
        if isinstance(value, dict) and isinstance(current, dict):
            _merge_preserving_comments(current, value)
        elif key not in document or document[key] != value:
            document[key] = value

    for key in [k for k in document if k not in cfg]:
        del document[key]


def save_config(cfg: dict):
    """Write config.yaml, preserving the comments that document each setting.

    A plain yaml.dump strips every comment, so saving once from the UI would
    wipe the explanations of what each category and filter does. ruamel's
    round-trip loader keeps them; it falls back to yaml.dump if unavailable.
    """
    try:
        from ruamel.yaml import YAML

        ruamel = YAML()
        ruamel.preserve_quotes = True
        ruamel.width = 4096
        if CONFIG_PATH.exists():
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                document = ruamel.load(f) or {}
            _merge_preserving_comments(document, cfg)
        else:
            document = cfg
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            ruamel.dump(document, f)
        return
    except Exception:
        pass

    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        yaml.dump(cfg, f, allow_unicode=True, sort_keys=False, default_flow_style=False)


def deep_merge(base: dict, overrides: dict) -> dict:
    """Recursively merge overrides into base."""
    merged = dict(base)
    for key, value in overrides.items():
        if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


# ═════════════════════════════════════════════════════════════
#  ENDPOINTS
# ═════════════════════════════════════════════════════════════


# ── GET /api/jobs ────────────────────────────────────────────
@app.get("/api/jobs")
def get_jobs(top_n: Optional[int] = None, include_description: bool = False):
    conn = get_db()
    ensure_applied_jobs_table(conn)
    try:
        # Every scrape, not just the most recent one. Scoping the board to
        # MAX(run_date) meant each new run hid the previous run's jobs, so the
        # store could grow to thousands while the dashboard still showed only
        # the last batch - the same truncation the dedupe cap used to apply,
        # one layer up. Jobs are only ever removed by being applied to or
        # dismissed.
        #
        # Anything already applied to drops out of the board, whether the tick
        # was pressed on the dashboard or on the resume. Filtering here rather
        # than deleting the job row keeps the scrape intact and makes both
        # entry points behave identically without either one having to know
        # about the other.
        # A dismissal is a decision not to apply, and it has to reach the board
        # for the same reason a tick does. Dismissing from the Resumes page took
        # the resume out of that list but left the posting sitting on the
        # dashboard, so a job already decided against kept being offered - and
        # kept being counted in the totals the dashboard reports.
        ensure_dismissed_table(conn)
        # The `dismissed` COLUMN and the `dismissed_resumes` TABLE are two
        # different removal paths and the board has to honour both. It honoured
        # only the table, so a job hidden by setting the column - which is what
        # a bulk removal does, e.g. the 44 postings that explicitly refuse visa
        # sponsorship - stayed on the board and stayed in the totals. Writing a
        # flag nothing reads looks exactly like a successful removal.
        not_applied = """
            WHERE url NOT IN (SELECT url FROM applied_jobs WHERE url != '')
            AND source_job_id NOT IN
                (SELECT source_job_id FROM applied_jobs WHERE source_job_id != '')
            AND url NOT IN (SELECT url FROM dismissed_resumes WHERE url != '')
            AND COALESCE(dismissed, 0) = 0
        """

        if top_n:
            rows = conn.execute(
                f"""
                SELECT * FROM jobs
                {not_applied} AND ai_score IS NOT NULL
                ORDER BY COALESCE(tier_rank, 2) ASC,
                         COALESCE(h1b_friendly, 0) DESC,
                         ai_score DESC, run_date DESC
                LIMIT ?
                """,
                (top_n,),
            ).fetchall()
        else:
            rows = conn.execute(
                f"""
                SELECT * FROM jobs
                {not_applied}
                ORDER BY COALESCE(tier_rank, 2) ASC,
                         COALESCE(h1b_friendly, 0) DESC,
                         ai_score DESC, run_date DESC
                """
            ).fetchall()

        out = [dict(r) for r in rows]

        # Does this posting already have a resume, and where is its PDF?
        #
        # Built as ONE bulk map rather than a lookup per row: the board sends up
        # to 3,000 jobs, and slug_for_job hits the resume store each time.
        # Matching is by URL first and slug second for the same reason the
        # backlog builder is - several postings of one role at one company share
        # a slug and therefore share a resume, so a URL-only check reports
        # "not built" for jobs that are perfectly well covered.
        resumes = _resume_index()
        for row in out:
            record = resumes["by_url"].get(row.get("url") or "")
            if record is None:
                record = resumes["by_slug"].get(_slug_for_row(row))
            row["resume_slug"] = record["slug"] if record else None
            row["resume_match_score"] = record.get("match_score") if record else None
            row["has_resume"] = record is not None

        if not include_description:
            # 17 of this response's 18 MB is job descriptions, and nothing in
            # the UI reads one from the list - the Jobs page renders title,
            # company, score and location, and the build path reads the posting
            # from the database directly. Sending the full text of 3,000
            # postings to draw a table was the largest payload in the app.
            # Opt back in with include_description=true.
            for row in out:
                row.pop("description", None)
        return out
    finally:
        conn.close()


#: How much of the SHORTER body must appear in the longer one for the two to be
#: called the same opening. Containment, not the Jaccard ratio dedupe uses.
#:
#: dedupe_jobs.same_posting asks "are these two scraped rows interchangeable",
#: and answers with intersection-over-UNION at 0.85 - correctly strict, because
#: getting it wrong there silently merges two real openings. This question is
#: different: a JD pasted from LinkedIn is usually an EXCERPT of the stored
#: body, and an excerpt is penalised twice over by union-based overlap - a
#: verbatim 1,200-character paste of a 5,000-character posting scores about
#: 0.24 and was not recognised at all.
#:
#: Containment against the shorter side is the right shape for that, and the
#: consequence of a false positive here is only a warning the user can wave
#: past with "Generate only" - not a lost posting.
_SAME_OPENING_CONTAINMENT = 0.6

#: What the warning card needs to describe the matched posting.
_MATCH_COLUMNS = ("id, source, company, title, location, url, description, "
                  "ai_score, ai_reason, posted_at, easy_apply")


@lru_cache(maxsize=1)
def _dedupe_module():
    """The scraper's dedupe helpers, imported once.

    This was `sys.path.insert(...)` plus an import INSIDE the request handler,
    so every call pushed another copy of src/ onto sys.path. The list grows
    without bound and every import in the process - this one included - walks
    more of it each time, which is a cost paid by the whole server for the
    lifetime of the run, not just by this endpoint.
    """
    src = str(Path(__file__).resolve().parent.parent / "src")
    if src not in sys.path:
        sys.path.insert(0, src)
    import dedupe_jobs

    return dedupe_jobs


def _same_opening(pasted: set, stored: set) -> bool:
    """Do these two bodies describe the same posting, given company and title match?"""
    if not pasted or not stored:
        # One side is a stub or was left blank; company+title already agreed and
        # there is no text to contradict it.
        return True
    shorter = min(len(pasted), len(stored))
    return len(pasted & stored) / shorter >= _SAME_OPENING_CONTAINMENT


# ── build pause, held by the Generate page ───────────────────
class HoldBody(BaseModel):
    #: Refreshed by the page while it is in use, so a closed tab expires the
    #: hold instead of pausing the backlog for the rest of the night.
    seconds: int = 300
    reason: str = "generate page"


@app.post("/api/build-pause/hold")
def hold_build_pause(body: HoldBody):
    """Stop the backlog starting NEW resumes while someone is working here.

    A resume already building always finishes - the batch only checks this
    between jobs, so nothing is interrupted half way and nothing can be
    corrupted. What it buys is the Azure quota: the batch runs twelve builds at
    a time and a single interactive build is six to eight sequential model
    calls, so with the batch working, every one of those calls queues. That is
    the difference between a five-to-ten minute wait and a one-to-two minute
    one, and it is the person at the screen who pays it.
    """
    from lumen_bridge import render_budget
    until = render_budget.hold_interactive(body.seconds, body.reason)
    return {"ok": True, "until": until, **render_budget.interactive_hold_status()}


@app.post("/api/build-pause/release")
def release_build_pause():
    from lumen_bridge import render_budget
    render_budget.release_interactive()
    return {"ok": True, **render_budget.interactive_hold_status()}


@app.get("/api/build-pause")
def get_build_pause():
    from lumen_bridge import render_budget
    return render_budget.interactive_hold_status()


# ── POST /api/jobs/match-active ──────────────────────────────
class MatchActiveBody(BaseModel):
    title: str = ""
    company: str = ""
    location: str = ""
    url: str = ""
    description: str = ""


@app.post("/api/jobs/match-active")
def match_active_job(body: MatchActiveBody):
    """Is this pasted posting already an ACTIVE job on the board?

    The Generate page is also fed jobs found on LinkedIn directly, and those are
    frequently ones the scraper already holds - so building from a paste would
    quietly produce a second resume for a posting already queued.

    ACTIVE only. A job that was applied to, dismissed by hand, or barred by the
    ranker is not a duplicate worth interrupting for: the pipeline has already
    had its say, and re-raising it would make the warning noise rather than
    signal. Same exclusions the board itself uses.

    Identity, not text. A JD copied out of LinkedIn is never byte-identical to
    the scraped copy, so matching runs on the normalised company+title key that
    cross-run dedupe already relies on, confirmed by body overlap when both
    sides carry a real description.
    """
    dd = _dedupe_module()

    incoming = {"company": body.company, "title": body.title,
                "description": body.description}
    key = dd.make_normalized_key(incoming)
    body_tokens = dd._body_tokens(body.description)

    conn = get_db()
    try:
        ensure_applied_jobs_table(conn)
        ensure_dismissed_table(conn)
        active = """
            WHERE url NOT IN (SELECT url FROM applied_jobs WHERE url != '')
              AND source_job_id NOT IN
                  (SELECT source_job_id FROM applied_jobs WHERE source_job_id != '')
              AND url NOT IN (SELECT url FROM dismissed_resumes WHERE url != '')
              AND COALESCE(dismissed, 0) = 0
        """
        # A pasted URL is proof on its own - no need to agree on wording.
        if (body.url or "").strip():
            hit = conn.execute(
                f"SELECT {_MATCH_COLUMNS} FROM jobs {active} AND url = ? LIMIT 1",
                (body.url.strip(),),
            ).fetchone()
            if hit:
                return {"match": dict(hit), "matched_on": "url"}

        # Identity first, bodies second. Descriptions are ~17MB across the
        # board, and pulling all of them to compare against one paste made this
        # a 2.2s wait in front of every Generate press. Company and title are
        # tiny, and only the handful of rows that share them can possibly match,
        # so the bodies are fetched for those alone.
        candidates = [
            row["id"] for row in conn.execute(
                f"SELECT id, company, title FROM jobs {active}"
            ).fetchall()
            # Recomputed on BOTH sides, never read from the normalized_key
            # column. Stored keys were written by whichever version of
            # make_normalized_key was current at scrape time, and the format has
            # changed - older rows carry a third location segment the function
            # no longer emits, so a stored key and a fresh one never compare
            # equal even for an identical posting. That silently defeated the
            # whole check for every job scraped before the change.
            if dd.make_normalized_key(dict(row)) == key
        ]
        for job_id in candidates:
            row = conn.execute(
                f"SELECT {_MATCH_COLUMNS} FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
            if row and _same_opening(body_tokens, dd._body_tokens(row["description"])):
                return {"match": dict(row), "matched_on": "company_title"}
    finally:
        conn.close()

    return {"match": None, "matched_on": None}


#: The resume index is rebuilt at most this often. /api/jobs is polled by two
#: pages, and reading ~2,800 resume rows on every poll is wasted work when the
#: set changes only as builds finish.
_RESUME_INDEX_TTL_S = 15.0
_resume_index_cache: Dict[str, Any] = {"at": 0.0, "value": None}
_resume_index_lock = threading.Lock()


def _slug_for_row(row: dict) -> str:
    """The resume slug this posting would build under."""
    try:
        from lumen_bridge import pipeline as bridge_pipeline
        return bridge_pipeline.slugify(row)
    except Exception:  # noqa: BLE001 - Lumen must run without the bridge
        return ""


def _resume_index() -> Dict[str, Dict[str, Any]]:
    """Resumes keyed by job URL and by slug, for "does this job have one".

    Two keys because neither alone is right. URL is exact but misses the case
    where several postings of one role at one company share a slug and
    therefore share a resume - that is 312 of the current board, and a URL-only
    check would tell the user those jobs were unbuilt. Slug alone would be
    enough, but the URL hit is the cheaper and more certain of the two.
    """
    now = time.time()
    with _resume_index_lock:
        cached = _resume_index_cache["value"]
        if cached is not None and now - _resume_index_cache["at"] < _RESUME_INDEX_TTL_S:
            return cached

    index: Dict[str, Dict[str, Any]] = {"by_url": {}, "by_slug": {}}
    try:
        from lumen_bridge import store as bridge_store
        for record in bridge_store.list_resumes(100000):
            slug = record.get("slug")
            if not slug:
                continue
            index["by_slug"][slug] = record
            url = record.get("url")
            if url:
                index["by_url"][url] = record
    except Exception:  # noqa: BLE001 - the board must render without the bridge
        pass

    with _resume_index_lock:
        _resume_index_cache["at"] = now
        _resume_index_cache["value"] = index
    return index


def _resume_backed_urls() -> set:
    """URLs of every job a resume has actually been built for.

    Used by /api/stats so a job whose verdict changed after its resume was
    written still counts toward the total. Returns an empty set if the bridge
    is unavailable - Lumen must run without it, and a missing resume store
    means "no resumes", not a broken stats endpoint.
    """
    try:
        from lumen_bridge import store as bridge_store
        return {
            r["url"] for r in bridge_store.list_resumes(100000)
            if r.get("url")
        }
    except Exception:  # noqa: BLE001 - stats must never 500 on the bridge
        return set()


# ── GET /api/stats ───────────────────────────────────────────
@app.get("/api/stats")
def get_stats(top_n: Optional[int] = None):
    conn = get_db()
    ensure_applied_jobs_table(conn)
    try:
        row = conn.execute("SELECT MAX(run_date) AS latest FROM jobs").fetchone()
        latest = row["latest"] if row else None

        if not latest:
            return {
                "total_jobs": 0,
                "avg_score": 0,
                "top_score": 0,
                "applied_count": 0,
                "last_run": None,
                "sources": {},
            }

        # "Total jobs" is the whole funnel: everything that was ever worth
        # acting on, whether or not it is still open.
        #
        # It used to count only what the board could show - open, unapplied,
        # undismissed rows - and that made the headline actively wrong. 2,568
        # resumes had been built but the total read 2,295, a number smaller than
        # the work already done, which cannot be right under any reading. Two
        # groups were being erased:
        #
        #   applied (81)   - applying to a job does not un-scrape it. These are
        #                    the successes; hiding them made the total fall every
        #                    time the search went well.
        #   barred but built (764) - ranked eligible, given a resume, then
        #                    re-judged under RULES_VERSION 2 and disqualified
        #                    after the fact. The resume exists on disk. A total
        #                    that omits them denies work that was really done.
        #
        # So a row counts if it is still open, OR was applied to, OR has a
        # resume built for it. What is excluded is only what never entered the
        # funnel: barred rows nobody ever built anything for.
        ensure_dismissed_table(conn)
        open_row = conn.execute(
            """
            SELECT COUNT(*) AS n FROM jobs
            WHERE url NOT IN (SELECT url FROM applied_jobs WHERE url != '')
              AND source_job_id NOT IN
                  (SELECT source_job_id FROM applied_jobs WHERE source_job_id != '')
              AND url NOT IN (SELECT url FROM dismissed_resumes WHERE url != '')
              AND COALESCE(dismissed, 0) = 0
            """
        ).fetchone()
        open_count = open_row["n"]

        # Barred rows that nonetheless have a resume, counted back in.
        built_urls = _resume_backed_urls()
        resurfaced = 0
        if built_urls:
            barred = conn.execute(
                """
                SELECT url FROM jobs
                WHERE COALESCE(dismissed, 0) = 1
                   OR url IN (SELECT url FROM dismissed_resumes WHERE url != '')
                """
            ).fetchall()
            resurfaced = sum(1 for r in barred if r["url"] and r["url"] in built_urls)

        applied_row = conn.execute("SELECT COUNT(*) AS cnt FROM applied_jobs").fetchone()
        total_jobs = open_count + applied_row["cnt"] + resurfaced

        # `avg_score` is the average over EVERY scored job, always.
        #
        # It used to be the average of the top `top_n` scores when the caller
        # passed one, and the dashboard passes top_n=25. With 42 jobs scoring a
        # perfect 10, the top 25 were all 10s, so the header read "average 10"
        # next to "top 10" - a number that was arithmetically correct and told
        # the reader nothing, since it could not fall below the best score. The
        # true average over 1,491 scored jobs at that moment was 5.7.
        # Averaged over QUALIFIED jobs only - those scoring at or above the
        # ranker's min_score, whether still on the board or already applied to.
        #
        # Averaging every scored row was the opposite overcorrection to the
        # top_n bug described above. ai_ranker writes a score for everything it
        # evaluates but only ranks >= min_score, so 1,139 of 2,943 rows were
        # jobs it had already rejected. Including them dragged the headline to
        # 5.39 while the jobs actually in contention averaged 7.19 - a number
        # that made the board look far weaker than it is.
        #
        # Applied jobs stay IN: applying to something does not make it stop
        # having qualified, and dropping them would make the average fall every
        # time a good job was acted on.
        min_score = _ranker_min_score()
        stats_row = conn.execute(
            """
            SELECT
                COALESCE(AVG(ai_score), 0) AS avg_score,
                COUNT(*) AS qualified_count
            FROM jobs
            WHERE ai_score IS NOT NULL
              AND ai_score >= ?
              AND COALESCE(dismissed, 0) = 0
            """,
            (min_score,),
        ).fetchone()
        avg_score = round(stats_row["avg_score"], 2)
        qualified_count = stats_row["qualified_count"]

        # Dismissed rows excluded, like every other number on this header.
        # Without it the headline "top score" could be a job the board refuses
        # to show - a 10/10 the reader cannot find anywhere beneath it.
        top_row = conn.execute(
            "SELECT COALESCE(MAX(ai_score), 0) AS top_score FROM jobs "
            "WHERE ai_score IS NOT NULL AND COALESCE(dismissed, 0) = 0"
        ).fetchone()
        top_score = top_row["top_score"]

        # Kept as its own field for anyone who genuinely wants the shortlist's
        # average - named so it cannot be mistaken for the overall one.
        avg_top_n = None
        if top_n:
            score_rows = conn.execute(
                """
                SELECT ai_score FROM jobs
                WHERE ai_score IS NOT NULL
                  -- Same exclusion as top_score and the board: a "shortlist"
                  -- averaging jobs that were barred is not a shortlist of
                  -- anything the reader can act on.
                  AND COALESCE(dismissed, 0) = 0
                ORDER BY ai_score DESC
                LIMIT ?
                """,
                (top_n,),
            ).fetchall()
            scores = [r["ai_score"] for r in score_rows]
            avg_top_n = round(sum(scores) / len(scores), 2) if scores else 0

        # Same board filter as open_count above. Without it the per-source
        # numbers counted applied, dismissed and no-sponsorship rows, so the
        # breakdown summed to every row ever stored while the headline total
        # counted only what the board shows - two numbers on one screen that
        # could never agree, and the breakdown was the misleading one.
        source_rows = conn.execute(
            """
            SELECT source, COUNT(*) AS cnt
            FROM jobs
            WHERE url NOT IN (SELECT url FROM applied_jobs WHERE url != '')
              AND source_job_id NOT IN
                  (SELECT source_job_id FROM applied_jobs WHERE source_job_id != '')
              AND url NOT IN (SELECT url FROM dismissed_resumes WHERE url != '')
              AND COALESCE(dismissed, 0) = 0
            GROUP BY source
            """
        ).fetchall()

        sources = {r["source"]: r["cnt"] for r in source_rows}

        return {
            "total_jobs": total_jobs,
            # What the board beneath the header can actually show. Reported
            # separately so the two can differ honestly rather than forcing the
            # headline to shrink to the board's size.
            "open_count": open_count,
            # Barred after a resume was already built for them - the gap between
            # the funnel and the board, named so it is explainable.
            "built_but_barred": resurfaced,
            "avg_score": avg_score,
            # How many jobs that average is over. Without it the figure is not
            # interpretable - 7.19 over 1,895 and 7.19 over 12 read identically.
            "qualified_count": qualified_count,
            "min_score": min_score,
            "avg_top_n": avg_top_n,
            "top_score": top_score,
            "applied_count": applied_row["cnt"],
            "last_run": latest,
            "sources": sources,
        }
    finally:
        conn.close()


# ── GET /api/applied ─────────────────────────────────────────
@app.get("/api/applied")
def get_applied():
    conn = get_db()
    ensure_applied_jobs_table(conn)
    try:
        rows = conn.execute(
            "SELECT * FROM applied_jobs ORDER BY applied_at DESC"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _resume_slug_for(url, title, company) -> str:
    """The slug of the resume built for this posting, or "" if none was built.

    Stored on the applied row so the Applied view can offer the exact PDF that
    was sent. Looked up here rather than passed in, so every caller - dashboard
    tick, resumes tick, auto-apply - records it without changing its payload.
    """
    try:
        from lumen_bridge import store as bridge_store
        return bridge_store.slug_for_job(url or "", title or "", company or "") or ""
    except Exception:
        return ""


def _backfill_resume_slugs(conn: sqlite3.Connection) -> None:
    """Attach resumes to applied rows written before slugs were recorded.

    One pass over the resume table in memory, not a lookup per row, and it only
    considers rows that are still unlinked - so once the backlog is filled this
    is a single indexed SELECT that returns nothing.
    """
    try:
        rows = conn.execute(
            "SELECT id, url, title, company FROM applied_jobs "
            "WHERE resume_slug IS NULL OR resume_slug = ''"
        ).fetchall()
        if not rows:
            return
        from lumen_bridge import store as bridge_store
        built = bridge_store.list_resumes(2000)
        by_url = {r["url"]: r["slug"] for r in built if r.get("url")}
        by_role = {(str(r.get("title", "")).lower(), str(r.get("company", "")).lower()):
                   r["slug"] for r in built}
        for row in rows:
            slug = by_url.get(row["url"]) or by_role.get(
                (str(row["title"] or "").lower(), str(row["company"] or "").lower())
            )
            if slug:
                conn.execute("UPDATE applied_jobs SET resume_slug = ? WHERE id = ?",
                             (slug, row["id"]))
        conn.commit()
    except Exception:
        pass          # a missing bridge must never break the applied view


def _record_applied(conn: sqlite3.Connection, source_job_id, title, company, url,
                    resume_slug: str | None = None) -> None:
    """Write one applied row, carrying the posting body across with it.

    The body is looked up from `jobs` rather than taken from the request, so no
    caller has to change and the stored copy is the same text the scrape saw.
    filter_jobs fingerprints it to recognise this opening when a board re-lists
    it later under a fresh URL.
    """
    description = ""
    try:
        row = conn.execute(
            "SELECT description FROM jobs WHERE (source_job_id = ? AND source_job_id != '') "
            "OR url = ? LIMIT 1",
            (source_job_id or "", url or ""),
        ).fetchone()
        if row and row[0]:
            description = row[0]
    except Exception:
        pass
    slug = resume_slug or _resume_slug_for(url, title, company)
    # source_job_id is the UNIQUE key. A resume-side tick has no scrape id, and
    # inserting "" would collide with every other id-less row - one apply would
    # swallow the next. The URL is a real identity for those.
    source_job_id = source_job_id or url or f"slug:{slug}"
    conn.execute(
        """
        INSERT INTO applied_jobs
            (source_job_id, title, company, url, applied_at, description,
             status, resume_slug)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(source_job_id) DO UPDATE SET
            -- Re-ticking an already-applied job must never blank fields that
            -- the first click (or auto-apply) filled in, and must not overwrite
            -- a status auto-apply established.
            url        = COALESCE(NULLIF(excluded.url, ''), applied_jobs.url),
            description  = COALESCE(NULLIF(excluded.description, ''), applied_jobs.description),
            resume_slug  = COALESCE(NULLIF(excluded.resume_slug, ''), applied_jobs.resume_slug)
        """,
        (source_job_id, title, company, url, datetime.now().isoformat(), description,
         "submitted", slug),
    )


# ── POST /api/apply ──────────────────────────────────────────
@app.post("/api/apply")
def apply_job(body: ApplyBody):
    conn = get_db()
    ensure_applied_jobs_table(conn)
    try:
        _record_applied(conn, body.source_job_id, body.title, body.company, body.url,
                        body.resume_slug or None)
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


# ── POST /api/apply-all ─────────────────────────────────────
@app.post("/api/apply-all")
def apply_all(jobs: List[ApplyBody]):
    conn = get_db()
    ensure_applied_jobs_table(conn)
    try:
        count = 0
        for job in jobs:
            try:
                _record_applied(conn, job.source_job_id, job.title, job.company, job.url)
                count += 1
            except Exception:
                pass
        conn.commit()
        return {"ok": True, "count": count}
    finally:
        conn.close()


# ── POST /api/dismiss ────────────────────────────────────────
@app.post("/api/dismiss")
def dismiss_job(body: DismissBody):
    """Pass over a posting from the board. The opposite of applying to it.

    This used to write an applied_jobs row and then DELETE the job. Both halves
    were wrong. Recording a dismissal as an application inflated the one number
    on the dashboard that has to stay literally true - the applied count - and
    deleting the row made the decision unreversible while the identical decision
    taken on the Resumes page is a single click to undo. It also destroyed the
    scraped posting, so a later scrape would rediscover the job and offer it
    again as if it were new.

    Both entry points now write the same reversible row, and the board filters
    on it.
    """
    conn = get_db()
    try:
        ensure_dismissed_table(conn)
        conn.execute(
            """
            INSERT INTO dismissed_resumes (slug, url, title, company, reason, dismissed_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(slug) DO UPDATE SET
                reason       = excluded.reason,
                dismissed_at = excluded.dismissed_at
            """,
            # Dismissing from the board can happen before any resume exists, so
            # there may be no slug to key on. The URL identifies the posting in
            # that case and is what the board filter matches on anyway.
            (body.source_job_id or body.url or "", body.url or "",
             body.title or "", body.company or "",
             getattr(body, "reason", None) or "",
             datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")),
        )
        conn.commit()
        return {"ok": True, "dismissed": True}
    finally:
        conn.close()


# ── POST /api/auto-apply ────────────────────────────────────
@app.post("/api/auto-apply")
def auto_apply_jobs(dry_run: bool = False, source: Optional[str] = None):
    """Trigger auto-apply for Greenhouse/Ashby/Lever/Workday/SmartRecruiters/Workable/BambooHR jobs."""
    kwargs: Dict[str, Any] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NEW_CONSOLE

    cmd = [sys.executable, str(BASE_DIR / "src" / "auto_apply.py")]
    if dry_run:
        cmd.append("--dry-run")
    if source:
        cmd.extend(["--source", source])

    subprocess.Popen(cmd, cwd=str(BASE_DIR), **kwargs)
    mode = "dry-run" if dry_run else "live"
    return {"message": f"Auto-apply started ({mode})", "dry_run": dry_run, "source": source}


# ── GET /api/auto-apply/status ──────────────────────────────
@app.get("/api/auto-apply/status")
def auto_apply_status():
    """Return counts from applied_jobs grouped by status and platform."""
    conn = get_db()
    ensure_applied_jobs_table(conn)
    try:
        existing = {r[1] for r in conn.execute("PRAGMA table_info(applied_jobs)").fetchall()}
        if "platform" not in existing or "status" not in existing:
            total = conn.execute("SELECT COUNT(*) AS cnt FROM applied_jobs").fetchone()
            return {"total": total["cnt"], "by_status": {"submitted": total["cnt"]}, "by_platform": {}}

        status_rows = conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM applied_jobs GROUP BY status"
        ).fetchall()
        platform_rows = conn.execute(
            "SELECT platform, COUNT(*) AS cnt FROM applied_jobs WHERE platform != '' GROUP BY platform"
        ).fetchall()
        total = conn.execute("SELECT COUNT(*) AS cnt FROM applied_jobs").fetchone()

        return {
            "total": total["cnt"],
            "by_status": {r["status"]: r["cnt"] for r in status_rows},
            "by_platform": {r["platform"]: r["cnt"] for r in platform_rows},
        }
    finally:
        conn.close()


# ── GET /api/auto-apply/results ────────────────────────────
@app.get("/api/auto-apply/results")
def auto_apply_results(status: Optional[str] = None):
    """Return all applied_jobs with full details, optionally filtered by status."""
    conn = get_db()
    ensure_applied_jobs_table(conn)
    _backfill_resume_slugs(conn)
    try:
        existing = {r[1] for r in conn.execute("PRAGMA table_info(applied_jobs)").fetchall()}
        has_extra = "platform" in existing and "status" in existing and "error" in existing

        if has_extra:
            cols = ("source_job_id, title, company, url, applied_at, platform, "
                    "status, error, resume_slug")
            if status:
                rows = conn.execute(
                    f"SELECT {cols} FROM applied_jobs WHERE status = ? "
                    "ORDER BY applied_at DESC",
                    (status,),
                ).fetchall()
            else:
                rows = conn.execute(
                    f"SELECT {cols} FROM applied_jobs ORDER BY applied_at DESC"
                ).fetchall()
        else:
            rows = conn.execute(
                "SELECT source_job_id, title, company, url, applied_at FROM applied_jobs ORDER BY applied_at DESC"
            ).fetchall()

        return [dict(r) for r in rows]
    finally:
        conn.close()


# ── GET /api/resumes/list ───────────────────────────────────
@app.get("/api/resumes/list")
def list_resumes():
    """List rendered PDF resumes, from the workspace output folder."""
    try:
        from lumen_bridge import config as bridge_cfg
        resumes_dir = bridge_cfg.PDF_DIR
    except Exception:
        resumes_dir = BASE_DIR / "resumes"
    if not resumes_dir.exists():
        return []
    return sorted(
        [f.name for f in resumes_dir.iterdir() if f.suffix.lower() == ".pdf"],
        key=str.lower,
    )


# ── POST /api/auto-apply/single ───────────────────────────
class SingleApplyBody(BaseModel):
    url: str
    resume_name: str
    cover_letter_path: Optional[str] = None
    dry_run: bool = False


@app.post("/api/auto-apply/single")
def auto_apply_single(body: SingleApplyBody):
    """Apply to a single job by URL with a chosen resume."""
    import importlib.util

    # Resumes now render into the workspace output folder; fall back to Lumen's
    # own resumes/ so anything built before the bridge landed still resolves.
    candidates = [BASE_DIR / "resumes" / body.resume_name]
    try:
        from lumen_bridge import config as bridge_cfg
        candidates.insert(0, bridge_cfg.PDF_DIR / body.resume_name)
    except Exception:
        pass
    resume_path = next((p for p in candidates if p.exists()), None)
    if resume_path is None:
        raise HTTPException(status_code=400, detail=f"Resume not found: {body.resume_name}")

    import sys
    src_dir = str(BASE_DIR / "src")
    if src_dir not in sys.path:
        sys.path.insert(0, src_dir)

    spec = importlib.util.spec_from_file_location("auto_apply", BASE_DIR / "src" / "auto_apply.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    result = mod.single_apply(
        url=body.url,
        resume_path=str(resume_path),
        cover_letter_path=body.cover_letter_path or "",
        dry_run=body.dry_run,
    )
    return result


# ── GET /api/auto-apply/progress ────────────────────────────
@app.get("/api/auto-apply/progress")
def auto_apply_progress():
    """Return live progress from the currently running (or last) auto-apply."""
    progress_file = OUTPUT_DIR / "auto_apply_progress.json"
    if not progress_file.exists():
        return {"running": False, "total": 0, "current": 0, "results": []}
    try:
        with open(progress_file, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, IOError):
        return {"running": False, "total": 0, "current": 0, "results": []}


# ── POST /api/pipeline/run ───────────────────────────────────
@app.post("/api/pipeline/run")
def run_pipeline():
    conn = get_db()
    try:
        conn.execute("DELETE FROM jobs")
        conn.commit()
    finally:
        conn.close()

    kwargs: Dict[str, Any] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NEW_CONSOLE

    subprocess.Popen(
        [sys.executable, str(BASE_DIR / "src" / "run_pipeline.py")],
        cwd=str(BASE_DIR),
        **kwargs,
    )
    return {"message": "Pipeline started"}


# ── POST /api/resumes/build-all ──────────────────────────────
@app.post("/api/resumes/build-all")
def build_all_resumes(limit: Optional[int] = None):
    """Build a rules-compliant resume for every ranked job from the last run."""
    jobs_file = OUTPUT_DIR / "top25_jobs.json"
    if not jobs_file.exists():
        raise HTTPException(
            status_code=400,
            detail="No ranked jobs yet. Run the pipeline first.",
        )

    cmd = [sys.executable, str(BASE_DIR / "src" / "candidate_resume.py"),
           "--jobs-file", str(jobs_file)]
    if limit:
        cmd += ["--limit", str(limit)]

    kwargs: Dict[str, Any] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NEW_CONSOLE

    subprocess.Popen(cmd, cwd=str(BASE_DIR), **kwargs)
    return {"message": "Resume builder started (candidate rules)", "jobs_file": str(jobs_file)}


# ═════════════════════════════════════════════════════════════
#  RESUME PIPELINE (lumen_bridge)
#
#  Resume generation runs against the Resume workspace rulebook in AGENTS.md,
#  writes YAML into resumes/ and PDFs into rendercv_output/resumes/. A build
#  takes minutes (model calls plus a layout search), so it runs as a background
#  task the UI polls rather than a blocking request.
# ═════════════════════════════════════════════════════════════

_tasks: Dict[str, Dict[str, Any]] = {}
_tasks_lock = threading.Lock()

# _tasks lives in this worker's memory. If uvicorn's reloader restarts the
# worker mid-build the registry resets, every running task is orphaned, and the
# UI's next poll 404s on an id the server itself handed out - the button just
# stops with no error. Stamping the process identity lets that poll say so
# instead of reporting a generic "Unknown task id".
_WORKER_ID = uuid.uuid4().hex[:8]
_WORKER_STARTED_AT = datetime.now()


def _running_task_for(slug: str) -> Optional[str]:
    """A build in flight for this resume, if any.

    Two concurrent builds of the same slug write the same YAML and PDF paths and
    would clobber each other, so the second request is refused rather than
    silently producing a mixed result.
    """
    with _tasks_lock:
        for task_id, task in _tasks.items():
            if task["state"] == "running" and task.get("slug") == slug:
                return task_id
    return None


MAX_FINISHED_TASKS = 50


def _reap_finished() -> None:
    """Drop the oldest finished tasks so the registry cannot grow forever.

    Running tasks are never reaped - the UI is still polling them.
    """
    finished = [t for t in _tasks.values() if t["state"] != "running"]
    for task in sorted(finished, key=lambda t: t["started_at"])[:-MAX_FINISHED_TASKS]:
        _tasks.pop(task["id"], None)


def _new_task(kind: str, slug: Optional[str] = None) -> str:
    task_id = uuid.uuid4().hex[:12]
    with _tasks_lock:
        _reap_finished()
        _tasks[task_id] = {
            "id": task_id, "kind": kind, "slug": slug, "state": "running",
            "log": [], "result": None, "error": None,
            "started_at": datetime.now().isoformat(timespec="seconds"),
        }
    return task_id


def _task_log(task_id: str, message: str) -> None:
    with _tasks_lock:
        task = _tasks.get(task_id)
        if task is not None:
            task["log"].append(str(message))


def _finish_task(task_id: str, *, result=None, error=None) -> None:
    with _tasks_lock:
        task = _tasks.get(task_id)
        if task is not None:
            task["state"] = "failed" if error else "done"
            task["result"] = result
            task["error"] = error
            task["finished_at"] = datetime.now().isoformat(timespec="seconds")


def _run_in_background(task_id: str, fn) -> None:
    def runner():
        try:
            _finish_task(task_id, result=fn(lambda m: _task_log(task_id, m)))
        except Exception as exc:
            _task_log(task_id, f"ERROR: {type(exc).__name__}: {exc}")
            _finish_task(task_id, error=f"{type(exc).__name__}: {exc}",
                         result={"traceback": traceback.format_exc()[-2000:]})

    threading.Thread(target=runner, daemon=True).start()


def _strip_yaml(result: dict) -> dict:
    """The YAML body is on disk; keep API payloads small."""
    return {k: v for k, v in (result or {}).items() if k != "yaml"}


# ── POST /api/resumes/generate ───────────────────────────────
@app.post("/api/resumes/generate")
def generate_resume(body: GenerateResumeBody):
    """Start a tailored build. Returns a task id to poll."""
    from lumen_bridge import generate as bridge_generate
    from lumen_bridge import revise as bridge_revise
    from lumen_bridge import pipeline as bridge_pipeline

    job = {
        "title": body.title, "company": body.company,
        "location": body.location, "url": body.url,
        "description": body.description,
    }
    if not job["description"].strip():
        raise HTTPException(status_code=400, detail="The job description is empty.")

    slug = bridge_pipeline.slugify(job)
    in_flight = _running_task_for(slug)
    if in_flight:
        # ATTACH to the running build rather than refusing.
        #
        # This used to 409. That is technically accurate and practically
        # useless: the common way to hit it is to navigate away from a build in
        # progress, come back to a cleared form, and paste the same posting -
        # at which point an error message about a task id is exactly the wrong
        # answer, because the build the person wants is already running and
        # they have no way back to it.
        #
        # Returning the existing task id lets the UI resume polling it, so
        # re-submitting the same posting reconnects to the build instead of
        # being rejected by it. `already_running` tells the UI to say so rather
        # than claim it started something new.
        return {"task_id": in_flight, "state": "running", "slug": slug,
                "already_running": True}

    assessment = (body.assessment or "").strip()
    task_id = _new_task("generate", slug)

    base = (body.base or "").strip() or None

    def work(log):
        result = bridge_generate.generate_resume(job, log=log, base=base)
        # If the caller pasted a recruiter assessment up front, apply it now.
        if assessment:
            log("applying the supplied senior recruiter assessment")
            result = bridge_revise.revise_resume(slug, assessment, log=log)
        return _strip_yaml(result)

    _run_in_background(task_id, work)
    return {"task_id": task_id, "state": "running", "slug": slug}


# ── POST /api/resumes/revise ─────────────────────────────────
@app.post("/api/resumes/revise")
def revise_resume(body: ReviseResumeBody):
    """Apply a senior recruiter assessment to an already-generated resume."""
    from lumen_bridge import revise as bridge_revise
    from lumen_bridge import store as bridge_store

    if not body.assessment.strip():
        raise HTTPException(status_code=400, detail="The recruiter assessment is empty.")
    if not bridge_store.get_resume(body.slug):
        raise HTTPException(status_code=404, detail=f"No generated resume named {body.slug!r}.")

    in_flight = _running_task_for(body.slug)
    if in_flight:
        # Same reasoning as /api/resumes/generate above: hand back the running
        # task so the caller can watch it, rather than refusing the request.
        return {"task_id": in_flight, "state": "running", "slug": body.slug,
                "already_running": True}

    task_id = _new_task("revise", body.slug)
    _run_in_background(
        task_id,
        lambda log: _strip_yaml(bridge_revise.revise_resume(body.slug, body.assessment, log=log)),
    )
    return {"task_id": task_id, "state": "running", "slug": body.slug}


# ── GET /api/resumes/task/{task_id} ──────────────────────────
@app.get("/api/resumes/task/{task_id}")
def resume_task(task_id: str):
    with _tasks_lock:
        task = _tasks.get(task_id)
        if not task:
            # A well-formed id this worker never saw means the worker that issued
            # it is gone - almost always a reload restart that took the build with
            # it. Say that, so the next debugging round starts from the cause.
            age = (datetime.now() - _WORKER_STARTED_AT).total_seconds()
            if len(task_id) == 12 and age < 900:
                raise HTTPException(
                    status_code=404,
                    detail=(
                        f"Task {task_id} is not in this worker's registry, and this "
                        f"worker (id {_WORKER_ID}) only started {age:.0f}s ago. The "
                        f"server almost certainly restarted while the build was "
                        f"running, which abandons it. Check that a file under "
                        f"lumen_bridge/ was not written during the build, then "
                        f"re-run it."
                    ),
                )
            raise HTTPException(status_code=404, detail="Unknown task id.")
        return json.loads(json.dumps(task, default=str))


# ── GET /api/resumes/generated ───────────────────────────────
@app.get("/api/resumes/generated")
def list_generated_resumes(limit: int = 100_000, include_applied: bool = False,
                           include_dismissed: bool = False):
    """Every generated resume that has NOT been applied to yet.

    The default used to be 100, and the page asked for 400, so the list silently
    stopped growing once the store passed that - it read as "the count is stuck"
    while builds were completing normally. A cap here is a display bug, not a
    safeguard; the store is the size it is.

    Applied resumes are excluded, not merely ticked. Showing them here with a
    tick still left every applied resume in the list to scroll past, so the
    page could not answer the one question it exists to answer: what is left to
    apply to. A tick now moves the resume to Applied, which is the only place it
    appears. `include_applied=true` is kept for anything that genuinely wants
    the full store.
    """
    from lumen_bridge import store as bridge_store
    rows = bridge_store.list_resumes(limit)

    # Mark the ones already applied to, so the resumes list can show a tick
    # instead of offering the button a second time. Matched on slug first -
    # that is what a tick from this page records - then on URL, which covers a
    # tick pressed on the dashboard for the same posting.
    conn = get_db()
    try:
        ensure_applied_jobs_table(conn)
        ensure_dismissed_table(conn)
        applied = conn.execute(
            "SELECT resume_slug, url, applied_at FROM applied_jobs"
        ).fetchall()
        dismissed = {
            r["slug"]: {"reason": r["reason"], "dismissed_at": r["dismissed_at"]}
            for r in conn.execute(
                "SELECT slug, reason, dismissed_at FROM dismissed_resumes")
        }
    finally:
        conn.close()
    by_slug = {r["resume_slug"]: r["applied_at"] for r in applied if r["resume_slug"]}
    by_url = {r["url"]: r["applied_at"] for r in applied if r["url"]}
    out = []
    for row in rows:
        stamp = by_slug.get(row["slug"]) or by_url.get(row.get("url") or "")
        row["applied"] = stamp is not None
        row["applied_at"] = stamp
        dismissal = dismissed.get(row["slug"])
        row["dismissed"] = dismissal is not None
        row["dismissed_reason"] = dismissal["reason"] if dismissal else None
        row["dismissed_at"] = dismissal["dismissed_at"] if dismissal else None
        if stamp is not None and not include_applied:
            continue
        # A dismissed resume leaves the working list for the same reason an
        # applied one does: this page answers "what is left to decide on".
        if dismissal is not None and not include_dismissed:
            continue
        # The two absolute Windows paths are 31% of this response - 533 KB
        # across 2,310 rows - and the list renders neither of them. They are
        # read only from the per-resume detail call, which the page already
        # makes when a row is selected. Shipping them on every 30-second poll
        # is what made the refresh feel heavy.
        row.pop("pdf_path", None)
        row.pop("yaml_path", None)
        out.append(row)
    return out


# ── GET /api/resumes/generated/version ───────────────────────
@app.get("/api/resumes/generated/version")
def generated_resumes_version():
    """A cheap fingerprint of the resume list, for polling.

    The page refreshes itself every 30 seconds to watch a build progress, and
    each poll pulled the entire list - well over a megabyte - purely to discover
    that nothing had changed yet, then re-rendered every row from a new array.
    This answers the same question in a few dozen bytes, so the full fetch
    happens only when there is genuinely something new to show.
    """
    from lumen_bridge import store as bridge_store
    rows = bridge_store.list_resumes(100_000)
    newest = max((r.get("created_at") or "" for r in rows), default="")
    conn = get_db()
    try:
        ensure_applied_jobs_table(conn)
        ensure_dismissed_table(conn)
        decided = (
            conn.execute("SELECT COUNT(*) FROM applied_jobs").fetchone()[0]
            + conn.execute("SELECT COUNT(*) FROM dismissed_resumes").fetchone()[0]
        )
    finally:
        conn.close()
    # Decisions are included because applying to or dismissing a resume REMOVES
    # it from this list. A version built on the resume count alone would not
    # move when that happened, and the page would keep showing a row that is no
    # longer there.
    return {"count": len(rows), "newest": newest, "decided": decided}


# ── POST /api/resumes/applied/{slug} ─────────────────────────
class AskBody(BaseModel):
    question: str


_ASK_SYSTEM = (
    "You answer job-application questions on behalf of a candidate, using ONLY "
    "the resume and job description you are given.\n\n"
    "Rules:\n"
    "- Answer in ONE paragraph of plain prose. No bullet points, no headings, "
    "no bold, no lists, no preamble like 'Certainly' or 'Here is'.\n"
    "- Write as the candidate, in first person, in a natural human voice - the "
    "way a competent engineer writes in an application box. Not marketing "
    "copy, not a cover letter, no superlatives, no 'passionate about'.\n"
    "- Ground every claim in something actually on the resume. Name the real "
    "project, technology or outcome.\n"
    "- NEVER invent an employer, a duration, a metric, a credential or a "
    "technology that is not on the resume. If the resume cannot support an "
    "answer, say plainly what the candidate has done that is closest, rather "
    "than inventing what was asked for.\n"
    "- Keep it tight: roughly 60-140 words unless the question demands more.\n"
    "- Return only the paragraph itself."
)

# Used when the box contains more than one question. The single-question prompt
# above says "answer in ONE paragraph" and "return only the paragraph", so
# pasting three questions produced one blended answer addressing none of them
# properly - application forms ask several questions at once, so that is the
# normal case, not an edge case.
_ASK_SYSTEM_MULTI = (
    _ASK_SYSTEM.replace(
        "- Answer in ONE paragraph of plain prose.",
        "- The candidate has pasted SEVERAL questions. Answer EVERY one of them "
        "SEPARATELY, in the order given. Never merge two questions into one "
        "answer and never skip one.\n"
        "- Format each as the question on its own line prefixed 'Q: ', then the "
        "answer on the next line prefixed 'A: ', then a blank line.\n"
        "- Each individual answer is ONE paragraph of plain prose.",
    )
    .replace("- Return only the paragraph itself.",
             "- Return only those Q/A blocks, nothing before or after.")
)

# A question per line, or a numbered/bulleted list, or several sentences ending
# in '?'. Application forms use all three, often mixed.
_Q_SPLIT = re.compile(r"(?:\r?\n)+|(?<=\?)\s+(?=[A-Z0-9])")
_Q_BULLET = re.compile(r"^\s*(?:\d+[.)]|[-*•])\s*")


# A fragment is its own question if it ENDS like one or OPENS like one. Length
# is not the test: "Why us?" is seven characters and is a question, while
# "experience with distributed systems." is longer and is the tail of a wrapped
# line. Splitting on newlines alone made the second into a question of its own
# and answered it as if it had been asked.
_Q_OPENER = re.compile(
    r"^(?:why|what|what's|how|when|where|which|who|whom|whose|do|does|did|are|is|was|"
    r"were|can|could|would|will|should|have|has|tell|describe|explain|list|share|"
    r"walk|give|name|discuss|outline|summarise|summarize|provide)\b",
    re.I,
)


def _reads_as_question(fragment: str, was_listed: bool) -> bool:
    if was_listed:
        return True                       # an explicit list item is deliberate
    # A continuation, however it ends. "...at our company\nand what makes you a
    # fit?" ends in a question mark but opens with a conjunction, and a form
    # question is not written that way - it starts with a capital.
    if re.match(r"^(?:and|or|but|as well as|along with)\b", fragment, re.I):
        return False
    if fragment[:1].islower():
        return False
    return fragment.endswith("?") or bool(_Q_OPENER.match(fragment))


def split_questions(text: str) -> list[str]:
    """The distinct questions in a pasted block.

    Conservative by design: a fragment that does not read as a question is
    appended to the PREVIOUS one rather than promoted into its own, so a
    question wrapped across two lines stays one question. Over-splitting is the
    worse failure - it invents a question the form never asked and answers it.
    """
    parts: list[str] = []
    for raw in _Q_SPLIT.split(text or ""):
        stripped = (raw or "").strip()
        if not stripped:
            continue
        cleaned = _Q_BULLET.sub("", stripped).strip()
        if not cleaned:
            continue
        if parts and not _reads_as_question(cleaned, was_listed=cleaned != stripped):
            parts[-1] = f"{parts[-1]} {cleaned}"
        else:
            parts.append(cleaned)
    return parts or ([text.strip()] if (text or "").strip() else [])


@app.post("/api/resumes/ask/{slug}")
def ask_about_resume(slug: str, body: AskBody):
    """Answer an application question from this resume and its job description.

    Grounded in the resume that was actually built for this posting, so the
    answer matches what the employer will read rather than a generic profile.
    """
    from lumen_bridge import llm
    from lumen_bridge import store as bridge_store

    question = (body.question or "").strip()
    if not question:
        raise HTTPException(status_code=400, detail="Ask a question first.")

    record = bridge_store.get_resume(slug)
    if not record:
        raise HTTPException(status_code=404, detail=f"No resume for {slug}.")

    yaml_path = Path(record.get("yaml_path") or "")
    if not yaml_path.exists():
        raise HTTPException(status_code=404, detail="This resume's YAML is missing.")

    jd = (record.get("description") or "").strip()
    questions = split_questions(question)
    multi = len(questions) > 1
    if multi:
        asked = "\n".join(f"{i}. {q}" for i, q in enumerate(questions, 1))
        header = (f"{len(questions)} QUESTIONS FROM THE APPLICATION FORM - "
                  f"answer each one separately:\n{asked}")
    else:
        header = f"QUESTION FROM THE APPLICATION FORM:\n{questions[0]}"
    prompt = (
        f"{header}\n\n"
        f"ROLE: {record.get('title')} at {record.get('company')}\n\n"
        f"JOB DESCRIPTION:\n{jd[:6000] or '(not stored for this posting)'}\n\n"
        f"THE CANDIDATE'S RESUME FOR THIS ROLE:\n"
        f"{yaml_path.read_text(encoding='utf-8')[:14000]}"
    )
    try:
        answer = llm.ask_text(_ASK_SYSTEM_MULTI if multi else _ASK_SYSTEM, prompt)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Model call failed: {exc}") from exc
    if not answer:
        raise HTTPException(status_code=502, detail="The model returned nothing.")
    return {"ok": True, "slug": slug, "question": question, "answer": answer}


class DismissResumeBody(BaseModel):
    """Dismissing a built resume, which already carries its own posting details.

    Named apart from DismissBody because it used to reuse that name and quietly
    rebound it at module level. Only declaration order kept /api/dismiss bound
    to the right shape - moving either route would have swapped the two request
    schemas with nothing to signal it.
    """
    reason: Optional[str] = None


@app.post("/api/resumes/dismiss/{slug}")
def dismiss_resume(slug: str, body: Optional[DismissResumeBody] = None):
    """Pass over a resume without applying: overqualified, wrong domain, no.

    Nothing on disk is touched. The YAML and PDF stay exactly where they are,
    because a dismissal is a decision about the JOB, not a judgement that the
    resume was built wrongly - and the decision may be reversed.
    """
    from lumen_bridge import store as bridge_store

    record = bridge_store.get_resume(slug)
    if not record:
        raise HTTPException(status_code=404, detail=f"No resume for {slug}.")

    conn = get_db()
    try:
        ensure_dismissed_table(conn)
        conn.execute(
            """
            INSERT INTO dismissed_resumes (slug, url, title, company, reason, dismissed_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(slug) DO UPDATE SET
                reason       = excluded.reason,
                dismissed_at = excluded.dismissed_at
            """,
            (slug, record.get("url") or "", record.get("title") or "",
             record.get("company") or "", (body.reason if body else None) or "",
             datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")),
        )
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "slug": slug, "dismissed": True}


@app.delete("/api/resumes/dismiss/{slug}")
def undismiss_resume(slug: str):
    """Put a dismissed resume back into the working list."""
    conn = get_db()
    try:
        ensure_dismissed_table(conn)
        conn.execute("DELETE FROM dismissed_resumes WHERE slug = ?", (slug,))
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "slug": slug, "dismissed": False}


@app.get("/api/resumes/dismissed")
def list_dismissed_resumes():
    """Everything passed over, newest first, for the Not applying view."""
    conn = get_db()
    try:
        ensure_dismissed_table(conn)
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM dismissed_resumes ORDER BY dismissed_at DESC")]
    finally:
        conn.close()
    return rows


@app.post("/api/resumes/applied/{slug}")
def mark_resume_applied(slug: str):
    """Tick a resume as applied, from the resumes page.

    Writes the same applied_jobs row the dashboard tick writes, so a tick in
    either place removes the posting from the board and shows up in Applied.
    """
    from lumen_bridge import store as bridge_store
    record = bridge_store.get_resume(slug)
    if not record:
        raise HTTPException(status_code=404, detail=f"No generated resume named {slug!r}.")

    conn = get_db()
    ensure_applied_jobs_table(conn)
    try:
        row = conn.execute(
            "SELECT source_job_id FROM jobs WHERE url = ? LIMIT 1", (record["url"] or "",)
        ).fetchone()
        _record_applied(
            conn,
            row["source_job_id"] if row else "",
            record["title"], record["company"], record["url"],
            resume_slug=slug,
        )
        # Applying supersedes a dismissal. Left in place, the resume would be
        # counted in two views that contradict each other - "applied" and
        # "decided against" - and the Applied count is the one number that has
        # to stay true.
        ensure_dismissed_table(conn)
        conn.execute("DELETE FROM dismissed_resumes WHERE slug = ?", (slug,))
        conn.commit()
        return {"ok": True, "slug": slug, "url": record["url"]}
    finally:
        conn.close()


# ── GET /api/resumes/detail/{slug} ───────────────────────────
@app.get("/api/resumes/detail/{slug}")
def resume_detail(slug: str):
    from lumen_bridge import store as bridge_store
    record = bridge_store.get_resume(slug)
    if not record:
        raise HTTPException(status_code=404, detail=f"No generated resume named {slug!r}.")
    record["revisions"] = bridge_store.revision_history(slug)
    return record


# ── GET /api/resumes/review-packet/{slug} ────────────────────
@app.get("/api/resumes/review-packet/{slug}")
def resume_review_packet(slug: str):
    """Markdown to paste into Claude Code when writing the recruiter assessment."""
    from lumen_bridge import review_packet

    try:
        return {"slug": slug, "markdown": review_packet.build(slug)}
    except review_packet.UnknownResume as exc:
        raise HTTPException(status_code=404, detail=str(exc))


# ── GET /api/resumes/pdf/{slug} ──────────────────────────────
@app.get("/api/resumes/pdf/{slug}")
def resume_pdf(slug: str):
    from lumen_bridge import store as bridge_store
    record = bridge_store.get_resume(slug)
    if not record or not Path(record["pdf_path"]).exists():
        raise HTTPException(status_code=404, detail="PDF not found.")
    # `filename=` sets Content-Disposition: attachment, which makes the browser
    # offer a Save As for a file that already exists on this machine. Serving it
    # inline opens it in the viewer instead, which is what "Open PDF" means.
    return FileResponse(
        record["pdf_path"],
        media_type="application/pdf",
        headers={
            "Content-Disposition":
                f'inline; filename="{Path(record["pdf_path"]).name}"'
        },
    )


@app.get("/api/resumes/yaml/{slug}")
def resume_yaml(slug: str):
    """Serve a generated resume's YAML source, inline.

    The UI printed the path as plain text, which a browser cannot open - a
    file:// link from a web page is blocked - so the source was only reachable
    by copying the path into an editor by hand.
    """
    from lumen_bridge import store as bridge_store
    record = bridge_store.get_resume(slug)
    if not record or not Path(record["yaml_path"]).exists():
        raise HTTPException(status_code=404, detail="YAML not found.")
    return FileResponse(
        record["yaml_path"],
        media_type="text/plain; charset=utf-8",
        headers={
            "Content-Disposition":
                f'inline; filename="{Path(record["yaml_path"]).name}"'
        },
    )


# Editors to try, in order, when opening a resume source locally.
_EDITORS = ("cursor", "code")


@lru_cache(maxsize=None)
def _editor_path(editor: str) -> str | None:
    """Where `editor` lives, resolved once per server run.

    shutil.which was being called on every Open YAML press, for every candidate
    editor. On Windows a MISS is the expensive case: it walks every directory on
    PATH against every extension in PATHEXT before giving up, so an editor that
    is not installed cost a few hundred stat calls per click. The answer cannot
    change while the server is running.
    """
    return shutil.which(editor) or shutil.which(f"{editor}.cmd")


@app.post("/api/resumes/open/{slug}")
def open_resume_locally(slug: str, kind: str = "yaml"):
    """Open the already-generated file on this machine.

    Lumen runs on localhost against files it just wrote, so "open" should mean
    open - not download a second copy of a file that is already on disk. YAML
    goes to Cursor (falling back to VS Code, then the OS default); the PDF goes
    to the system PDF viewer.
    """
    from lumen_bridge import store as bridge_store

    if kind not in ("yaml", "pdf"):
        raise HTTPException(status_code=400, detail="kind must be 'yaml' or 'pdf'.")
    record = bridge_store.get_resume(slug)
    if not record:
        raise HTTPException(status_code=404, detail=f"No resume for {slug}.")
    target = Path(record[f"{kind}_path"])
    if not target.exists():
        raise HTTPException(status_code=404, detail=f"{target} no longer exists.")

    if kind == "yaml":
        for editor in _EDITORS:
            exe = _editor_path(editor)
            if not exe:
                continue
            try:
                subprocess.Popen([exe, str(target)], cwd=str(BASE_DIR.parent))
                return {"ok": True, "opened_with": editor, "path": str(target)}
            except OSError:
                continue

    try:
        os.startfile(str(target))            # noqa: S606 - local desktop app
    except AttributeError:                   # non-Windows
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        subprocess.Popen([opener, str(target)])
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Could not open: {exc}") from exc
    return {"ok": True, "opened_with": "system default", "path": str(target)}


class OpenUrlBody(BaseModel):
    url: str


@app.post("/api/open-external")
def open_external(body: OpenUrlBody):
    """Open a job posting in the desktop's real browser.

    A plain target="_blank" link opens wherever the page is being viewed, and
    inside Cursor's embedded browser that means a cramped panel in the editor
    rather than Chrome. Lumen runs on localhost, so the backend can hand the URL
    to the OS and let the default browser take it - which is the browser already
    open on the desktop.

    Local files still go through /api/resumes/open, which deliberately routes
    YAML to the editor; only postings come through here.
    """
    url = (body.url or "").strip()
    # Only real web links. Without this the endpoint would happily hand the OS a
    # file:// or a custom scheme and launch whatever is registered to it.
    if not url.lower().startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="Only http(s) URLs can be opened.")

    try:
        import webbrowser
        if webbrowser.open(url):
            return {"ok": True, "opened_with": "default browser"}
    except Exception:
        pass
    try:
        os.startfile(url)                    # noqa: S606 - local desktop app
    except AttributeError:                   # non-Windows
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        subprocess.Popen([opener, url])
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Could not open: {exc}") from exc
    return {"ok": True, "opened_with": "system default"}


# ═════════════════════════════════════════════════════════════
#  JOB CATEGORIES
#  One taxonomy (job_categories.yaml) drives both the search queries sent to
#  job boards and the title filter, so selecting a category works end to end.
#  Selecting a category pulls every subcategory beneath it.
# ═════════════════════════════════════════════════════════════

def _categories_module():
    src = str(BASE_DIR / "src")
    if src not in sys.path:
        sys.path.insert(0, src)
    import categories
    return categories


class CategorySelectionBody(BaseModel):
    job_categories: List[str] = []
    job_subcategories: List[str] = []
    extra_title_keywords: List[str] = []


@app.get("/api/categories")
def list_categories():
    """The full taxonomy plus what is currently selected."""
    categories = _categories_module()
    categories.reload()
    cfg = load_config()
    return {
        "catalog": categories.catalog(),
        "selected_categories": cfg.get("job_categories") or [],
        "selected_subcategories": cfg.get("job_subcategories") or [],
        "extra_title_keywords": cfg.get("extra_title_keywords") or [],
        "resolved": categories.summary(cfg),
    }


@app.put("/api/categories")
def update_categories(body: CategorySelectionBody):
    """Save the selection. Takes effect on the next pipeline run."""
    categories = _categories_module()
    cfg = load_config()
    cfg["job_categories"] = body.job_categories
    cfg["job_subcategories"] = body.job_subcategories
    cfg["extra_title_keywords"] = body.extra_title_keywords
    save_config(cfg)
    categories.reload()
    return {"ok": True, "resolved": categories.summary(cfg)}


@app.get("/api/categories/preview")
def preview_categories(job_categories: str = "", job_subcategories: str = ""):
    """What a selection would resolve to, without saving it."""
    categories = _categories_module()
    cfg = dict(load_config())
    if job_categories:
        cfg["job_categories"] = [c for c in job_categories.split(",") if c]
    if job_subcategories:
        cfg["job_subcategories"] = [c for c in job_subcategories.split(",") if c]
    return {
        "resolved": categories.summary(cfg),
        "search_keywords": categories.search_keywords(cfg),
        "title_keywords": categories.title_keywords(cfg),
    }


# ═════════════════════════════════════════════════════════════
#  BASE / REFERENCE RESUMES
#  The workspace already holds hundreds of hand-tuned role resumes; a new build
#  can cite them or start from the closest one.
# ═════════════════════════════════════════════════════════════

@app.get("/api/resumes/workspace")
def list_workspace_resumes(limit: int = 400):
    """Every existing workspace resume available as a base."""
    from lumen_bridge import reference

    return [
        {"slug": r.slug, "label": r.label, "company": r.company, "role": r.role,
         "path": str(r.path), "projects": len(r.content["projects"])}
        for r in reference.index()[:limit]
    ]


class SimilarBody(BaseModel):
    title: str = ""
    company: str = ""
    description: str
    top_n: int = 5


@app.post("/api/resumes/similar")
def similar_resumes(body: SimilarBody):
    """Which existing resumes best match this job description."""
    from lumen_bridge import reference

    job = {"title": body.title, "company": body.company, "description": body.description}
    return [
        {"slug": r.slug, "label": r.label, "score": score, "path": str(r.path)}
        for r, score in reference.find_similar(job, body.top_n)
    ]


# ── GET /api/resumes/rules-status ────────────────────────────
@app.get("/api/resumes/rules-status")
def rules_status():
    """Whether the bridge can actually run: paths, tooling, credentials."""
    try:
        from lumen_bridge import config as bridge_cfg
    except Exception as exc:
        return {"ready": False, "error": f"lumen_bridge import failed: {exc}"}

    azure = bridge_cfg.azure_settings()
    checks = {
        "workspace": str(bridge_cfg.WORKSPACE),
        "yaml_output_dir": str(bridge_cfg.RESUMES_DIR),
        "pdf_output_dir": str(bridge_cfg.PDF_DIR),
        "soundness_checker": bridge_cfg.SOUNDNESS_CHECKER.exists(),
        "project_sorter": bridge_cfg.PROJECT_SORTER.exists(),
        "project_pool": bridge_cfg.PROJECT_POOL.exists(),
        "azure_endpoint": bool(azure["endpoint"]),
        "azure_deployment": bool(azure["deployment"]),
        "azure_key": bool(azure["api_key"]),
        "match_floor": bridge_cfg.MATCH_FLOOR,
        "match_target": bridge_cfg.MATCH_TARGET,
        # A first build aims here; the recruiter assessment carries it to
        # match_floor. Without these the UI scores an entirely healthy 83%
        # build against the 90% shipping floor and shows it red.
        "build_floor": bridge_cfg.BUILD_FLOOR,
        "build_target": bridge_cfg.BUILD_TARGET,
    }
    checks["ready"] = all([
        checks["soundness_checker"], checks["project_sorter"], checks["project_pool"],
        checks["azure_endpoint"], checks["azure_deployment"], checks["azure_key"],
    ])

    # The reloader no longer watches lumen_bridge - restarting mid-build killed
    # the very builds it was meant to help. So report staleness instead: if a
    # rule file on disk is newer than the modules this process imported, the
    # server is building against rules that have never executed.
    try:
        bridge_dir = Path(bridge_cfg.__file__).resolve().parent
        newest, newest_name = 0.0, ""
        for path in bridge_dir.glob("*.py"):
            stamp = path.stat().st_mtime
            if stamp > newest:
                newest, newest_name = stamp, path.name
        checks["rules_loaded_at"] = datetime.fromtimestamp(_STARTED_AT).isoformat(
            timespec="seconds")
        checks["rules_newest_file"] = newest_name
        checks["rules_newest_at"] = datetime.fromtimestamp(newest).isoformat(
            timespec="seconds")
        checks["rules_stale"] = newest > _STARTED_AT
    except Exception:
        checks["rules_stale"] = None

    return checks


# ── POST /api/extract ───────────────────────────────────────
@app.post("/api/extract")
def extract_job_info(body: ExtractBody):
    import openai

    cfg = load_config()
    azure_cfg = cfg.get("azure_openai", {})
    endpoint = azure_cfg.get("endpoint")
    deployment = azure_cfg.get("deployment")
    api_key = os.getenv("AZURE_OPENAI_API_KEY")

    if not endpoint or not deployment or not api_key:
        raise HTTPException(
            status_code=500,
            detail="Azure OpenAI not configured. Set endpoint/deployment in config.yaml and AZURE_OPENAI_API_KEY in .env.",
        )

    client = openai.AzureOpenAI(
        azure_endpoint=endpoint,
        api_key=api_key,
        api_version="2025-03-01-preview",
    )

    prompt = f"""Extract the following fields from this job posting description. Return ONLY valid JSON with these keys: title, company, location, url

If a field cannot be determined, use an empty string.

Job posting:
{body.description}
"""

    # Retry on rate limits, like every other model call in the system.
    #
    # This one never did: a single 429 became an immediate HTTP 500 in front of
    # the user. With the backlog batch running twelve builds against the same
    # deployment, 429s are routine rather than exceptional - which is exactly
    # why "Generate Resume" failed intermittently and looked like a clash. It
    # was the first model call of the flow meeting a busy quota, with nothing
    # to absorb it.
    raw = ""
    last_error: Exception | None = None
    for attempt in range(4):
        try:
            response = client.responses.create(
                model=deployment,
                input=[
                    {
                        "role": "system",
                        "content": "You are a job posting parser. Return only valid JSON, no markdown, no explanation.",
                    },
                    {"role": "user", "content": prompt},
                ],
            )
            raw = (response.output_text or "").strip()
            last_error = None
            break
        except Exception as e:                       # noqa: BLE001 - re-raised below
            last_error = e
            text = str(e).lower()
            rate_limited = ("429" in text or "rate limit" in text
                            or "too_many_requests" in text)
            if not rate_limited or attempt == 3:
                break
            # Jittered, so a retry does not land in the same burst it lost to.
            time.sleep((2.0 * (2 ** attempt)) + random.uniform(0, 1.0))

    if last_error is not None:
        text = str(last_error).lower()
        if "429" in text or "rate limit" in text or "too_many_requests" in text:
            # 503, not 500: the request was fine and will work shortly. Saying
            # so lets the page tell the user to retry rather than presenting it
            # as a broken build.
            raise HTTPException(
                status_code=503,
                detail="The model is rate limited right now - the resume backlog "
                       "is using the quota. Try again in a moment, or wait for "
                       "the batch to pause.",
            )
        raise HTTPException(status_code=500, detail=str(last_error))

    try:
        # Strip markdown code fences if present
        raw = re.sub(r"^```json?\s*", "", raw, flags=re.IGNORECASE)
        raw = re.sub(r"\s*```$", "", raw)

        extracted = json.loads(raw)
        return {
            "title": extracted.get("title", ""),
            "company": extracted.get("company", ""),
            "location": extracted.get("location", ""),
            "url": extracted.get("url", ""),
        }

    except json.JSONDecodeError:
        raise HTTPException(status_code=500, detail=f"Failed to parse AI response as JSON: {raw}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ── GET /api/config ──────────────────────────────────────────
@app.get("/api/config")
def get_config():
    return load_config()


# ── PUT /api/config ──────────────────────────────────────────
@app.put("/api/config")
def update_config(body: dict):
    cfg = load_config()
    merged = deep_merge(cfg, body)
    save_config(merged)
    return {"ok": True}


# ── GET /api/profile ─────────────────────────────────────────
@app.get("/api/profile")
def get_profile():
    if not PROFILE_PATH.exists():
        return {"content": ""}
    with open(PROFILE_PATH, "r", encoding="utf-8") as f:
        return {"content": f.read()}


# ── PUT /api/profile ─────────────────────────────────────────
@app.put("/api/profile")
def update_profile(body: ProfileBody):
    with open(PROFILE_PATH, "w", encoding="utf-8") as f:
        f.write(body.content)
    return {"ok": True}


# ── GET /api/yaml ────────────────────────────────────────────
@app.get("/api/yaml")
def get_yaml():
    if not YAML_PATH.exists():
        return {"content": ""}
    with open(YAML_PATH, "r", encoding="utf-8") as f:
        return {"content": f.read()}


# ── PUT /api/yaml ────────────────────────────────────────────
@app.put("/api/yaml")
def update_yaml(body: YamlBody):
    try:
        yaml.safe_load(body.content)
    except yaml.YAMLError as e:
        raise HTTPException(status_code=400, detail=f"Invalid YAML: {e}")

    with open(YAML_PATH, "w", encoding="utf-8") as f:
        f.write(body.content)
    return {"ok": True}


# ── PUT /api/keys ────────────────────────────────────────────
@app.put("/api/keys")
def update_keys(body: KeysBody):
    # Only non-empty values are applied, so saving one key never clears another.
    # A whitespace-only field is an untouched form field, not a key.
    supplied = {k: v.strip() for k, v in body.model_dump(exclude_none=True).items()
                if isinstance(v, str) and v.strip()}

    # Endpoint and deployment are configuration; they belong in config.yaml.
    endpoint = supplied.pop("azure_endpoint", None)
    deployment = supplied.pop("azure_deployment", None)
    saved_config = []
    if endpoint or deployment:
        cfg = load_config()
        azure = dict(cfg.get("azure_openai") or {})
        if endpoint:
            azure["endpoint"] = endpoint.rstrip("/")
            saved_config.append("endpoint")
        if deployment:
            azure["deployment"] = deployment
            saved_config.append("deployment")
        cfg["azure_openai"] = azure
        save_config(cfg)

    # Map the UI's lowercase field names onto the real .env variable names.
    updates = {}
    for key, value in supplied.items():
        name = ENV_KEY_ALIASES.get(key, key)
        if name in ENV_KEYS:
            updates[name] = value

    # Rewrite in place, line by line, so the comments explaining which key is
    # required for what survive a save from the Settings page.
    lines = ENV_PATH.read_text(encoding="utf-8").splitlines() if ENV_PATH.exists() else []
    written = set()
    out = []
    for line in lines:
        key = line.partition("=")[0].strip()
        if not line.lstrip().startswith("#") and "=" in line and key in updates:
            out.append(f"{key}={updates[key]}")
            written.add(key)
        else:
            out.append(line)

    for key, value in updates.items():          # keys the file did not have yet
        if key not in written:
            out.append(f"{key}={value}")

    ENV_PATH.write_text("\n".join(out) + "\n", encoding="utf-8")

    # .env was read into the environment at import, so without this the setup
    # banner would still say "not configured" until the server was restarted.
    for name, value in updates.items():
        os.environ[name] = value

    saved = sorted(updates) + [f"azure_openai.{k}" for k in saved_config]
    if supplied and not saved:
        # Every field was unrecognised. Returning ok here is how this endpoint
        # silently swallowed the whole Settings form once already.
        raise HTTPException(
            status_code=400,
            detail=f"No known credential fields in {sorted(supplied)}. "
                   f"Expected one of {sorted(ENV_KEY_ALIASES) + sorted(ENV_KEYS)}.",
        )
    return {"ok": True, "saved": saved}


# ── GET /api/setup/status ────────────────────────────────────
@app.get("/api/setup/status")
def setup_status():
    """What is actually configured, judged the same way `doctor` judges it.

    Plain truthiness treated the shipped `YOUR_RESOURCE` placeholders as real
    values, so the banner said Azure was configured while `doctor` said FAIL and
    generation died on a 404.
    """
    from lumen_bridge import config as bridge_cfg

    cfg = load_config()
    azure_cfg = cfg.get("azure_openai", {}) or {}
    real = bridge_cfg._real

    return {
        "profile_exists": PROFILE_PATH.exists(),
        "yaml_exists": YAML_PATH.exists(),
        "env_exists": ENV_PATH.exists(),
        "azure_key_set": bool(real(os.getenv("AZURE_OPENAI_API_KEY"))),
        "apify_token_set": bool(real(os.getenv("APIFY_TOKEN"))),
        "adzuna_id_set": bool(real(os.getenv("ADZUNA_APP_ID"))),
        "azure_endpoint_configured": bool(real(azure_cfg.get("endpoint"))),
        "azure_deployment_configured": bool(real(azure_cfg.get("deployment"))),
    }


# ── Main ─────────────────────────────────────────────────────
if __name__ == "__main__":
    # Watch THIS directory only - deliberately not lumen_bridge.
    #
    # The rules live in lumen_bridge, and a server holding modules imported hours
    # ago silently builds against thresholds and prompts that were edited since,
    # so watching it made edits real. But a reload restarts the worker, and the
    # task registry lives in worker memory: every rule edit during a build killed
    # that build and answered the UI's next poll with "Task ... is not in this
    # worker's registry". Editing the rulebook while a batch runs is normal, so
    # that trade was backwards - it broke running work to pick up a change no
    # in-flight build should adopt half way through anyway.
    #
    # The staleness it protected against is now reported instead of reloaded
    # into: /api/resumes/rules-status compares module load time against the
    # newest file on disk, so a stale rulebook is visible in the UI. Restart the
    # server to adopt rule edits.
    uvicorn.run(
        "server:app",
        host="0.0.0.0",
        port=8000,
        reload=True,
        reload_dirs=[str(Path(__file__).resolve().parent)],
        # lumen_bridge/state/ holds the task DB and the rendercv scratch dirs, so
        # a build writes into the tree the reloader watches and restarts the very
        # worker running it. _tasks lives in worker memory, so the restart wipes
        # the registry and the UI's next poll gets "Unknown task id" - the
        # Generate and Apply-Assessment buttons appear to do nothing. Watch the
        # rules, never the state they produce.
        # uvicorn globs these relative to the cwd, so absolute paths raise
        # NotImplementedError on Windows. Match by name, not by location.
        reload_excludes=[
            "state/*", "state/**/*", "**/state/**/*",
            "*.db", "*.db-journal", "*.db-wal", "*.pdf", "*.typ", "*.log",
            "**/__pycache__/**",
        ],
    )
