"""
fetch_jobs.py
Fetches jobs from 9 sources. Auto-apply platforms (Greenhouse, Lever, Ashby,
Workday, SmartRecruiters, Workable, BambooHR) run first, then passive sources
(LinkedIn, Adzuna). Outputs all results normalized to raw_jobs.json.
"""
import json
import os
import random
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
import yaml
from bs4 import BeautifulSoup
from dotenv import load_dotenv

# Imported both ways for the same reason categories is below: the pipeline runs
# this as a top-level module, the tests import it as src.fetch_jobs.
try:
    import linkedin_gap
    import filter_jobs as _flt
except ImportError:
    from src import linkedin_gap
    from src import filter_jobs as _flt

# ── Path resolution ─────────────────────────────────────────────────────────
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTPUT_DIR = os.path.join(BASE_DIR, "output")
os.makedirs(OUTPUT_DIR, exist_ok=True)
load_dotenv(os.path.join(BASE_DIR, ".env"))

ADZUNA_APP_ID = os.getenv("ADZUNA_APP_ID")
ADZUNA_APP_KEY = os.getenv("ADZUNA_APP_KEY")
APIFY_TOKEN = os.getenv("APIFY_TOKEN")
RAW_OUTPUT = os.path.join(OUTPUT_DIR, "raw_jobs.json")
# Same file save_to_sqlite writes. Read here so the paid LinkedIn path can be
# measured against everything already held, not just against this run.
DB_PATH = os.path.join(BASE_DIR, "db", "jobs.db")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}


def load_config():
    with open(os.path.join(BASE_DIR, "config.yaml"), encoding="utf-8") as f:
        return yaml.safe_load(f)


# ── Fetch budget ────────────────────────────────────────────────────────────
# Defaults chosen to keep a full run near 20 minutes rather than two hours.
# Overridable per-install under a `fetch:` block in config.yaml.
FETCH_DEFAULTS = {
    "linkedin_max_queries": 12,   # keyword-driven sources only; boards are unaffected
    "workers": 8,                 # parallel HTTP requests
    "apify_urls_per_run": 12,     # search URLs bundled into one actor run
    # The most paid LinkedIn results a single run may ask for. Apify credit is
    # finite and was exhausted in two runs; this is the ceiling that makes a run
    # cost a predictable amount no matter how long the keyword list grows.
    "linkedin_result_budget": 100,
    # The agreed daily ceiling for the metered source. Crossing it is a decision
    # to spend more, so it is escalated rather than taken automatically.
    "linkedin_daily_ceiling": 100,
    # Queries sent down the PAID path, which is deliberately narrower than the
    # free one. A fixed budget spread over every query buys 3 results each -
    # LinkedIn returns most-relevant first, so that is the same handful of
    # obvious hits per phrasing and no depth anywhere. Fewer queries at ten-plus
    # results each is worth more than every query at three. The free guest
    # endpoint still runs the full keyword list, so breadth is not lost.
    "linkedin_paid_max_queries": 60,
}

# Not in FETCH_DEFAULTS because it is a list, and every value there is coerced
# through max(1, int(...)).
_LINKEDIN_LEVELS_KEY = "linkedin_experience_levels"


def fetch_settings(config: dict) -> dict:
    settings = dict(FETCH_DEFAULTS)
    fetch_cfg = config.get("fetch") or {}
    for key, value in fetch_cfg.items():
        if key in settings:
            try:
                settings[key] = max(1, int(value))
            except (TypeError, ValueError):
                pass

    # None means "use the default"; an explicit empty list means "do not filter"
    # and must survive as an empty list rather than collapsing back to default.
    raw_levels = fetch_cfg.get(_LINKEDIN_LEVELS_KEY, None)
    if raw_levels is None:
        settings[_LINKEDIN_LEVELS_KEY] = None
    elif isinstance(raw_levels, (list, tuple)):
        settings[_LINKEDIN_LEVELS_KEY] = [str(v).strip() for v in raw_levels if str(v).strip()]
    else:
        settings[_LINKEDIN_LEVELS_KEY] = [
            p.strip() for p in str(raw_levels).split(",") if p.strip()]
    return settings


def _save_raw(jobs: list) -> None:
    """Persist raw_jobs.json mid-run.

    fetch_all used to write only after every source finished, so a run that
    died in LinkedIn - or a console the user closed - threw away thousands of
    board jobs that had already been collected successfully. Each source now
    checkpoints, and the file is always the best result so far.
    """
    with open(RAW_OUTPUT, "w", encoding="utf-8") as f:
        json.dump(jobs, f, indent=2, ensure_ascii=False)


# A job title is one line. Some boards render the location inside the same
# element, so it arrives as "Machine Learning Engineer, Tapestry\nMountain View,
# CA (HQ)" - one string, 58 characters, with a newline in the middle.
#
# That is not cosmetic. The title becomes an entry heading in the PDF, and a
# heading carrying a second line eats vertical space no amount of bullet
# trimming can recover: the Tapestry posting failed to fit two pages on four
# separate build runs, including one that spent 3 merges, 2 trims and 3 prunes
# on it. The engine was being asked to compensate for a scraping defect.
_TITLE_TAIL_RE = re.compile(r"\s*[\r\n]+.*$", re.S)


def clean_title(title: str) -> str:
    """First line only, whitespace collapsed."""
    text = _TITLE_TAIL_RE.sub("", (title or "").strip())
    return re.sub(r"\s{2,}", " ", text).strip()


def normalize_job(source, job_id, company, title, location, url, description, posted_at):
    return {
        "source": source,
        "source_job_id": str(job_id) if job_id else "",
        "company": clean_title(company),
        "title": clean_title(title),
        "location": (location or "").strip(),
        "url": (url or "").strip(),
        "description": (description or "").strip(),
        "posted_at": (posted_at or "").strip(),
    }


# ---------------------------------------------------------------------------
# Source 1a: LinkedIn -- Apify actor (primary)
# ---------------------------------------------------------------------------

def _linkedin_tpr(hours: int | None) -> str:
    """LinkedIn's freshness filter, in seconds, from posted_within_hours.

    This was pinned to r86400 - twenty-four hours - in both LinkedIn paths while
    config asked for a week, so six days of every window were never searched at
    all. Anything a run missed on the day it was posted was unreachable
    afterwards, which is a large part of why the big employers were so thinly
    represented: they post steadily and were only ever sampled one day deep.
    """
    if not hours or hours <= 0:
        return "r86400"
    return f"r{int(hours) * 3600}"


# LinkedIn's own experience-level facet. Every posting carries one, set by the
# employer when they list it.
#
#   1 Internship   2 Entry level   3 Associate
#   4 Mid-Senior   5 Director      6 Executive
#
# This is the single most expensive omission in the whole fetch. Measured on the
# 2026-08-12 run: 5027 postings fetched, 2474 of them - 49% - discarded by
# `seniority` immediately afterwards. Every one had been paid for. The Apify free
# plan was exhausted buying postings the filter was always going to reject.
#
# Levels 4-6 are ones no application would ever be sent to, so asking LinkedIn
# not to return them costs no reachable job and roughly halves the bill.
#
# Kept configurable rather than hard-coded because the tagging is employer-set
# and imperfect: if a run ever shows genuinely reachable roles missing, widening
# this to include 4 is the first thing to try, at roughly double the cost.
DEFAULT_LINKEDIN_EXPERIENCE_LEVELS = ("1", "2", "3")

# How hard to try when LinkedIn's guest endpoint says 429. The endpoint is free
# and the whole run is not latency-critical, so waiting is close to free - and
# the alternative is losing the query's remaining pages entirely.
_LINKEDIN_RL_RETRIES = 4
_LINKEDIN_RL_BACKOFF = 4.0


def apify_budget_remaining() -> "tuple[float, float] | None":
    """(spent_usd, monthly_limit_usd) for the current billing cycle, or None.

    Read before spending anything. The actor bills per dataset item, so the cost
    of a run is known in advance from `count` - which means overspending is
    always avoidable and never worth discovering afterwards.
    """
    if not APIFY_TOKEN:
        return None
    try:
        import urllib.request
        req = urllib.request.Request(
            "https://api.apify.com/v2/users/me/limits",
            headers={"Authorization": f"Bearer {APIFY_TOKEN}"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.load(resp)["data"]
        spent = float((data.get("current") or {}).get("monthlyUsageUsd") or 0.0)
        limit = float((data.get("limits") or {}).get("maxMonthlyUsageUsd") or 0.0)
        return spent, limit
    except Exception:
        return None          # never let a billing probe break a fetch


# What the actor charges per returned result. Its tiered pricing puts the FREE
# plan at $0.002 from 2026-08-14; before that everyone paid $0.001. Assuming the
# higher figure means the guard errs towards spending less.
APIFY_USD_PER_RESULT = 0.002


class LinkedInDailyCeilingExceeded(RuntimeError):
    """More new LinkedIn postings are available than the day's agreed ceiling.

    Raised instead of silently buying the extra, and instead of silently
    truncating: both hide a spending decision. The message carries the exact
    count so the choice can be made on numbers.

    LinkedIn is the only metered source. Greenhouse, Lever, Ashby, Workday,
    SmartRecruiters, Workable and BambooHR are free public APIs with no credit
    of any kind, as is LinkedIn's own guest endpoint - none of them are ever
    subject to this.
    """

    def __init__(self, available: int, ceiling: int, cost_usd: float):
        self.available, self.ceiling, self.cost_usd = available, ceiling, cost_usd
        super().__init__(
            f"{available} new LinkedIn posting(s) available today, ceiling is "
            f"{ceiling}. Fetching all of them would cost about "
            f"${cost_usd:.2f}. Raise fetch.linkedin_daily_ceiling to proceed."
        )


def linkedin_daily_check(available_new: int, ceiling: int | None) -> None:
    """Stop before spending past the day's ceiling.

    Deliberately raises rather than clamping. Clamping would keep the run
    inside budget, but it would also make "we saw 400 and took 100" and "there
    were only 100" look identical in the log - and the first of those is a
    decision worth surfacing, not absorbing.
    """
    if not ceiling or ceiling <= 0:
        return
    if available_new > ceiling:
        raise LinkedInDailyCeilingExceeded(
            available_new, ceiling, available_new * APIFY_USD_PER_RESULT)


def _linkedin_search_url(keyword: str, location: str, hours: int | None = None,
                         experience_levels: "tuple[str, ...] | list[str] | None" = None) -> str:
    levels = DEFAULT_LINKEDIN_EXPERIENCE_LEVELS if experience_levels is None else experience_levels
    url = (
        "https://www.linkedin.com/jobs/search/?"
        f"keywords={requests.utils.quote(keyword)}"
        f"&location={requests.utils.quote(location)}"
        f"&f_TPR={_linkedin_tpr(hours)}"
    )
    # An empty list means "do not filter", which is a legitimate choice; it must
    # not silently become an empty f_E that matches nothing.
    if levels:
        url += f"&f_E={','.join(str(v) for v in levels)}"
    return url


def fetch_linkedin_apify(keywords: list, max_results: int, location: str = "United States",
                         urls_per_run: int = 12, workers: int = 8,
                         posted_within_hours: int | None = None,
                         experience_levels: "tuple[str, ...] | list[str] | None" = None,
                         result_budget: int | None = None) -> list:
    """
    Uses the Apify curious_coder/linkedin-jobs-scraper actor.
    Input: LinkedIn search URLs (batched) + count.
    Actor ID: hKByXkMQaC5Qt9UMN

    The actor's `urls` field takes a list, but this used to call the actor once
    per keyword anyway - and an actor run costs ~40s of container startup no
    matter how little work it does. At 123 keywords that was 80+ minutes of
    almost pure overhead. Batching the URLs into a handful of runs collapses
    that to roughly one startup, and the remaining runs go in parallel.
    """
    if not APIFY_TOKEN:
        print("  [Apify] APIFY_TOKEN not set, skipping.")
        return []

    try:
        from apify_client import ApifyClient
    except ImportError:
        print("  [Apify] apify-client not installed. Run: pip install apify-client")
        return []

    if not keywords:
        return []

    # Cheapest possible exit first: if the cycle has nothing left, leave before
    # constructing a client or touching the actor at all. The free guest path
    # further down still runs, so a spent plan costs coverage, not the run.
    _budget = apify_budget_remaining()
    if _budget and _budget[1] and _budget[0] >= _budget[1]:
        print(f"  [Apify] SKIPPING - ${_budget[0]:.2f} of ${_budget[1]:.2f} "
              f"already used this cycle. The free guest API still runs.")
        return []

    batches = [keywords[i:i + urls_per_run] for i in range(0, len(keywords), urls_per_run)]
    per_url = max(25, max_results // max(len(keywords), 1))

    # A hard ceiling on what this run may ask for, independent of how many
    # queries the taxonomy produced. Without one, `count` is queries x per_url,
    # so widening the keyword list quietly multiplies the bill - which is how a
    # month of free plan went in two runs. The floor of 25 per URL applies per
    # query, so 152 queries could never ask for less than 3,800 results however
    # small max_results was set.
    if result_budget and result_budget > 0:
        per_url = max(1, min(per_url, result_budget // max(len(keywords), 1)))

    levels = DEFAULT_LINKEDIN_EXPERIENCE_LEVELS if experience_levels is None else experience_levels

    # Cost is known before the run: the actor bills per returned result. Check it
    # against what is actually left this cycle and shrink to fit rather than
    # discovering mid-run that the plan is exhausted.
    if _budget:
        spent, limit = _budget
        left = max(0.0, limit - spent)
        affordable = int(left / APIFY_USD_PER_RESULT) if APIFY_USD_PER_RESULT else 0
        print(f"  [Apify] plan: ${spent:.2f} of ${limit:.2f} used this cycle, "
              f"${left:.2f} left = ~{affordable} result(s)")
        if affordable <= 0:
            print("  [Apify] SKIPPING - no credit left this cycle. The free "
                  "guest API below still runs and costs nothing.")
            return []
        # Never spend more than half of what remains on a single run, so one
        # run can never leave the rest of the month with nothing.
        cap = max(1, min(per_url * len(keywords), affordable // 2))
        if cap < per_url * len(keywords):
            per_url = max(1, cap // max(len(keywords), 1))

    client = ApifyClient(APIFY_TOKEN)
    total = per_url * len(keywords)
    print(f"  [Apify] {len(keywords)} query(ies) x {per_url} result(s) "
          f"= up to {total} paid result(s) (~${total * APIFY_USD_PER_RESULT:.2f}); "
          f"experience levels f_E={','.join(levels) if levels else 'ALL'}")

    def run_batch(batch: list) -> list:
        out = []
        try:
            run_input = {
                "urls": [_linkedin_search_url(k, location, posted_within_hours, levels)
                         for k in batch],
                "count": per_url * len(batch),
            }
            run = client.actor("hKByXkMQaC5Qt9UMN").call(run_input=run_input)
            dataset_id = run["defaultDatasetId"] if isinstance(run, dict) else run.default_dataset_id
            for item in client.dataset(dataset_id).iterate_items():
                url = (
                    item.get("link") or item.get("jobUrl")
                    or item.get("url") or item.get("applyUrl") or ""
                )
                if not url:
                    continue
                job_id = url.rstrip("/").split("-")[-1]
                if not job_id.isdigit():
                    job_id = ""
                out.append((url, job_id, item))
        except Exception as e:
            print(f"  [Apify] Error for batch {batch[:2]}...: {e}")
        return out

    collected: list = []
    with ThreadPoolExecutor(max_workers=min(workers, len(batches))) as pool:
        for result in pool.map(run_batch, batches):
            collected.extend(result)

    # De-duplicate across batches before paying for any description fetch.
    seen_urls: set = set()
    unique = []
    for url, job_id, item in collected:
        if url in seen_urls:
            continue
        seen_urls.add(url)
        unique.append((url, job_id, item))

    # The actor usually returns descriptions inline; only the stragglers need a
    # request, and those go in parallel rather than one at a time.
    def with_description(entry):
        url, job_id, item = entry
        description = item.get("description") or item.get("descriptionHtml") or ""
        if not description and job_id:
            description = fetch_linkedin_description(job_id)
        return url, job_id, item, description

    jobs = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for url, job_id, item, description in pool.map(with_description, unique):
            jobs.append(normalize_job(
                source="linkedin",
                job_id=job_id or str(item.get("id", "")),
                company=item.get("companyName") or item.get("company") or "",
                title=item.get("title") or item.get("positionName") or "",
                location=item.get("location") or "",
                url=url,
                description=description,
                posted_at=(item.get("postedDate") or item.get("date") or item.get("postedAt") or "")[:10],
            ))

    print(f"  [Apify] {len(batches)} batched run(s) -> {len(jobs)} jobs")
    return jobs


# Source 1b: LinkedIn -- direct guest API (fallback if Apify fails)
# ---------------------------------------------------------------------------

def fetch_linkedin_description(job_id: str, attempts: int = 3) -> str:
    """Fetch full job description from LinkedIn guest job posting page.

    RETRIES ON 429, which it previously did not. The search phase backs off when
    rate limited but this did not, so a throttled description was stored as an
    empty string and the posting looked like one that simply had no text. That
    silently cost 455 of 1,994 stored LinkedIn jobs (23%) their descriptions -
    and a job with no description cannot be scored or turned into a resume, so
    each one is a job fetched and then wasted.

    Only 429 is retried. A 404 is a posting that is genuinely gone and retrying
    it just spends the rate limit that the throttled ones need.
    """
    url = f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}"
    for attempt in range(attempts):
        try:
            resp = requests.get(url, headers=HEADERS, timeout=15)
            if resp.status_code == 429:
                if attempt < attempts - 1:
                    time.sleep(2 ** attempt * 2)      # 2s, 4s
                    continue
                return ""
            if resp.status_code != 200:
                return ""
            soup = BeautifulSoup(resp.text, "html.parser")
            desc_div = soup.find("div", class_="description__text")
            if desc_div:
                return desc_div.get_text(separator=" ", strip=True)
            return ""
        except Exception:
            if attempt < attempts - 1:
                time.sleep(1)
                continue
            return ""
    return ""


def _linkedin_cards_for_keyword(keyword: str, location: str, per_kw: int,
                                posted_within_hours: int | None = None,
                                experience_levels: "tuple[str, ...] | list[str] | None" = None,
                                easy_apply: bool = False) -> list:
    """Search-result cards for one keyword. No description fetching here.

    This path is FREE - the public guest endpoint, no token and no paid actor -
    so it carries the same experience-level filter as the paid one not to save
    money but to spend the run's time on postings that can actually be used.

    `easy_apply` restricts the search to LinkedIn's Easy Apply facet.
    """
    levels = DEFAULT_LINKEDIN_EXPERIENCE_LEVELS if experience_levels is None else experience_levels
    found = []
    seen_ids: set[str] = set()
    start = 0
    rl_retries = 0
    while len(found) < per_kw:
        try:
            url = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
            params = {
                "keywords": keyword,
                "location": location,
                "start": start,
                "f_TPR": _linkedin_tpr(posted_within_hours),
                # Newest first, not most-relevant first.
                #
                # The default ordering is relevance, and relevance is stable:
                # every run walked the same "best" postings for a phrasing and
                # only reached genuinely new listings if it paged deep enough.
                # Sorting by date means the top of each page is what has been
                # posted since the last run, which is what a daily scrape wants
                # - and it matters more now the window is 7 days rather than 1.
                "sortBy": "DD",
            }
            if levels:
                params["f_E"] = ",".join(str(v) for v in levels)
            if easy_apply:
                # LinkedIn's own Easy Apply facet. The unfiltered search already
                # RETURNS Easy Apply postings mixed in - nothing was excluding
                # them - but they are never surfaced as a group, so a relevance
                # or date ordering can bury them behind offsite applications.
                # A dedicated pass asks for them directly.
                params["f_AL"] = "true"
            resp = requests.get(url, params=params, headers=HEADERS, timeout=20)
            if resp.status_code == 429:
                # RETRY this page, do not abandon the query.
                #
                # The old code slept 5s and then broke out of the loop, which
                # threw away everything that keyword had left to give - and a
                # 429 is a "come back shortly", not "there is nothing here".
                # Running every query twice (normal + Easy Apply) pushed the
                # 2026-08-14 scrape into 171 rate-limited queries, every one of
                # them silently abandoned, which is a far bigger loss of
                # coverage than the Easy Apply pass was ever going to add.
                if rl_retries >= _LINKEDIN_RL_RETRIES:
                    print(f"  [LinkedIn] '{keyword}' still limited after "
                          f"{rl_retries} retries - moving on with "
                          f"{len(found)} card(s)")
                    break
                wait = _LINKEDIN_RL_BACKOFF * (2 ** rl_retries)
                rl_retries += 1
                # Jitter, or every worker that hit the wall together wakes
                # together and recreates the burst.
                time.sleep(wait + random.uniform(0, wait / 2))
                continue
            if resp.status_code != 200:
                print(f"  [LinkedIn] HTTP {resp.status_code} for '{keyword}' start={start}")
                break

            soup = BeautifulSoup(resp.text, "html.parser")
            cards = soup.find_all("li")
            if not cards:
                break

            new_this_page = 0
            for card in cards:
                # data-entity-urn is on the inner div, not the <li>
                card_div = card.find("div", attrs={"data-entity-urn": True})
                if not card_div:
                    continue
                job_id = card_div.get("data-entity-urn", "").split(":")[-1]
                if not job_id or job_id in seen_ids:
                    continue
                seen_ids.add(job_id)

                title_el = card.find(class_="base-search-card__title")
                company_el = card.find(class_="base-search-card__subtitle")
                location_el = card.find(class_="job-search-card__location")
                link_el = card.find("a", class_="base-card__full-link")
                time_el = card.find("time")

                title = title_el.get_text(strip=True) if title_el else ""
                if not title:
                    continue

                found.append({
                    "job_id": job_id,
                    "title": title,
                    "company": company_el.get_text(strip=True) if company_el else "",
                    "location": location_el.get_text(strip=True) if location_el else "",
                    "url": (link_el["href"].split("?")[0] if link_el
                            else f"https://www.linkedin.com/jobs/view/{job_id}"),
                    "posted_at": time_el.get("datetime", "") if time_el else "",
                    # Which facet surfaced it. Merged across passes below, so a
                    # posting seen by both is still marked Easy Apply.
                    "easy_apply": easy_apply,
                })
                new_this_page += 1
                if len(found) >= per_kw:
                    break

            if new_this_page == 0:
                break  # no more results for this keyword
            start += 25

        except Exception as e:
            print(f"  [LinkedIn] Error for '{keyword}' start={start}: {e}")
            break

    return found


def fetch_linkedin_direct(keywords: list, max_results: int, location: str = "United States",
                          workers: int = 8,
                          posted_within_hours: int | None = None,
                          experience_levels: "tuple[str, ...] | list[str] | None" = None) -> list:
    """
    LinkedIn public guest job search - no API key, no scraper, no paid actor.
    Endpoint: linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search
    f_TPR is derived from posted_within_hours, not pinned to 24h.

    Search and description fetching are separate phases. Interleaving them meant
    every job cost a serial round trip plus a 0.3s sleep, so the descriptions -
    not the searching - were nearly all of the runtime. Now the search pages come
    back first, get de-duplicated once, and only the survivors are described,
    concurrently.
    """
    if not keywords:
        return []

    per_kw = max(25, max_results // max(len(keywords), 1))

    # Every query is run twice: once unrestricted, once against the Easy Apply
    # facet. The second pass is not redundant. An unrestricted search returns
    # Easy Apply postings mixed in - they were never being excluded - but they
    # compete with every offsite listing for the same page-one slots, so on a
    # popular query none may surface at all. Asking for them directly is the
    # only way to see the Easy Apply postings that ordering would bury, and it
    # costs nothing: the guest endpoint is free, and duplicates collapse below.
    cards: list = []
    passes = [(kw, False) for kw in keywords] + [(kw, True) for kw in keywords]
    # Half the usual concurrency, because there are now twice as many passes.
    # Running 304 of them 8-wide put 171 queries into rate limiting on the first
    # attempt; the request RATE is what the guest endpoint objects to, not the
    # total, so the fix is to spread the same work rather than to drop any of
    # it. Nothing here is latency-critical.
    lin_workers = max(2, min(workers, 8) // 2)
    with ThreadPoolExecutor(max_workers=min(lin_workers, len(passes))) as pool:
        futures = {
            pool.submit(_linkedin_cards_for_keyword, kw, location, per_kw,
                        posted_within_hours, experience_levels, easy): (kw, easy)
            for kw, easy in passes
        }
        for future in as_completed(futures):
            cards.extend(future.result())

    # One job can match several keywords, and an Easy Apply posting is returned
    # by both passes; describe it once.
    unique: dict[str, dict] = {}
    for card in cards:
        # An Easy Apply posting is returned by both passes; the flag is true if
        # EITHER pass saw it, so merge rather than let the first write win.
        prior = unique.setdefault(card["job_id"], card)
        prior["easy_apply"] = bool(prior.get("easy_apply") or card.get("easy_apply"))

    def describe(card: dict) -> dict:
        card["description"] = fetch_linkedin_description(card["job_id"])
        return card

    described: list = []
    # Half concurrency here too. The description endpoint is rate limited on the
    # same budget the searches just spent, and a description that 429s past its
    # retries comes back EMPTY - which used to ship the posting unvetted.
    with ThreadPoolExecutor(max_workers=lin_workers) as pool:
        described.extend(pool.map(describe, unique.values()))

    # Second sweep, serial, for whatever came back blank. A blank description
    # is not a job without requirements - it is a job whose requirements were
    # never read, so it bypasses the sponsorship, clearance and seniority
    # filters entirely and reaches the ranker as an unjudgeable stub. Nothing
    # here is latency-critical, so retry slowly rather than guess.
    blanks = [c for c in described if not (c.get("description") or "").strip()]
    if blanks:
        print(f"  [LinkedIn] re-fetching {len(blanks)} blank description(s)")
        for card in blanks:
            time.sleep(1.0 + random.uniform(0, 1.0))
            card["description"] = fetch_linkedin_description(card["job_id"])

    still_blank = [c for c in described if not (c.get("description") or "").strip()]
    if still_blank:
        # Dropped, not shipped. An unread posting cannot be filtered on
        # sponsorship or seniority, and ranking one spends tokens on a coin flip.
        print(f"  [LinkedIn] dropping {len(still_blank)} posting(s) with no "
              f"description - unfilterable")

    jobs = []
    for card in described:
        if (card.get("description") or "").strip():
            job = normalize_job(
                source="linkedin",
                job_id=card["job_id"],
                company=card["company"],
                title=card["title"],
                location=card["location"],
                url=card["url"],
                description=card.get("description", ""),
                posted_at=card["posted_at"],
            )
            job["easy_apply"] = bool(card.get("easy_apply"))
            jobs.append(job)

    easy = sum(1 for j in jobs if j.get("easy_apply"))
    print(f"  [LinkedIn] {len(keywords)} queries -> {len(unique)} unique jobs "
          f"-> {len(jobs)} described ({easy} Easy Apply)")
    return jobs


# ---------------------------------------------------------------------------
# Source 2: Adzuna free API
# ---------------------------------------------------------------------------

# Mapping from common location names to Adzuna country codes
_ADZUNA_COUNTRY_MAP = {
    "united states": "us", "usa": "us", "us": "us",
    "india": "in", "in": "in",
    "united kingdom": "gb", "uk": "gb", "gb": "gb",
    "canada": "ca", "ca": "ca",
    "australia": "au", "au": "au",
    "germany": "de", "de": "de",
    "france": "fr", "fr": "fr",
    "netherlands": "nl", "nl": "nl",
    "singapore": "sg", "sg": "sg",
    "new zealand": "nz", "nz": "nz",
    "brazil": "br", "br": "br",
    "mexico": "mx", "mx": "mx",
    "south africa": "za", "za": "za",
    "poland": "pl", "pl": "pl",
    "russia": "ru", "ru": "ru",
}


def fetch_adzuna(keywords, max_results, location: str = "United States", workers: int = 8):
    """Adzuna REST API -- free, no auth friction. One request per keyword, in parallel."""
    if not ADZUNA_APP_ID or not ADZUNA_APP_KEY:
        print("  [Adzuna] Credentials not set, skipping.")
        return []
    # The key goes into a URL QUERY STRING, and query strings are logged by
    # every hop that sees them. ADZUNA_APP_KEY was found holding an 8,000
    # character candidate profile - name, visa status, employment history -
    # which was being sent to a third party on every keyword, and 401ing.
    # An Adzuna key is a short hex token; anything else is a paste accident,
    # and sending it would leak whatever it really is.
    if len(ADZUNA_APP_KEY) > 64 or not re.fullmatch(r"[A-Za-z0-9_-]+", ADZUNA_APP_KEY):
        print(f"  [Adzuna] APP_KEY does not look like an API key "
              f"({len(ADZUNA_APP_KEY)} chars); skipping rather than sending it.")
        return []
    if not keywords:
        return []

    country_code = _ADZUNA_COUNTRY_MAP.get(location.lower().strip(), "us")

    def one(keyword: str) -> list:
        out = []
        try:
            url = (
                f"https://api.adzuna.com/v1/api/jobs/{country_code}/search/1"
                f"?app_id={ADZUNA_APP_ID}&app_key={ADZUNA_APP_KEY}"
                f"&what={requests.utils.quote(keyword)}"
                f"&max_days_old=1&results_per_page={max_results}"
                "&content-type=application/json"
            )
            resp = requests.get(url, timeout=30)
            resp.raise_for_status()
            for item in resp.json().get("results", []):
                out.append(normalize_job(
                    source="adzuna",
                    job_id=item.get("id", ""),
                    company=item.get("company", {}).get("display_name", ""),
                    title=item.get("title", ""),
                    location=item.get("location", {}).get("display_name", ""),
                    url=item.get("redirect_url", ""),
                    description=item.get("description", ""),
                    posted_at=(item.get("created", "") or "")[:10],
                ))
        except Exception as e:
            print(f"  [Adzuna] Error for '{keyword}': {e}")
        return out

    jobs = []
    with ThreadPoolExecutor(max_workers=min(workers, len(keywords))) as pool:
        for result in pool.map(one, keywords):
            jobs.extend(result)
    return jobs


# ---------------------------------------------------------------------------
# Source 3: Greenhouse board API (company-specific, free, no key needed)
# ---------------------------------------------------------------------------

def _in_parallel(fn, items: list, workers: int = 8) -> list:
    """Run a per-company fetcher across boards concurrently and flatten results.

    Board calls are independent and network-bound, so doing them one at a time
    left the run idle waiting on round trips.
    """
    out: list = []
    if not items:
        return out
    with ThreadPoolExecutor(max_workers=min(workers, len(items))) as pool:
        for result in pool.map(fn, items):
            out.extend(result)
    return out


def fetch_greenhouse(keywords, company_slugs, workers: int = 8):
    """Query Greenhouse boards for known AI/tech companies."""
    kw_lower = [k.lower() for k in keywords]

    def one(slug: str) -> list:
        jobs = []
        try:
            url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
            resp = requests.get(url, timeout=15)
            if resp.status_code != 200:
                return jobs
            data = resp.json()
            company_name = data.get("name", slug)
            for job in data.get("jobs", []):
                title = job.get("title", "")
                # Only include if title matches a keyword
                if not any(kw in title.lower() for kw in kw_lower):
                    continue
                jobs.append(normalize_job(
                    source="greenhouse",
                    job_id=job.get("id", ""),
                    company=company_name,
                    title=title,
                    location=job.get("location", {}).get("name", ""),
                    url=job.get("absolute_url", ""),
                    description=job.get("content", ""),
                    posted_at=(job.get("updated_at", "") or "")[:10],
                ))
        except Exception as e:
            print(f"  [Greenhouse] Error for '{slug}': {e}")
        return jobs

    return _in_parallel(one, list(company_slugs), workers)


# ---------------------------------------------------------------------------
# Source 4: Lever board API (public, no key needed)
# ---------------------------------------------------------------------------

def fetch_lever(keywords: list, company_slugs: list, workers: int = 8) -> list:
    """
    Lever public jobs API -- no auth required.
    Endpoint: https://api.lever.co/v0/postings/{slug}?mode=json&limit=50&skip=N
    Companies using Lever: Figma, Notion, Vercel, Airbnb, Lyft, Linear, etc.

    PAGINATES WITH `skip`, NOT `offset`. Lever silently IGNORES an unknown query
    parameter rather than erroring, so `offset` returned page one every time and
    the loop re-fetched the same 50 postings until the API stopped answering.
    It looked like it was working - 5,392 postings came back from 14 companies -
    but they were duplicates, and dedupe correctly collapsed them to 25.

    The cost was coverage, not correctness: only the FIRST 50 postings of each
    Lever company were ever visible, and the inflated raw count hid it.
    """
    kw_lower = [k.lower() for k in keywords]

    def one(slug: str) -> list:
        jobs = []
        try:
            offset = 0
            limit = 50
            while True:
                url = f"https://api.lever.co/v0/postings/{slug}?mode=json&limit={limit}&skip={offset}"
                resp = requests.get(url, headers=HEADERS, timeout=15)
                if resp.status_code != 200:
                    break
                data = resp.json()
                if not isinstance(data, list) or not data:
                    break
                for job in data:
                    title = job.get("text", "")
                    if not any(kw in title.lower() for kw in kw_lower):
                        continue
                    categories = job.get("categories", {})
                    commitment = categories.get("commitment", "")
                    if "intern" in commitment.lower():
                        continue
                    job_location = categories.get("location", "") or job.get("workplaceType", "")
                    description_html = ""
                    lists = job.get("lists", [])
                    for section in lists:
                        description_html += section.get("text", "") + "\n" + section.get("content", "") + "\n"
                    description_html += job.get("descriptionPlain", "") or ""
                    jobs.append(normalize_job(
                        source="lever",
                        job_id=job.get("id", ""),
                        company=job.get("company", slug),
                        title=title,
                        location=job_location,
                        url=job.get("hostedUrl", ""),
                        description=description_html.strip(),
                        posted_at="",
                    ))
                offset += limit
                if len(data) < limit:
                    break
        except Exception as e:
            print(f"  [Lever] Error for '{slug}': {e}")
        return jobs

    return _in_parallel(one, list(company_slugs), workers)


# ---------------------------------------------------------------------------
# Source 5: Ashby board API (public, no key needed)
# ---------------------------------------------------------------------------

def fetch_ashby(keywords: list, company_slugs: list, workers: int = 8) -> list:
    """
    Ashby public jobs API -- no auth required.
    Endpoint: GET https://api.ashbyhq.com/posting-api/job-board/{slug}
    Companies using Ashby: OpenAI, Notion, Ramp, Plaid, Perplexity, Linear, etc.

    REWRITTEN 2026-08-13. Ashby changed this API and the old call had been
    failing silently for every one of the 57 configured companies - the run log
    read "[Ashby] Returned 0 jobs in 6s", which looks like a quiet board rather
    than a broken one. Notion alone has 130 open postings.

    Two independent breakages, both of which had to be fixed to get anything:
      - POST now returns 401; the endpoint is GET and unauthenticated.
      - The payload key is `jobs`, not `jobPostings`, and a posting now carries
        `location` as a plain string instead of a `jobPostingLocations` list.
    A non-200 is no longer swallowed, because that is exactly what hid this.
    """
    kw_lower = [k.lower() for k in keywords]

    def one(slug: str) -> list:
        jobs = []
        try:
            url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
            resp = requests.get(url, headers=HEADERS, timeout=15)
            if resp.status_code != 200:
                print(f"  [Ashby] '{slug}' returned HTTP {resp.status_code}")
                return jobs
            data = resp.json()
            postings = data.get("jobs", [])
            for job in postings:
                title = job.get("title", "")
                if not any(kw in title.lower() for kw in kw_lower):
                    continue
                employment_type = job.get("employmentType", "")
                if "intern" in employment_type.lower():
                    continue
                location_name = job.get("location") or ""
                description = job.get("descriptionPlain", "") or job.get("descriptionHtml", "") or ""
                jobs.append(normalize_job(
                    source="ashby",
                    job_id=job.get("id", ""),
                    company=slug,
                    title=title,
                    location=location_name,
                    url=job.get("jobUrl", ""),
                    description=description,
                    posted_at=(job.get("publishedAt", "") or "")[:10],
                ))
        except Exception as e:
            print(f"  [Ashby] Error for '{slug}': {e}")
        return jobs

    return _in_parallel(one, list(company_slugs), workers)


# ---------------------------------------------------------------------------
# Source 6: Workday career sites (POST JSON API)
# ---------------------------------------------------------------------------

def fetch_workday_description(base_cxs: str, external_path: str) -> str:
    """The real job description for one Workday posting.

    The search endpoint does NOT return a description. It returns `bulletFields`,
    which is the requisition ID - "JR2021061" - and that was being stored as the
    job description for every Workday posting we have ever fetched. 126 of 138
    under-length descriptions in the store came from here.

    That is not a cosmetic problem: an 8-character description cannot be scored,
    cannot build a resume, and is ranked by the AI on its title alone, so these
    postings took top-200 slots they had not earned. The text lives one GET away,
    at the posting's externalPath under the same CXS base.
    """
    if not external_path:
        return ""
    try:
        resp = requests.get(f"{base_cxs}{external_path}", headers=HEADERS, timeout=20)
        if resp.status_code != 200:
            return ""
        html = (resp.json().get("jobPostingInfo") or {}).get("jobDescription") or ""
    except Exception:
        return ""
    text = BeautifulSoup(html, "html.parser").get_text(separator=" ", strip=True)
    return re.sub(r"\s+", " ", text).strip()


def fetch_workday(keywords: list, workday_companies: list, workers: int = 8) -> list:
    """
    Workday career sites -- POST JSON API, no auth needed.
    Each company entry is a dict: {slug, wd, site}
    URL: https://{slug}.{wd}.myworkdayjobs.com/wday/cxs/{slug}/{site}/jobs

    Descriptions are fetched in a SECOND pass, once titles have been matched.
    One extra request per posting is affordable for the few hundred that match a
    title fragment; it would not be for the ~49,800 these portals list.
    """
    kw_lower = [k.lower() for k in keywords]

    def one(company: dict) -> list:
        jobs = []
        slug = company.get("slug", "")
        wd = company.get("wd", "wd5")
        site = company.get("site", "")
        name = company.get("name", slug)
        if not slug or not site:
            return jobs
        try:
            base_url = f"https://{slug}.{wd}.myworkdayjobs.com"
            api_url = f"{base_url}/wday/cxs/{slug}/{site}/jobs"
            offset = 0
            limit = 20
            while True:
                resp = requests.post(
                    api_url,
                    json={"appliedFacets": {}, "limit": limit, "offset": offset, "searchText": ""},
                    headers={**HEADERS, "Content-Type": "application/json"},
                    timeout=20,
                )
                if resp.status_code != 200:
                    break
                data = resp.json()
                postings = data.get("jobPostings", [])
                if not postings:
                    break
                for job in postings:
                    title = job.get("title", "")
                    if not any(kw in title.lower() for kw in kw_lower):
                        continue
                    ext_path = job.get("externalPath", "")
                    job_url = f"{base_url}/en-US{ext_path}" if ext_path else ""
                    entry = normalize_job(
                        source="workday",
                        job_id=ext_path.split("/")[-1] if ext_path else "",
                        company=name,
                        title=title,
                        location=job.get("locationsText", ""),
                        url=job_url,
                        description="",          # filled by the second pass below
                        posted_at=(job.get("postedOn", "") or "")[:10],
                    )
                    entry["_cxs"] = f"{base_url}/wday/cxs/{slug}/{site}"
                    entry["_path"] = ext_path
                    jobs.append(entry)
                total = data.get("total", 0)
                offset += limit
                if offset >= total or offset >= 500:
                    break
        except Exception as e:
            print(f"  [Workday] Error for '{slug}': {e}")
        return jobs

    matched = _in_parallel(one, list(workday_companies), workers)

    # Second pass: one GET per title-matched posting, concurrently. Done here
    # rather than inside `one` so the description fetches are spread across every
    # company at once instead of serialising behind each portal's pagination.
    if matched:
        print(f"  [Workday] fetching {len(matched)} description(s)...")

        def describe(entry: dict) -> dict:
            entry["description"] = fetch_workday_description(
                entry.pop("_cxs", ""), entry.pop("_path", ""))
            return entry

        with ThreadPoolExecutor(max_workers=max(workers, 8)) as pool:
            matched = list(pool.map(describe, matched))
        empty = sum(1 for j in matched if not (j.get("description") or "").strip())
        if empty:
            print(f"  [Workday] {empty} posting(s) returned no description text")
    return matched


# ---------------------------------------------------------------------------
# Source 7: SmartRecruiters public Posting API
# ---------------------------------------------------------------------------

def fetch_smartrecruiters_description(company_id: str, posting_id: str) -> str:
    """Full description for one SmartRecruiters posting.

    The listings endpoint returns no body text, so the fetcher stored an empty
    description for every SmartRecruiters job. The text lives in
    `jobAd.sections` on the per-posting endpoint, split across
    companyDescription / jobDescription / qualifications / additionalInformation
    - all four are joined, because the requirements the scorer needs are in
    `qualifications`, not in `jobDescription`.
    """
    if not company_id or not posting_id:
        return ""
    try:
        resp = requests.get(
            f"https://api.smartrecruiters.com/v1/companies/{company_id}/postings/{posting_id}",
            headers=HEADERS, timeout=20)
        if resp.status_code != 200:
            return ""
        sections = (resp.json().get("jobAd") or {}).get("sections") or {}
    except Exception:
        return ""
    parts = []
    for key in ("jobDescription", "qualifications", "additionalInformation",
                "companyDescription"):
        html = (sections.get(key) or {}).get("text") or ""
        if html:
            parts.append(BeautifulSoup(html, "html.parser").get_text(" ", strip=True))
    return re.sub(r"\s+", " ", " ".join(parts)).strip()


def fetch_smartrecruiters(keywords: list, company_ids: list, workers: int = 8) -> list:
    """
    SmartRecruiters Posting API -- public GET, no auth.
    Endpoint: https://api.smartrecruiters.com/v1/companies/{id}/postings
    """
    kw_lower = [k.lower() for k in keywords]

    def one(company_id: str) -> list:
        jobs = []
        try:
            offset = 0
            limit = 100
            while True:
                url = (
                    f"https://api.smartrecruiters.com/v1/companies/{company_id}/postings"
                    f"?limit={limit}&offset={offset}"
                )
                resp = requests.get(url, headers=HEADERS, timeout=15)
                if resp.status_code != 200:
                    break
                data = resp.json()
                postings = data.get("content", [])
                if not postings:
                    break
                for job in postings:
                    title = job.get("name", "")
                    if not any(kw in title.lower() for kw in kw_lower):
                        continue
                    loc = job.get("location", {})
                    location_str = loc.get("city", "")
                    if loc.get("region"):
                        location_str += f", {loc['region']}"
                    if loc.get("country"):
                        location_str += f", {loc['country']}"
                    if loc.get("remote"):
                        location_str = "Remote" + (f" -- {location_str}" if location_str else "")
                    company_info = job.get("company", {})
                    company_name = company_info.get("name", company_id)
                    ref_url = job.get("ref", "")
                    posting_id = job.get("id", "")
                    entry = normalize_job(
                        source="smartrecruiters",
                        job_id=posting_id,
                        company=company_name,
                        title=title,
                        location=location_str.strip(", "),
                        url=ref_url,
                        description="",      # filled by the second pass below
                        posted_at=(job.get("releasedDate", "") or "")[:10],
                    )
                    # Drop foreign postings HERE, before the second pass spends
                    # an HTTP request each fetching their descriptions.
                    #
                    # This board is the only one that reports location as
                    # "City, Region, countrycode", and it is where every non-US
                    # posting on the board came from: 107 of them, 97 Bosch and
                    # 10 Experian, including German-language listings that were
                    # never reachable. filter_jobs drops them a step later
                    # anyway, so fetching the body is pure waste - and the
                    # description fetch is one request per posting.
                    if _flt.is_non_us_location(entry.get("location", "")):
                        continue
                    entry["_company_id"] = company_id
                    entry["_posting_id"] = posting_id
                    jobs.append(entry)
                total = data.get("totalFound", 0)
                offset += limit
                if offset >= total:
                    break
        except Exception as e:
            print(f"  [SmartRecruiters] Error for '{company_id}': {e}")
        return jobs

    matched = _in_parallel(one, list(company_ids), workers)

    # Second pass for descriptions, exactly as Workday needs. The postings list
    # endpoint carries no body text at all - this fetcher passed description=""
    # outright, so every SmartRecruiters job ever stored was unscoreable and
    # unbuildable. The text is in jobAd.sections on the per-posting endpoint.
    if matched:
        print(f"  [SmartRecruiters] fetching {len(matched)} description(s)...")

        def describe(entry: dict) -> dict:
            entry["description"] = fetch_smartrecruiters_description(
                entry.pop("_company_id", ""), entry.pop("_posting_id", ""))
            return entry

        with ThreadPoolExecutor(max_workers=max(workers, 8)) as pool:
            matched = list(pool.map(describe, matched))
        empty = sum(1 for j in matched if not (j.get("description") or "").strip())
        if empty:
            print(f"  [SmartRecruiters] {empty} posting(s) returned no description")
    return matched


# ---------------------------------------------------------------------------
# Source 8: Workable public widget API
# ---------------------------------------------------------------------------

def fetch_workable(keywords: list, company_slugs: list, workers: int = 8) -> list:
    """
    Workable public widget API -- GET, no auth.
    Endpoint: https://www.workable.com/api/accounts/{slug}?details=true
    """
    kw_lower = [k.lower() for k in keywords]

    def one(slug: str) -> list:
        jobs = []
        try:
            url = f"https://www.workable.com/api/accounts/{slug}?details=true"
            resp = requests.get(url, headers=HEADERS, timeout=15, allow_redirects=True)
            if resp.status_code != 200:
                return jobs
            data = resp.json()
            company_name = data.get("name", slug)
            for job in data.get("jobs", []):
                title = job.get("title", "")
                if not any(kw in title.lower() for kw in kw_lower):
                    continue
                location_parts = [job.get("city", ""), job.get("state", ""), job.get("country", "")]
                location_str = ", ".join(p for p in location_parts if p)
                if job.get("telecommuting"):
                    location_str = "Remote" + (f" -- {location_str}" if location_str else "")
                job_url = job.get("url", "") or job.get("shortlink", "")
                jobs.append(normalize_job(
                    source="workable",
                    job_id=job.get("shortcode", ""),
                    company=company_name,
                    title=title,
                    location=location_str,
                    url=job_url,
                    description=job.get("description", ""),
                    posted_at=(job.get("published_on", "") or "")[:10],
                ))
        except Exception as e:
            print(f"  [Workable] Error for '{slug}': {e}")
        return jobs

    return _in_parallel(one, list(company_slugs), workers)


# ---------------------------------------------------------------------------
# Source 9: BambooHR public careers API (undocumented)
# ---------------------------------------------------------------------------

def fetch_bamboohr(keywords: list, company_slugs: list, workers: int = 8) -> list:
    """
    BambooHR public careers -- tries JSON endpoint first, falls back to HTML parsing.
    JSON: https://{company}.bamboohr.com/careers/list (Accept: application/json)
    HTML: https://{company}.bamboohr.com/careers (parse with BeautifulSoup)
    """
    kw_lower = [k.lower() for k in keywords]

    def one(slug: str) -> list:
        try:
            fetched = _fetch_bamboohr_json(slug, kw_lower)
            if not fetched:
                fetched = _fetch_bamboohr_html(slug, kw_lower)
            return fetched
        except Exception as e:
            print(f"  [BambooHR] Error for '{slug}': {e}")
            return []

    return _in_parallel(one, list(company_slugs), workers)


def _fetch_bamboohr_json(slug: str, kw_lower: list) -> list:
    url = f"https://{slug}.bamboohr.com/careers/list"
    resp = requests.get(url, headers={**HEADERS, "Accept": "application/json"}, timeout=15)
    if resp.status_code != 200 or "json" not in resp.headers.get("content-type", ""):
        return []
    data = resp.json()
    result_list = data if isinstance(data, list) else data.get("result", [])
    jobs = []
    for job in result_list:
        title = job.get("jobOpeningName", "") or job.get("title", "")
        if not any(kw in title.lower() for kw in kw_lower):
            continue
        loc = job.get("location", {})
        if isinstance(loc, dict):
            location_str = f"{loc.get('city', '')}, {loc.get('state', '')}".strip(", ")
        else:
            location_str = str(loc)
        job_id = str(job.get("id", ""))
        jobs.append(normalize_job(
            source="bamboohr",
            job_id=job_id,
            company=slug,
            title=title,
            location=location_str,
            url=f"https://{slug}.bamboohr.com/careers/{job_id}",
            description=job.get("description", ""),
            posted_at=(job.get("dateCreated", "") or "")[:10],
        ))
    return jobs


def _fetch_bamboohr_html(slug: str, kw_lower: list) -> list:
    url = f"https://{slug}.bamboohr.com/careers"
    resp = requests.get(url, headers=HEADERS, timeout=15)
    if resp.status_code != 200:
        return []
    soup = BeautifulSoup(resp.text, "html.parser")
    jobs = []
    for link in soup.find_all("a", href=True):
        href = link.get("href", "")
        if "/careers/" not in href or "/detail" in href:
            continue
        title = link.get_text(strip=True)
        if not title or not any(kw in title.lower() for kw in kw_lower):
            continue
        job_id_match = re.search(r"/careers/(\d+)", href)
        job_id = job_id_match.group(1) if job_id_match else ""
        job_url = href if href.startswith("http") else f"https://{slug}.bamboohr.com{href}"
        parent = link.find_parent("div") or link.find_parent("li")
        location_str = ""
        if parent:
            loc_el = parent.find(class_=re.compile(r"location|loc", re.I))
            if loc_el:
                location_str = loc_el.get_text(strip=True)
        jobs.append(normalize_job(
            source="bamboohr",
            job_id=job_id,
            company=slug,
            title=title,
            location=location_str,
            url=job_url,
            description="",
            posted_at="",
        ))
    return jobs


def load_query_budget(config: dict, limit: int) -> list:
    """The capped, diverse query list for the keyword-driven sources."""
    try:
        try:
            from categories import broad_search_keywords
        except ImportError:
            from src.categories import broad_search_keywords
        return broad_search_keywords(config, limit=limit)
    except Exception as exc:
        print(f"  [categories] broad query selection unavailable ({exc}); falling back.")
        search, _ = load_keyword_sets(config)
        return search[:limit]


def load_keyword_sets(config: dict) -> tuple[list, list]:
    """(search queries, title fragments) for the selected job categories.

    Search queries are full phrases sent to LinkedIn/Adzuna ("backend engineer
    new grad"). Title fragments are short ("backend engineer") and are what the
    board APIs must match against - a board job titled "Backend Engineer II"
    does not contain the phrase "backend engineer new grad", so matching boards
    against search queries threw away nearly everything they returned.
    """
    search = list(config.get("keywords") or [])
    titles = []
    try:
        try:
            from categories import search_keywords, title_keywords
        except ImportError:
            from src.categories import search_keywords, title_keywords
        search = search_keywords(config) or search
        titles = title_keywords(config)
    except Exception as exc:
        print(f"  [categories] taxonomy unavailable ({exc}); using config keywords only.")

    if not titles:
        # Derive short fragments from the search phrases so board matching still
        # works without the taxonomy.
        noise = {"new", "grad", "entry", "level", "i", "ii", "junior", "graduate"}
        for phrase in search:
            words = [w for w in str(phrase).lower().split() if w not in noise]
            if len(words) >= 2:
                titles.append(" ".join(words[:2]))
            elif words:
                titles.append(words[0])
        titles = sorted(set(titles))

    return search, titles


def fetch_all():
    started = time.time()
    config = load_config()
    settings = fetch_settings(config)
    workers = settings["workers"]

    all_keywords, title_fragments = load_keyword_sets(config)
    # Boards match locally on title fragments, so they keep the full taxonomy.
    # Only LinkedIn/Adzuna pay per query, and only they are capped.
    keywords = load_query_budget(config, settings["linkedin_max_queries"])
    print(f"[fetch] {len(all_keywords)} taxonomy query(ies), "
          f"{len(title_fragments)} title fragment(s) from the selected categories.")
    print(f"[fetch] keyword-driven sources capped to {len(keywords)} query(ies); "
          f"{workers} workers.")
    location = config["filters"]["location"]
    max_results = config["filters"]["max_results"]
    # The same window filter_jobs enforces after the fact. Passing it to
    # LinkedIn as well means the search returns the window we actually want,
    # instead of one day's worth that then gets filtered for freshness again.
    posted_within_hours = config["filters"].get("posted_within_hours")
    print(f"[fetch] freshness window: {posted_within_hours or 24}h")
    greenhouse_companies = config.get("greenhouse_companies", [])
    lever_companies = config.get("lever_companies", [])
    ashby_companies = config.get("ashby_companies", [])
    workday_companies = config.get("workday_companies", [])
    smartrecruiters_companies = config.get("smartrecruiters_companies", [])
    workable_companies = config.get("workable_companies", [])
    bamboohr_companies = config.get("bamboohr_companies", [])

    all_jobs = []

    # ── Auto-apply platforms first (these jobs can be submitted automatically) ──

    def run_source(label: str, companies: list, fn) -> None:
        """Run one board source, report it, and checkpoint raw_jobs.json."""
        if not companies:
            return
        t0 = time.time()
        print(f"[fetch] Fetching from {label} ({len(companies)} companies)...")
        try:
            found = fn()
        except Exception as e:
            print(f"  [{label}] FAILED: {e}")
            return
        all_jobs.extend(found)
        print(f"  [{label}] Returned {len(found)} jobs in {time.time() - t0:.0f}s")
        _save_raw(all_jobs)

    run_source("Greenhouse", greenhouse_companies,
               lambda: fetch_greenhouse(title_fragments, greenhouse_companies, workers))
    run_source("Lever", lever_companies,
               lambda: fetch_lever(title_fragments, lever_companies, workers))
    run_source("Ashby", ashby_companies,
               lambda: fetch_ashby(title_fragments, ashby_companies, workers))
    run_source("Workday", workday_companies,
               lambda: fetch_workday(title_fragments, workday_companies, workers))
    run_source("SmartRecruiters", smartrecruiters_companies,
               lambda: fetch_smartrecruiters(title_fragments, smartrecruiters_companies, workers))
    run_source("Workable", workable_companies,
               lambda: fetch_workable(title_fragments, workable_companies, workers))
    run_source("BambooHR", bamboohr_companies,
               lambda: fetch_bamboohr(title_fragments, bamboohr_companies, workers))

    print(f"\n[fetch] Auto-apply sources: {len(all_jobs)} jobs "
          f"({time.time() - started:.0f}s elapsed)")

    # ── Passive sources (manual apply only) ────────────────────────────────────

    # --- LinkedIn ---------------------------------------------------------
    # ORDER MATTERS, and it is the opposite of what it used to be. The paid
    # Apify actor used to run first, which meant it was billed for postings the
    # FREE guest endpoint fetched moments later in the same run. Free first,
    # paid last, and paid only for what is left over.
    t0 = time.time()
    print("[fetch] Fetching LinkedIn jobs (direct guest API - free)...")
    try:
        direct_jobs = fetch_linkedin_direct(
            keywords, max_results, location=location, workers=workers,
            posted_within_hours=posted_within_hours,
            experience_levels=settings.get(_LINKEDIN_LEVELS_KEY),
        )
    except Exception as e:
        print(f"  [LinkedIn direct] FAILED: {e}")
        direct_jobs = []
    print(f"  [LinkedIn direct] Returned {len(direct_jobs)} jobs "
          f"in {time.time() - t0:.0f}s")

    # Everything reachable without spending: the free boards and guest results
    # from THIS run, plus every posting already stored from previous runs.
    covered = linkedin_gap.covered_companies(config)
    already = linkedin_gap.stored_keys(DB_PATH)
    free_haul = list(all_jobs) + direct_jobs
    free_keys = set(already)
    for job in free_haul:
        free_keys |= linkedin_gap.job_keys(job)
    print(f"[fetch] free coverage: {len(covered)} company board(s), "
          f"{len(already)} posting(s) already stored, "
          f"{len(free_haul)} fetched free this run.")

    # Gap-filter BEFORE slicing, and put the hand-written company queries at the
    # head of the paid slice. Both matter:
    #
    #   Filtering after slicing would have filtered the wrong 60 - every dropped
    #   query lives in the config `keywords:` list, which the taxonomy ordering
    #   puts past position 60, so the paid slice was 60 discipline searches and
    #   the gap filter had nothing to do.
    #
    #   Ordering matters because those same company queries are the ONLY reason
    #   to pay at all. Google, Meta, Apple, Netflix and Uber are on no board we
    #   can read; a generic "backend engineer new grad" is something the free
    #   guest endpoint already ran, in full, moments ago. Buying the generic
    #   slice first spends the day's ceiling on the one thing we got for free.
    named = list(config.get("keywords") or [])
    named_set = set(named)
    prioritised = named + [k for k in keywords if k not in named_set]
    prioritised, dropped = linkedin_gap.gap_queries(prioritised, covered)
    paid_keywords = prioritised[
        :max(1, settings.get("linkedin_paid_max_queries") or len(prioritised))]
    if dropped:
        print(f"[fetch] {len(dropped)} paid query(ies) dropped as already free: "
              + ", ".join(dropped[:8]) + ("..." if len(dropped) > 8 else ""))

    t0 = time.time()
    # LUMEN_FREE_ONLY=1 runs everything free and buys nothing. The residual
    # guard drops duplicates only AFTER the actor has billed for them, so a
    # same-day re-run - to pick up a board that was broken the first time, say -
    # would pay full price for postings it already holds. This is the only way
    # to re-run the free sources without that.
    if os.getenv("LUMEN_FREE_ONLY", "").strip() in ("1", "true", "yes"):
        print("[fetch] LUMEN_FREE_ONLY set - skipping the paid LinkedIn path. "
              "Nothing will be bought this run.")
        apify_jobs = []
    elif not paid_keywords:
        print("[fetch] no paid LinkedIn queries left after gap filtering - "
              "free sources cover every named employer. Nothing bought.")
        apify_jobs = []
    else:
        print(f"[fetch] Fetching LinkedIn jobs (Apify - PAID, "
              f"{len(paid_keywords)} residual query(ies))...")
        try:
            apify_jobs = fetch_linkedin_apify(
                paid_keywords, max_results, location=location,
                urls_per_run=settings["apify_urls_per_run"], workers=workers,
                posted_within_hours=posted_within_hours,
                experience_levels=settings.get(_LINKEDIN_LEVELS_KEY),
                result_budget=settings.get("linkedin_result_budget"),
            )
        except Exception as e:
            print(f"  [Apify] FAILED: {e}")
            apify_jobs = []

    # What the paid path actually bought that nothing free could reach. This is
    # the number worth watching: if the wasted share is high, the paid queries
    # are pointed at the wrong employers and no daily cap will fix that.
    print("  [" + linkedin_gap.overlap_report(free_haul, apify_jobs, already) + "]")
    paid_new = linkedin_gap.residual(apify_jobs, free_keys)

    # Screen the paid haul for eligibility HERE as well as in filter_jobs.
    # filter_jobs would drop these anyway, but it runs after the daily ceiling
    # has already been measured - so a day that bought 100 senior roles looked
    # identical to one that bought 100 reachable ones. The 100/day ceiling is
    # only a meaningful bar if it counts postings that can actually be applied
    # to. Screening is best-effort: anything that cannot be judged is KEPT and
    # left for filter_jobs, because dropping it here would be invisible.
    eligible = []
    ineligible = 0
    for job in paid_new:
        title, desc = job.get("title") or "", job.get("description") or ""
        try:
            reachable = (_flt.is_entry_level(title, desc)
                         and not _flt.requires_phd_only(title, desc)
                         and not _flt.is_not_full_time(title, desc)
                         and not _flt.requires_no_sponsorship(title, desc))
        except Exception:
            reachable = True
        if reachable:
            eligible.append(job)
        else:
            ineligible += 1
    if ineligible:
        print(f"  [LinkedIn paid] {ineligible} of {len(paid_new)} new posting(s) "
              f"are senior, PhD-only, or refuse visa sponsorship - they do not "
              f"count against the daily ceiling.")
    paid_new = eligible

    linkedin_daily_check(len(paid_new), settings.get("linkedin_daily_ceiling"))

    merged_linkedin = direct_jobs + paid_new
    print(f"  [LinkedIn merged] {len(direct_jobs)} free + {len(paid_new)} paid-new "
          f"= {len(merged_linkedin)} jobs in {time.time() - t0:.0f}s")
    all_jobs.extend(merged_linkedin)
    _save_raw(all_jobs)

    # --- Adzuna ---
    t0 = time.time()
    print("[fetch] Fetching from Adzuna...")
    try:
        adzuna_jobs = fetch_adzuna(keywords, max_results, location=location, workers=workers)
    except Exception as e:
        print(f"  [Adzuna] FAILED: {e}")
        adzuna_jobs = []
    print(f"  [Adzuna] Returned {len(adzuna_jobs)} jobs in {time.time() - t0:.0f}s")
    all_jobs.extend(adzuna_jobs)

    _save_raw(all_jobs)

    print(f"\n[fetch] Total raw jobs: {len(all_jobs)} -> saved to {RAW_OUTPUT}")
    print(f"[fetch] Completed in {time.time() - started:.0f}s")
    return all_jobs


if __name__ == "__main__":
    fetch_all()

