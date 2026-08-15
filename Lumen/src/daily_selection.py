"""Pick the best N postings from a day's fetch, in layers.

The 14-day backlog is already collected, so the steady state is different work:
a small number of genuinely new postings arrive each day and the job is to rank
them and keep the best hundred. That is a selection problem, not a volume one -
fetching more does not help once the good ones are already in hand, and on a
metered scraper it actively hurts.

The layers, in the order they decide:

  1. SENIORITY      new grad and entry first, then early-mid, then stretch.
                    This is the layer that matters most: a perfect posting at
                    the wrong level is unreachable, so no amount of company
                    prestige can promote it above a reachable one.

  2. COMPANY        well-known employers ahead of startups. Both are kept -
                    this orders, it never excludes - because a startup posting
                    that survived every filter is still worth applying to.

  3. SPONSORSHIP    H1B-likely ahead of silent postings within the same band.

  4. FIT            the AI ranker's score, then recency as the final tie-break.

Each layer only breaks ties inside the one above it, so the ordering is
lexicographic and every layer's intent survives.
"""
from __future__ import annotations

import re

# ── layer 2: how well known the employer is ────────────────────────────────
#
# Prominence is not the same axis as H1B sponsorship, though they overlap
# heavily. A company can sponsor readily and be unknown; the point here is
# whether the name carries weight on a resume and whether the posting is
# competitive enough to be worth ranking first.
#
# Deliberately a small, hand-kept list rather than anything inferred. Guessing
# prominence from signals like headcount or funding would quietly demote good
# employers nobody thought to check, and this only ORDERS - being absent costs
# a posting position, never its place in the run.

PROMINENCE_TOP = 0        # household names and the top AI labs
PROMINENCE_KNOWN = 1      # established, widely recognised in the industry
PROMINENCE_OTHER = 2      # everything else, startups included

_TOP_COMPANIES = {
    # Big tech
    "google", "alphabet", "amazon", "microsoft", "meta", "facebook", "apple",
    "netflix", "nvidia", "tesla", "ibm", "intel", "oracle", "salesforce",
    "adobe", "qualcomm", "cisco", "broadcom", "amd", "spacex",
    # Top AI labs
    "openai", "anthropic", "deepmind", "google deepmind", "mistral",
    "scale ai", "perplexity", "cohere", "xai",
    # Tier-one tech, widely recognised
    "stripe", "databricks", "snowflake", "palantir", "airbnb", "uber", "lyft",
    "linkedin", "paypal", "block", "square", "coinbase", "pinterest",
    "snap", "spotify", "twitch", "dropbox", "zoom", "atlassian", "shopify",
    "servicenow", "workday", "vmware", "dell", "hp", "hpe", "sap",
    # Finance and quant, which recruit heavily at this level
    "goldman sachs", "morgan stanley", "jpmorgan", "jp morgan", "citadel",
    "two sigma", "jane street", "hudson river trading", "de shaw",
    "bloomberg", "capital one", "american express", "visa", "mastercard",
    "blackrock", "fidelity", "schwab", "wells fargo", "bank of america",
}

_KNOWN_COMPANIES = {
    "cloudflare", "datadog", "hashicorp", "mongodb", "elastic", "confluent",
    "cockroachdb", "redis", "gitlab", "github", "docker", "canonical",
    "reddit", "discord", "notion", "figma", "canva", "airtable", "asana",
    "slack", "zendesk", "hubspot", "twilio", "sendgrid", "okta", "auth0",
    "brex", "ramp", "rippling", "plaid", "affirm", "chime", "robinhood",
    "doordash", "instacart", "grubhub", "opendoor", "zillow", "redfin",
    "roblox", "unity", "epic games", "riot games", "electronic arts",
    "waymo", "cruise", "rivian", "lucid", "zoox", "aurora", "nuro",
    "samsara", "verkada", "anduril", "applied intuition",
    "vercel", "supabase", "retool", "linear", "sentry", "postman",
    "anyscale", "together ai", "hugging face", "weights & biases", "wandb",
    "abridge", "glean", "sierra", "harvey", "cursor", "anysphere",
    "intuit", "autodesk", "splunk", "nutanix", "pure storage", "netapp",
    "ea", "activision", "sony", "nintendo", "disney", "warner",
    "walmart", "target", "costco", "nike", "starbucks", "mcdonald",
    "johnson & johnson", "pfizer", "moderna", "genentech", "illumina",
    "boeing", "lockheed", "raytheon", "northrop", "general dynamics",
    "ge", "siemens", "honeywell", "3m", "caterpillar", "john deere",
    "at&t", "verizon", "t-mobile", "comcast", "charter",
    "united airlines", "delta", "american airlines", "southwest",
}

# Longest first, so "google deepmind" wins over "google" and the more specific
# label decides.
_TOP_SORTED = sorted(_TOP_COMPANIES, key=len, reverse=True)
_KNOWN_SORTED = sorted(_KNOWN_COMPANIES, key=len, reverse=True)

# Corporate suffixes, stripped before matching so "Stripe, Inc." and "Stripe"
# are one company.
_SUFFIX_RE = re.compile(
    r"[\s,]+(?:inc|inc\.|llc|l\.l\.c\.|ltd|ltd\.|limited|corp|corp\.|"
    r"corporation|co|co\.|company|plc|gmbh|ag|sa|nv|bv|pvt|private)\b\.?$",
    re.IGNORECASE)


def normalize_company(name: str) -> str:
    """Lowercased, de-suffixed company name for matching."""
    text = (name or "").strip().lower()
    # Repeat: "Foo Technologies, Inc." carries two strippable tails.
    for _ in range(3):
        stripped = _SUFFIX_RE.sub("", text).strip()
        if stripped == text:
            break
        text = stripped
    return text


def company_prominence(name: str) -> int:
    """PROMINENCE_TOP / _KNOWN / _OTHER for this employer.

    Word-boundary matching, not substring: "Applecart" is not Apple, and
    "Metabase" is not Meta. That distinction is the whole reason this is not a
    one-line `in` check.
    """
    text = normalize_company(name)
    if not text:
        return PROMINENCE_OTHER
    for bucket, names in ((PROMINENCE_TOP, _TOP_SORTED),
                          (PROMINENCE_KNOWN, _KNOWN_SORTED)):
        for candidate in names:
            if re.search(rf"(?<![a-z0-9]){re.escape(candidate)}(?![a-z0-9])", text):
                return bucket
    return PROMINENCE_OTHER


# ── the ordering ───────────────────────────────────────────────────────────

# Mirrors filter_jobs.TIER_PRIORITY. Imported lazily so this module can be used
# and tested without pulling in the whole filter stack.
_DEFAULT_TIER_RANK = 2


def _score(job: dict) -> float:
    try:
        return float(job.get("ai_score") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def selection_key(job: dict) -> tuple:
    """Sort key implementing the layered priority. Lower sorts first."""
    try:
        tier = int(job.get("tier_rank", _DEFAULT_TIER_RANK))
    except (TypeError, ValueError):
        tier = _DEFAULT_TIER_RANK
    return (
        tier,                                        # 1. reachable levels first
        company_prominence(job.get("company") or ""),  # 2. well known first
        0 if job.get("h1b_friendly") else 1,         # 3. sponsor-likely first
        -_score(job),                                # 4. best fit first
        str(job.get("posted_at") or "")[::-1],       #    newest as a tie-break
    )


def rank(jobs: list) -> list:
    """Every posting, ordered best-first. Nothing is dropped."""
    return sorted(jobs or [], key=selection_key)


def select_daily(jobs: list, limit: int = 100, seen_keys: set | None = None) -> list:
    """The best `limit` postings, de-duplicated.

    `seen_keys` carries the identities already stored from previous days, so a
    posting that merely stayed on the board does not consume one of today's
    hundred slots. Without it the daily list silently refills with yesterday's
    jobs and genuinely new postings fall off the bottom.
    """
    seen = set(seen_keys or ())
    out = []
    for job in rank(jobs):
        keys = {k for k in (
            (job.get("url") or "").strip(),
            (job.get("source_job_id") or "").strip(),
        ) if k}
        if keys & seen:
            continue
        seen |= keys
        out.append(job)
        if limit and len(out) >= limit:
            break
    return out


def summarise(selected: list) -> str:
    """One line describing what a day's selection actually contains.

    A hundred jobs that are all generic SWE at unknown companies is a bad day
    that looks identical to a good one in a bare count, so the mix is reported
    rather than left to be discovered later.
    """
    if not selected:
        return "0 selected"
    tiers: dict[int, int] = {}
    prom = {PROMINENCE_TOP: 0, PROMINENCE_KNOWN: 0, PROMINENCE_OTHER: 0}
    for job in selected:
        try:
            tier = int(job.get("tier_rank", _DEFAULT_TIER_RANK))
        except (TypeError, ValueError):
            tier = _DEFAULT_TIER_RANK
        tiers[tier] = tiers.get(tier, 0) + 1
        prom[company_prominence(job.get("company") or "")] += 1
    tier_text = ", ".join(f"tier{t}={n}" for t, n in sorted(tiers.items()))
    return (f"{len(selected)} selected | {tier_text} | "
            f"top={prom[PROMINENCE_TOP]} known={prom[PROMINENCE_KNOWN]} "
            f"other={prom[PROMINENCE_OTHER]}")
