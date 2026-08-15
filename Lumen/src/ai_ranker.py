"""
ai_ranker.py
Scores the latest batch of jobs against the candidate profile using Azure OpenAI.
Writes ai_score + ai_reason back to SQLite and dumps top-N to top25_jobs.json.
"""
import functools
import json
import os
import random
import re
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import yaml
from openai import AzureOpenAI
from dotenv import load_dotenv

# ── Path resolution ─────────────────────────────────────────────────────────
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTPUT_DIR = os.path.join(BASE_DIR, "output")
DB_DIR = os.path.join(BASE_DIR, "db")
load_dotenv(os.path.join(BASE_DIR, ".env"))

DB_PATH = os.path.join(DB_DIR, "jobs.db")
RANKED_OUTPUT = os.path.join(OUTPUT_DIR, "top25_jobs.json")
PROFILE_PATH = os.path.join(BASE_DIR, "profile.txt")


def load_config():
    with open(os.path.join(BASE_DIR, "config.yaml"), encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_profile() -> str:
    with open(PROFILE_PATH, encoding="utf-8") as f:
        return f.read()


def get_client(config):
    azure_cfg = config["azure_openai"]
    client = AzureOpenAI(
        azure_endpoint=azure_cfg["endpoint"],
        api_key=os.getenv("AZURE_OPENAI_API_KEY"),
        api_version="2025-03-01-preview",  # required for responses API
    )
    return client, azure_cfg["deployment"]


SCORING_FAILED = "Scoring failed - not evaluated"

# Bump this whenever the scoring prompt or the disqualifier definitions change.
#
# Verdicts used to be permanent: rank_jobs selected `WHERE ai_score IS NULL`, so
# a job judged once was never judged again and every later correction to the
# rules applied only to jobs that had not been seen yet. That is how 562
# postings stayed barred as senior_level after the floor rule was fixed - the
# prompt had said "meaningfully more than 2 years", which barred the reachable
# "2+ years" roles, and nothing existed to revisit them. Recovering them took a
# hand-written one-off script.
#
# Stamping the rules a verdict was formed under makes the next run re-judge
# anything decided under older rules, so a rule fixed once heals the whole
# store by itself.
#
#   1 - initial disqualifier set
#   2 - floor rule stated exactly (bar only when the floor is >= 3 years);
#       uncertainty is explicitly not a disqualifier
RULES_VERSION = 2

#: Which disqualifiers each version actually changed the meaning of.
#:
#: A version bump does not invalidate every past verdict. v2 restated the
#: seniority floor and forbade barring on uncertainty; it says nothing new about
#: clearances, PhDs or non-US locations, so a job barred on those grounds would
#: be re-judged to exactly the same answer. Without this the re-judge swept in
#: 1,566 dismissed rows - a board of 3,067 became a 4,752-job run, most of it
#: spent confirming bars that could not move.
#:
#: Jobs still ON the board are always re-judged: their score, not just their
#: bar, is what the ranking is built from.
AFFECTED_DISQUALIFIERS: dict[int, tuple[str, ...]] = {
    2: ("senior_level",),
}


def _safe(text) -> str:
    """Printable on a Windows cp1252 console.

    Job boards carry non-Latin titles (a ClickHouse posting is half Chinese),
    and printing one raised UnicodeEncodeError from inside the scoring loop -
    killing a 400-job run after 193 jobs, before any score was persisted.
    """
    s = str(text)
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        s.encode(encoding)
        return s
    except (UnicodeEncodeError, LookupError):
        return s.encode(encoding, errors="replace").decode(encoding, errors="replace")

# Azure returns 429 under concurrency, and a 429 is worth waiting out rather
# than burning the attempt: the old 2 retries at 1s/2s could not outlast one,
# so a third of a 400-job run came back unscored.
_MAX_ATTEMPTS = 5
_BACKOFF_BASE = 3.0

# The limit is per DEPLOYMENT, so it is shared by every worker - but the backoff
# was per worker. Four workers hitting a 429 at the same moment each slept the
# same 3s, woke together and hit it again, and the other three kept firing
# throughout the first one's wait, holding the account over quota. Five attempts
# then ran out inside one busy stretch and jobs came back permanently unscored.
#
# So the pause is shared: whoever sees a 429 opens a gate that ALL workers wait
# behind, and each adds its own jitter so they do not resume in lockstep.
_RATE_GATE = threading.Lock()
_RESUME_AT = 0.0


def _is_rate_limit(exc: Exception) -> bool:
    text = str(exc).lower()
    return "429" in text or "rate limit" in text or "too_many_requests" in text


def _retry_after(exc: Exception) -> float | None:
    """Azure's own advice on when to come back, when it offers any."""
    for source in (getattr(exc, "response", None), exc):
        headers = getattr(source, "headers", None) or {}
        try:
            value = headers.get("retry-after") or headers.get("Retry-After")
        except AttributeError:
            continue
        if value:
            try:
                return float(value)
            except (TypeError, ValueError):
                pass
    match = re.search(r"retry after (\d+(?:\.\d+)?) second", str(exc), re.I)
    return float(match.group(1)) if match else None


def _hold_off(seconds: float) -> None:
    """Make every worker wait, not just the one that hit the limit."""
    global _RESUME_AT
    with _RATE_GATE:
        _RESUME_AT = max(_RESUME_AT, time.time() + seconds)


def _wait_for_gate() -> None:
    while True:
        with _RATE_GATE:
            remaining = _RESUME_AT - time.time()
        if remaining <= 0:
            return
        # Jitter so the workers do not all resume on the same tick and
        # immediately recreate the burst that caused the limit.
        time.sleep(min(remaining, 5.0) + random.uniform(0, 0.75))


#: Hard bars the candidate cannot clear, whatever the rest of the posting says.
#: The model names these; the pipeline acts on them. Kept as a closed set so a
#: downstream query can rely on the values.
DISQUALIFIERS = (
    "non_us",             # the role is not in the United States
    "security_clearance", # requires an active clearance or US citizenship
    "senior_level",       # beyond ~2 years: senior/staff/principal, L5+, "Engineer III"
    "not_engineering",    # not a technical engineering role at all
    "phd_required",       # a doctorate is a stated requirement
    "no_sponsorship",     # explicitly will not sponsor a visa
)


def score_job(client: AzureOpenAI, deployment: str, profile: str, job: dict,
              min_score: int = 5) -> tuple[int | None, str, list[str]]:
    """Score job fit 1-10, with a one-line reason and any hard disqualifiers.

    Returns (None, SCORING_FAILED, []) when the model never produced a score.
    It used to return `min_score` instead, which is by definition the passing
    threshold - so every failure silently qualified and rode into the top picks
    carrying a number nobody had ever computed. 31 of 100 "top picks" in the
    last run were failures of exactly this kind.

    THE DISQUALIFIERS ARE THE POINT. The deterministic filters ahead of this
    keep leaking, and always in the same way: they are confidently wrong about
    a shape nobody anticipated, and the standing repair is to append another
    pattern that covers only the case already seen. Making the case-insensitive
    US-state regex stop reading "Indianapolis, IN" as India made it read every
    German posting ("Gerlingen, BW, de" -> Delaware) and every Indian one
    ("bangalore, in" -> Indiana) as American - 99 non-US postings on the board.

    A model already reads every one of these postings in full and already knows
    the answer: it scored the German-language listings, the Netflix L6 roles and
    the Secret-cleared Northrop roles 1-2/10 while the filters were waving them
    through. This asks it to say WHY in a form the pipeline can act on, so an
    unanticipated shape is caught by judgement instead of by the next regex.

    Scraping is not latency-critical, so this costs nothing that matters: it is
    the same call, with more asked of it.
    """
    jd_snippet = (
        f"Company: {job.get('company', 'Unknown')}\n"
        f"Title: {job.get('title', '')}\n"
        f"Location: {job.get('location', '')}\n"
        f"Source: {job.get('source', '')}\n"
        f"H1B Friendly: {'Yes' if job.get('h1b_friendly') else 'Unknown'}\n\n"
        f"Description:\n{job.get('description', '')}"
    )

    prompt = (
        "You are a job-fit evaluator. Score how well this job matches the candidate profile.\n\n"
        f"CANDIDATE PROFILE:\n{profile}\n\n"
        f"JOB POSTING:\n{jd_snippet}\n\n"
        "Also list every HARD DISQUALIFIER that applies - a bar this candidate\n"
        "cannot clear no matter how the resume is written. Use only these values:\n"
        '  "non_us"             - the role is not based in the United States.\n'
        "                         Judge the location as written: a foreign city,\n"
        "                         region or country code, a non-English posting,\n"
        "                         or a region like EMEA/APAC. A US city with an\n"
        "                         overseas office listed alongside is still US.\n"
        '  "security_clearance" - requires an active/obtainable US clearance, or\n'
        "                         US citizenship, or is US-Government/Federal work\n"
        "                         that in practice requires one.\n"
        '  "senior_level"       - judge by the FLOOR of the range, never the top.\n'
        "                         A range is one posting held open for several\n"
        "                         positions, so its floor is what must be cleared:\n"
        "                         \"2 to 7 years\" is REACHABLE (floor 2), \"3+ years\"\n"
        "                         is not (floor 3). The threshold is exact: bar it\n"
        "                         only when the floor is 3 years or more. Any floor\n"
        "                         under 3 is reachable, however high the top of the\n"
        "                         range goes - \"2 to 8 years\" is fine. Same rule\n"
        "                         for numeric levels:\n"
        "                         \"Level 2 or 3\" is reachable, \"Level 3 or 4\" is\n"
        "                         not. Senior/staff/principal always qualify.\n"
        "                         A posting that states NO experience requirement\n"
        "                         is reachable - silence is not a bar.\n"
        '  "not_engineering"    - not a technical engineering role: sales, support,\n'
        "                         marketing, recruiting, finance, admin, design, or\n"
        "                         a skilled trade such as an electrician.\n"
        '  "phd_required"       - a doctorate is required, not merely preferred.\n'
        '  "no_sponsorship"     - explicitly will not sponsor a work visa.\n\n'
        "Report only what the posting EXPLICITLY supports. A disqualifier removes\n"
        "the job from consideration entirely, so uncertainty is never one: if the\n"
        "posting is silent or unclear on sponsorship, level or experience, that is\n"
        "NOT a bar - reflect the doubt in the score instead. Phrases like \"likely\n"
        "above entry level\" or \"sponsorship unclear\" mean the list stays empty.\n"
        "An empty list is the correct answer for most jobs - do not reach for one\n"
        "to justify a low score, and do not omit one merely because the role is\n"
        "otherwise a good fit.\n\n"
        "Respond with ONLY a JSON object -- no markdown, no explanation outside the JSON:\n"
        '{"score": <1-10 integer>, "reason": "<one sentence, max 20 words>", '
        '"disqualifiers": [<zero or more of the values above>]}\n\n'
        "Use the scoring criteria at the bottom of the profile."
    )

    last_error = ""
    for attempt in range(_MAX_ATTEMPTS):
        _wait_for_gate()
        try:
            response = client.responses.create(
                model=deployment,
                input=prompt,
            )
            text = response.output_text.strip()
            match = re.search(r"\{.*?\}", text, re.DOTALL)
            if match:
                result = json.loads(match.group())
                score = max(1, min(10, int(result.get("score", 5))))
                reason = str(result.get("reason", "")).strip()
                # Anything outside the closed set is dropped rather than stored:
                # a value no downstream query knows about would silently never
                # match, which is indistinguishable from having no bar at all.
                raw = result.get("disqualifiers") or []
                if isinstance(raw, str):
                    raw = [raw]
                flags = [str(d).strip().lower() for d in raw]
                return score, reason, [d for d in flags if d in DISQUALIFIERS]
            last_error = f"no JSON object in reply: {text[:120]!r}"
        except Exception as e:
            last_error = str(e)
            if attempt < _MAX_ATTEMPTS - 1:
                # Rate limits need a real wait; other errors retry quickly.
                if _is_rate_limit(e):
                    delay = _retry_after(e) or (_BACKOFF_BASE * (2 ** attempt))
                    # Hold every worker back, not just this one - the quota is
                    # shared, so one worker waiting alone changes nothing.
                    _hold_off(min(delay, 60))
                    _wait_for_gate()
                else:
                    time.sleep(min(2 ** attempt, 60) + random.uniform(0, 0.5))
                continue
        if attempt >= _MAX_ATTEMPTS - 1:
            break

    print(f"    [ai_ranker] Scoring FAILED for '{_safe(job.get('title'))}' "
          f"after {_MAX_ATTEMPTS} attempts: {_safe(last_error[:160])}")
    # No verdict, so no disqualifiers - "we never asked" must not read as
    # "nothing bars this job", which an empty list would if the score were also
    # defaulted. The None score is what keeps the row out of the ranking.
    return None, SCORING_FAILED, []


def _needs_judging(job) -> bool:
    """Is this row worth spending a scoring call on?

    Never scored: yes, always. Still on the board but judged under older rules:
    yes - the ranking is built from the score, not just the bar.

    Already dismissed under older rules: only if the rules that changed since
    could actually move the verdict. A job barred for requiring a clearance is
    re-judged to "requires a clearance" no matter how the seniority floor is
    reworded, and paying for that answer twice is how a 3,067-job board became
    a 4,752-job run.
    """
    if job["ai_score"] is None:
        return True
    stored = job["rules_version"] or 0
    if not job["dismissed"]:
        return True
    flags = {f.strip() for f in (job["disqualifiers"] or "").split(",") if f.strip()}
    if not flags:
        # Dismissed with no disqualifier recorded - the deterministic sweep or a
        # decision made some other way. Not the ranker's to revisit.
        return False
    affected = _affected_since(stored)
    return bool(flags & affected)


def _affected_since(stored_version: int) -> set:
    """Disqualifiers whose meaning changed after `stored_version`."""
    changed: set = set()
    for version, flags in AFFECTED_DISQUALIFIERS.items():
        if version > stored_version:
            changed.update(flags)
    return changed


@functools.lru_cache(maxsize=1)
def _resume_backed_urls() -> frozenset:
    """URLs a resume has already been built for. Cached - read once per run."""
    try:
        from lumen_bridge import store as bridge_store
        return frozenset(
            r["url"] for r in bridge_store.list_resumes(100000) if r.get("url")
        )
    except Exception:  # noqa: BLE001 - ranking must not fail on the bridge
        return frozenset()


def _has_resume(url: str | None) -> bool:
    """True when this posting already has a resume on disk.

    Such a job is never barred by a re-judge. The verdict that mattered was the
    one in force when the resume was written; overturning it later deletes the
    lead and refunds nothing. A rule correction changes what gets BUILT next,
    it does not reach back and invalidate finished work.
    """
    return bool(url) and url in _resume_backed_urls()


def store_verdict(conn: sqlite3.Connection, job: dict) -> str:
    """Write one scored job's verdict. Returns 'barred', 'reinstated' or ''.

    Shared by the mid-run checkpoint and the final persist so the two cannot
    diverge. Writing only the score at checkpoint time was not enough: the row
    would carry the current rules_version - and so never be re-judged - while
    the dismissal that the verdict implies had not been applied, leaving a
    barred job sitting on the board permanently.
    """
    flags = job.get("disqualifiers") or []
    # Read BEFORE the update overwrites both columns. Whether this job was
    # previously barred by the RANKER (as opposed to by the deterministic sweep,
    # which records its own reason) is the only basis for lifting a dismissal
    # below, and one statement later that evidence is gone.
    prior = conn.execute(
        "SELECT COALESCE(dismissed, 0) AS dismissed, "
        "COALESCE(disqualifiers, '') AS flags, "
        "COALESCE(ai_reason, '') AS reason FROM jobs WHERE id = ?",
        (job["id"],),
    ).fetchone()
    conn.execute(
        "UPDATE jobs SET ai_score = ?, ai_reason = ?, disqualifiers = ?, "
        "rules_version = ? WHERE id = ?",
        (job["ai_score"], job["ai_reason"], ",".join(flags), RULES_VERSION,
         job["id"]),
    )
    # A hard bar is a decision not to apply, which is exactly what the
    # `dismissed` flag already means - and every board query, the stats and the
    # top-pick selection all honour it. Writing it here means a leak the
    # deterministic filters missed is corrected by the model's own verdict
    # without a second pass or a new rule.
    if flags and not _has_resume(job.get("url")):
        conn.execute("UPDATE jobs SET dismissed = 1 WHERE id = ?", (job["id"],))
        return "barred"
    if (prior and prior["dismissed"] and prior["flags"]
            and "[BARRED:" not in prior["reason"]):
        # A re-judged job must be able to CLEAR a bar it used to carry, or
        # versioning the rules would be pointless: the corrected verdict would be
        # stored while the dismissal it contradicts stayed put.
        #
        # Only rows the RANKER barred - they carry disqualifiers and no
        # "[BARRED:" reason. A dismissal from the deterministic sweep, or one
        # made any other way, is not this code's to overturn.
        conn.execute("UPDATE jobs SET dismissed = 0 WHERE id = ?", (job["id"],))
        return "reinstated"
    return ""


def ensure_verdict_columns(conn: sqlite3.Connection) -> None:
    """Migrate older databases to carry the ranker's verdict columns."""
    existing = {row[1] for row in conn.execute("PRAGMA table_info(jobs)").fetchall()}
    for col, default in [("is_top_pick", "0"), ("dismissed", "0")]:
        if col not in existing:
            conn.execute(f"ALTER TABLE jobs ADD COLUMN {col} INTEGER DEFAULT {default}")
    # Stored as a comma-separated string rather than JSON so a plain SQL LIKE
    # can filter on it without every caller parsing a column first.
    if "disqualifiers" not in existing:
        conn.execute("ALTER TABLE jobs ADD COLUMN disqualifiers TEXT DEFAULT ''")
    # 0, not RULES_VERSION: rows judged before versioning existed were judged
    # under the OLD rules, and defaulting them to current would mark exactly the
    # stale verdicts this mechanism exists to catch as already up to date.
    if "rules_version" not in existing:
        conn.execute("ALTER TABLE jobs ADD COLUMN rules_version INTEGER DEFAULT 0")
    conn.commit()


def rank_jobs() -> list:
    config = load_config()
    top_n = config["ai_ranking"]["top_n"]
    min_score = config["ai_ranking"].get("min_score", 5)
    profile = load_profile()
    client, deployment = get_client(config)

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    # Load already-applied job IDs to skip them
    try:
        applied_ids = {
            row[0] for row in conn.execute("SELECT source_job_id FROM applied_jobs").fetchall()
        }
    except Exception:
        applied_ids = set()

    # Anything not yet scored, from any run - excluding already applied.
    # Scoping this to MAX(run_date) was correct only while the store held a
    # single run; now that jobs accumulate, older unscored rows would have sat
    # at NULL forever and sorted to the bottom of the board permanently.
    # Already-scored jobs are skipped so a re-run costs nothing for them.
    #
    # Also re-judges anything decided under an older RULES_VERSION, so a fix to
    # the prompt reaches the jobs already in the store instead of only the ones
    # that arrive next.
    ensure_verdict_columns(conn)
    jobs = conn.execute(
        """
        SELECT * FROM jobs
        WHERE ai_score IS NULL
           OR COALESCE(rules_version, 0) < ?
        ORDER BY run_date DESC, id
        """,
        (RULES_VERSION,),
    ).fetchall()
    jobs = [j for j in jobs if _needs_judging(j)]
    stale = sum(1 for j in jobs if j["ai_score"] is not None)
    if stale:
        print(f"[ai_ranker] Re-judging {stale} job(s) scored under older rules "
              f"(now v{RULES_VERSION}).")
    conn.close()

    jobs = [dict(j) for j in jobs if j["source_job_id"] not in applied_ids]

    if applied_ids:
        print(f"[ai_ranker] Skipping {len(applied_ids)} already-applied jobs.")

    if not jobs:
        print("[ai_ranker] No jobs to rank.")
        return []

    workers = int(config.get("ai_ranking", {}).get("workers", 8) or 8)
    print(f"[ai_ranker] Scoring {len(jobs)} jobs with Azure OpenAI "
          f"({deployment}, {workers} in parallel)...")

    # One API call per job, so scoring ran as long as jobs x model latency -
    # unusable once max_results grew past a couple of dozen. The calls are
    # independent, so they are issued concurrently; results are reordered
    # afterwards, keeping output deterministic.
    def score_one(item):
        i, job = item
        score, reason, flags = score_job(client, deployment, profile, job,
                                         min_score=min_score)
        return i, job, score, reason, flags

    scored = []
    # Verdicts are checkpointed as they arrive, not only at the end.
    #
    # Scoring 4,691 jobs takes hours of paid calls, and every result was held in
    # memory until the whole run finished. One exception in the persist step
    # discarded the lot - and a crash, a rate-limit abort or a machine restart
    # would have done the same. The final persist below still runs and is still
    # the authority; this only means an interrupted run resumes from where it
    # stopped instead of from nothing.
    checkpoint = sqlite3.connect(DB_PATH, timeout=60)
    # WAL so the dashboard can read the board while this run writes to it, and a
    # busy timeout so neither side ever sees "database is locked".
    checkpoint.execute("PRAGMA journal_mode=WAL")
    checkpoint.execute("PRAGMA busy_timeout=30000")
    ensure_verdict_columns(checkpoint)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(score_one, (i, j)): i
                   for i, j in enumerate(jobs, 1)}
        done = 0
        for future in as_completed(futures):
            i, job, score, reason, flags = future.result()
            job["ai_score"] = score
            job["ai_reason"] = reason
            job["disqualifiers"] = flags
            scored.append((i, job))
            done += 1
            if score is not None:
                try:
                    store_verdict(checkpoint, job)
                    # Commit EVERY write, not every fiftieth.
                    #
                    # The first UPDATE opens a write transaction and SQLite holds
                    # it until the commit, so batching fifty of them kept an
                    # exclusive lock for as long as fifty scoring calls take -
                    # minutes at a stretch, near-continuously. In the default
                    # rollback journal that locks out every reader: the dashboard
                    # returned HTTP 500 "database is locked" for as long as the
                    # ranker ran. One row is a trivial commit; there was nothing
                    # to batch for.
                    checkpoint.commit()
                except Exception:  # noqa: BLE001 - a checkpoint is a bonus, never a blocker
                    pass
            shown = f"{score}/10" if score is not None else "  --"
            bars = f"  [BARRED: {','.join(flags)}]" if flags else ""
            print(f"  [{done:03d}/{len(jobs)}] {_safe(job['title'])} @ "
                  f"{_safe(job['company'])}  ->  {shown}{bars}  |  {_safe(reason)}")

    try:
        checkpoint.commit()
    finally:
        checkpoint.close()

    scored = [job for _, job in sorted(scored, key=lambda pair: pair[0])]

    # A job the model never scored is unknown, not a 4. Keep it out of the
    # ranking entirely rather than letting it inherit the passing threshold.
    unscored = [j for j in scored if j["ai_score"] is None]
    evaluated = [j for j in scored if j["ai_score"] is not None]

    evaluated.sort(key=lambda x: x["ai_score"], reverse=True)
    qualified = [j for j in evaluated if j["ai_score"] >= min_score]
    top = qualified[:top_n]

    dropped = len(evaluated) - len(qualified)
    if dropped:
        print(f"[ai_ranker] Dropped {dropped} job(s) scoring below {min_score}/10.")
    if unscored:
        print(f"[ai_ranker] WARNING: {len(unscored)} job(s) could not be scored "
              f"({len(unscored) * 100 // len(scored)}% of the run) and were excluded "
              f"from the ranking. Re-run to retry them.")

    # Persist scores back to SQLite
    conn = sqlite3.connect(DB_PATH)
    # Rows are read by COLUMN NAME below. Without this they come back as plain
    # tuples and the first name lookup raises, which discarded an entire
    # 4,691-job ranking run at the persist step - every score computed, none
    # stored, because the commit comes after the loop.
    conn.row_factory = sqlite3.Row

    ensure_verdict_columns(conn)

    barred = 0
    reinstated = 0
    persist_errors = 0
    for n, job in enumerate(scored, 1):
        # Scoring is the expensive half - hours of paid calls - and writing it
        # was all-or-nothing: a single failing row raised out of the loop and
        # the commit never ran, so every score was thrown away. Each row is now
        # isolated and the batch is committed as it goes, because losing one
        # verdict is a rounding error and losing the run is not.
        try:
            outcome = store_verdict(conn, job)
            if outcome == "barred":
                barred += 1
            elif outcome == "reinstated":
                reinstated += 1
        except Exception as e:  # noqa: BLE001 - one row must not cost the run
            persist_errors += 1
            print(f"    [ai_ranker] could not store verdict for job "
                  f"{job.get('id')}: {_safe(str(e)[:160])}")
        if n % 200 == 0:
            conn.commit()

    conn.commit()
    if persist_errors:
        print(f"[ai_ranker] WARNING: {persist_errors} verdict(s) could not be "
              f"stored; the rest were saved.")
    if barred:
        counts = {}
        for job in scored:
            for f in job.get("disqualifiers") or []:
                counts[f] = counts.get(f, 0) + 1
        summary = ", ".join(f"{k}={v}" for k, v in sorted(counts.items()))
        print(f"[ai_ranker] {barred} job(s) carry a hard disqualifier and were "
              f"removed from the board ({summary}).")
    if reinstated:
        print(f"[ai_ranker] {reinstated} job(s) cleared a bar they carried under "
              f"older rules and are back on the board.")

    # Top picks are the best jobs in the store, not the best of this run.
    # Ranking only the newly-scored rows would have let a run of weak jobs
    # displace stronger ones already saved, and resetting the flag per-run left
    # stale picks stamped on older rows forever.
    conn.execute("UPDATE jobs SET is_top_pick = 0")
    conn.execute(
        """
        UPDATE jobs SET is_top_pick = 1 WHERE id IN (
            SELECT id FROM jobs
            WHERE ai_score IS NOT NULL AND ai_score >= ?
              -- A dismissed job must never be a top pick. Without this a job
              -- removed for a security clearance, a citizenship bar or as a
              -- duplicate kept its flag and went on being offered as one of the
              -- best matches - 25 were, including clearance-gated roles the
              -- candidate cannot legally hold.
              AND COALESCE(dismissed, 0) = 0
            ORDER BY ai_score DESC, run_date DESC
            LIMIT ?
        )
        """,
        (min_score, top_n),
    )

    conn.commit()
    conn.close()

    with open(RANKED_OUTPUT, "w", encoding="utf-8") as f:
        json.dump(top, f, indent=2, ensure_ascii=False)

    print(f"\n[ai_ranker] Top {len(top)} jobs saved to {RANKED_OUTPUT}")
    return top


if __name__ == "__main__":
    rank_jobs()

