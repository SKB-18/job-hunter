"""Spend LinkedIn credit ONLY on what the free sources cannot reach.

LinkedIn is metered at 100 postings a day. Everything else - Greenhouse, Lever,
Ashby, SmartRecruiters, Workable, BambooHR and LinkedIn's own guest endpoint -
is free and unlimited, and 224 company boards are now configured across them.

So a LinkedIn credit spent on a company we can already read for free is a credit
wasted twice over: it buys a posting we would have got anyway, and it displaces
one we could not have got any other way. The employers that genuinely need
LinkedIn are the ones on no readable board at all - Google, Meta, Apple,
Netflix, Uber, the banks - because they run their own closed career portals.

Two independent mechanisms, because they catch different things:

  BEFORE fetching, `gap_queries` drops any query naming a company already
  covered by a free board. This is the one that actually saves money: the actor
  bills per result returned, so a duplicate is only avoidable by never asking
  for it.

  AFTER fetching, `residual` removes anything already held - from this run's
  free haul or from previous days - so the day's 100 is 100 genuinely new
  postings rather than 100 re-listings.
"""
from __future__ import annotations

import re
import sqlite3

# Board lists in config.yaml, all free.
FREE_BOARD_KEYS = (
    "greenhouse_companies", "lever_companies", "ashby_companies",
    "workday_companies", "smartrecruiters_companies",
    "workable_companies", "bamboohr_companies",
)


def _canonical(name: str) -> str:
    """Comparable form of a company name.

    Board slugs and posting company names rarely match literally: "scale-ai",
    "Scale AI" and "scaleai" are one employer. Punctuation and spacing are the
    only differences that need removing - lowercasing alone left "scale-ai" and
    "Scale AI" looking distinct, which is how a covered company kept being
    bought again.
    """
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def covered_companies(config: dict) -> set[str]:
    """Every company reachable through a free board, in canonical form.

    Board lists are not all the same shape. Greenhouse, Lever and Ashby hold
    plain slugs; workday_companies holds dicts, because Workday needs a tenant,
    a data-centre host and a site name. Passing those dicts through str() -
    which is what happened - produced "{'slug': 'nvidia', 'wd': 'wd5', ...}" as
    the company name, so every Workday employer read as NOT covered and kept
    drawing paid LinkedIn queries for postings already available free.
    """
    covered: set[str] = set()
    for key in FREE_BOARD_KEYS:
        for entry in (config.get(key) or []):
            names = ([entry.get("slug"), entry.get("name")]
                     if isinstance(entry, dict) else [entry])
            for name in names:
                canon = _canonical(str(name or ""))
                if canon:
                    covered.add(canon)
    return covered


MAX_NAME_WORDS = 3          # "hudson river trading" is about as long as these get


def _word_runs(text: str) -> set[str]:
    """Canonical forms of every run of up to MAX_NAME_WORDS adjacent words.

    A company name is a run of whole words, so this is what a name may be
    compared against. Comparing to the whole string with the punctuation
    stripped is what made "speech recognition engineer" look like the company
    "Cognition" and "multimodal ..." look like "Modal" - both are substrings
    once the spaces are gone, and both were being dropped from the paid search
    with nothing in the output to show it.
    """
    words = [w for w in re.split(r"[^a-z0-9]+", (text or "").lower()) if w]
    runs = set()
    for size in range(1, MAX_NAME_WORDS + 1):
        for i in range(len(words) - size + 1):
            runs.add("".join(words[i:i + size]))
    return runs


def is_covered_free(company: str, covered: set[str]) -> bool:
    """Can this employer be fetched without spending LinkedIn credit?

    Matched on whole words, so "Scale AI" finds the slug "scale-ai" while
    "Recognition Systems" does not find "cognition".
    """
    canon = _canonical(company)
    if not canon:
        return False
    if canon in covered:
        return True
    return bool(_word_runs(company) & covered)


def gap_queries(queries: list[str], covered: set[str]) -> tuple[list[str], list[str]]:
    """(queries worth paying for, queries dropped as already-covered).

    A query naming a covered company - "software engineer Stripe" - is dropped,
    because that board is read in full for free every run. A query naming no
    company at all is always kept: it is a discipline search, and the whole
    point of the paid path is to reach employers we have not listed.

    Errs towards KEEPING. A wrongly kept query costs a few cents; a wrongly
    dropped one removes a discipline from the paid search silently.
    """
    keep, drop = [], []
    for query in queries or []:
        (drop if _word_runs(query) & covered else keep).append(query)
    return keep, drop


def stored_keys(db_path: str) -> set[str]:
    """Identities of every posting already in the jobs table.

    Both the URL and the board's own id, because LinkedIn hands the same
    posting back under more than one URL and neither key alone is sufficient.
    """
    keys: set[str] = set()
    try:
        conn = sqlite3.connect(db_path)
        try:
            for url, jid in conn.execute(
                    "SELECT COALESCE(url,''), COALESCE(source_job_id,'') FROM jobs"):
                if url:
                    keys.add(url.strip())
                if jid:
                    keys.add(f"id:{jid.strip()}")
        finally:
            conn.close()
    except sqlite3.Error:
        pass          # a missing table must never block a fetch
    return keys


def job_keys(job: dict) -> set[str]:
    out = set()
    url = (job.get("url") or "").strip()
    jid = (job.get("source_job_id") or "").strip()
    if url:
        out.add(url)
    if jid:
        out.add(f"id:{jid}")
    return out


def residual(fetched: list, already: set[str]) -> list:
    """Postings in `fetched` that are not already held.

    Deliberately does not mutate `already`, so a caller can measure the overlap
    of several sources against the same baseline.
    """
    seen = set(already)
    out = []
    for job in fetched or []:
        keys = job_keys(job)
        if keys & seen:
            continue
        seen |= keys
        out.append(job)
    return out


def overlap_report(free_jobs: list, paid_jobs: list, already: set[str]) -> str:
    """How much of the paid haul was avoidable. The number worth watching.

    If this is high the paid queries are pointed at the wrong employers, and no
    amount of tuning the daily cap will fix that.
    """
    free_keys = set(already)
    for job in free_jobs or []:
        free_keys |= job_keys(job)

    new = residual(paid_jobs, free_keys)
    paid_n = len(paid_jobs or [])
    dupes = paid_n - len(new)
    pct = (100.0 * dupes / paid_n) if paid_n else 0.0
    return (f"LinkedIn: {paid_n} paid posting(s), {len(new)} genuinely new, "
            f"{dupes} already covered free ({pct:.0f}% wasted)")
