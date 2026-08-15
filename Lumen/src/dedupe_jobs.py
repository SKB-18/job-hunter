"""
dedupe_jobs.py
Deduplicates filtered_jobs.json by URL and normalized company|title|location key.
Outputs deduped_jobs.json.

Deliberately uncapped. `max_results` is a *scrape* budget - it limits how many
postings each source is asked for in fetch_jobs - and applying it a second time
here truncated the database instead. Because the sort below puts auto-apply
boards first, a run that filtered 440 Greenhouse and 595 LinkedIn jobs filled
all 400 slots with Greenhouse and dropped every LinkedIn job before it reached
SQLite, which is why the dashboard showed a single source. The store accumulates
across runs; only fetching is budgeted.
"""
import hashlib
import json
import os
import re
import yaml

# ── Path resolution ─────────────────────────────────────────────────────────
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTPUT_DIR = os.path.join(BASE_DIR, "output")

FILTERED_INPUT = os.path.join(OUTPUT_DIR, "filtered_jobs.json")
DEDUPED_OUTPUT = os.path.join(OUTPUT_DIR, "deduped_jobs.json")


def load_config():
    with open(os.path.join(BASE_DIR, "config.yaml"), encoding="utf-8") as f:
        return yaml.safe_load(f)


def normalize_text(text: str) -> str:
    """Lowercase, strip punctuation, collapse whitespace."""
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", "", text.lower())).strip()


# Full state names -> the postal abbreviation, so "San Francisco, California"
# and "San Francisco, CA" reduce to the same string. Boards disagree on which
# form they emit - LinkedIn writes "CA", Ashby writes "California" - and because
# location was part of the dedupe key, the SAME posting arriving from two boards
# read as two different jobs. It was then re-scored, entered the top picks, and
# rebuilt a resume that already existed, overwriting it.
_STATE_NAMES = {
    "alabama": "al", "alaska": "ak", "arizona": "az", "arkansas": "ar",
    "california": "ca", "colorado": "co", "connecticut": "ct", "delaware": "de",
    "florida": "fl", "georgia": "ga", "hawaii": "hi", "idaho": "id",
    "illinois": "il", "indiana": "in", "iowa": "ia", "kansas": "ks",
    "kentucky": "ky", "louisiana": "la", "maine": "me", "maryland": "md",
    "massachusetts": "ma", "michigan": "mi", "minnesota": "mn",
    "mississippi": "ms", "missouri": "mo", "montana": "mt", "nebraska": "ne",
    "nevada": "nv", "new hampshire": "nh", "new jersey": "nj",
    "new mexico": "nm", "new york": "ny", "north carolina": "nc",
    "north dakota": "nd", "ohio": "oh", "oklahoma": "ok", "oregon": "or",
    "pennsylvania": "pa", "rhode island": "ri", "south carolina": "sc",
    "south dakota": "sd", "tennessee": "tn", "texas": "tx", "utah": "ut",
    "vermont": "vt", "virginia": "va", "washington": "wa",
    "west virginia": "wv", "wisconsin": "wi", "wyoming": "wy",
    "district of columbia": "dc",
}

# Noise that varies between boards for one posting: country suffixes, and the
# work-arrangement tags some boards append to the city.
_LOCATION_NOISE = re.compile(
    r"\b(?:united states of america|united states|usa|us|remote|hybrid|onsite|"
    r"on site|in office|flexible)\b", re.I,
)


def normalize_location(location: str) -> str:
    """A comparable form of a location string.

    "San Francisco, California", "San Francisco, CA" and "San Francisco, CA, US"
    all reduce to "san francisco ca". Multi-city strings keep only the first
    city, because a posting listed as "SF; Seattle; NYC" is one opening.
    """
    text = (location or "").lower()
    text = text.split(";")[0]                      # "SF; Seattle" -> "SF"
    text = _LOCATION_NOISE.sub(" ", text)
    for full, abbr in _STATE_NAMES.items():
        text = re.sub(rf"\b{re.escape(full)}\b", abbr, text)
    return normalize_text(text)


def make_description_key(job: dict) -> str | None:
    """Company + location + a hash of the posting body, or None if unusable.

    Catches the same opening relisted under a cosmetically different title
    ("Software Engineer, Backend" vs "Backend Software Engineer (Hybrid)"), which
    slips past both the URL set and the title key.

    Company and location stay IN the key on purpose. Large employers reuse one
    boilerplate body across genuinely different openings, and hashing the body
    alone would collapse a Seattle req and an Austin req into one - silently
    losing a real job, which costs far more than a duplicate does. Short bodies
    are skipped entirely: a truncated card is boilerplate by definition and
    would over-collapse.
    """
    body = normalize_text(job.get("description") or "")
    if len(body) < 400:
        return None
    digest = hashlib.sha1(body.encode("utf-8")).hexdigest()
    return f"{normalize_text(job.get('company', ''))}|" \
           f"{normalize_location(job.get('location', ''))}|{digest}"


# How alike two bodies must be to count as the same posting. Chosen from the
# measured distribution: genuine re-listings of one req scored 0.90+ (identical
# boilerplate, only the city line differs), while distinct reqs at the same
# company and title scored 0.01-0.05. Nothing real sits near the middle, so the
# threshold is not delicate.
SAME_BODY_RATIO = 0.85

# Below this there is not enough text to judge, so the shared company+title is
# allowed to decide. A card with no body is a truncated copy of a real posting,
# not a different job.
_JUDGEABLE_CHARS = 400


def _body_tokens(text: str) -> set:
    return set(normalize_text(text or "").split())


def same_posting(a: dict, b: dict) -> bool:
    """Are these two rows the same opening, given they share company and title?

    Compared on token overlap rather than SequenceMatcher: the bodies run to
    thousands of characters and this is called for every colliding pair, so an
    O(n*m) diff made the dedupe step the slowest in the pipeline for no extra
    accuracy at the thresholds involved.
    """
    ta, tb = _body_tokens(a.get("description")), _body_tokens(b.get("description"))
    if len((a.get("description") or "")) < _JUDGEABLE_CHARS or \
       len((b.get("description") or "")) < _JUDGEABLE_CHARS:
        return True                      # one side is a stub; trust company+title
    if not ta or not tb:
        return True
    return len(ta & tb) / len(ta | tb) >= SAME_BODY_RATIO


def make_normalized_key(job: dict) -> str:
    company = normalize_text(job.get("company", ""))
    title = normalize_text(job.get("title", ""))
    # Strip common seniority/level words so near-duplicates collapse
    for word in ("new grad", "entry level", "junior", "associate"):
        title = re.sub(r'\b' + re.escape(word) + r'\b', '', title).strip()
    # Strip trailing roman numerals (I, II, III, IV) as standalone tokens only
    title = re.sub(r'\b(iv|iii|ii|i)\s*$', '', title).strip()
    # LOCATION IS DELIBERATELY NOT IN THIS KEY - but the key alone no longer
    # decides a duplicate. See same_posting(): two rows sharing this key are
    # collapsed only when their DESCRIPTIONS also agree.
    #
    # Keying on company|title alone over-collapsed: Microsoft's "Software
    # Engineer I/II" in Mountain View and Redmond, Amazon's SDE in Seattle and
    # Austin, and JPMorganChase's "Software Engineer [Multiple Positions]" in
    # Jersey City and Plano are separate reqs with entirely different bodies
    # (similarity 0.01-0.05). 134 such pairs were wrongly merged. A shared
    # company and title is a strong hint, not proof.
    #
    # It used to be, and one posting advertised in twelve cities was therefore
    # stored as twelve jobs: Deloitte's "Forward Deployed Engineer" had 12 rows,
    # Google's "Software Engineer, Early Career, Campus" had 7, Meta's RecSys
    # role 7. 454 redundant rows in all. That is one application, not twelve -
    # you apply once and the req covers every listed location.
    #
    # The cost was not just storage. Each copy was AI-scored (paid), each
    # crowded a genuine job out of the top 200, and because they all slugify to
    # one resume name, each re-entered the build queue and overwrote a resume
    # that was already finished.
    #
    # Two openings that really are distinct almost always differ in title or
    # body, and make_description_key still separates same-title reqs with
    # different descriptions - so the risk of over-collapsing is small and the
    # measured cost of NOT collapsing was large.
    return f"{company}|{title}"


def dedupe_jobs():
    with open(FILTERED_INPUT, encoding="utf-8") as f:
        jobs = json.load(f)

    # Auto-apply-capable platforms first so they win over passive duplicates.
    # When the same job exists on e.g. Greenhouse AND LinkedIn, we keep the
    # Greenhouse version because we can actually auto-submit to it. This decides
    # *which* copy of a duplicate survives, never how many jobs survive overall.
    _AUTO_APPLY_SOURCES = {"greenhouse", "lever", "ashby", "workday",
                           "smartrecruiters", "workable", "bamboohr"}
    jobs.sort(key=lambda j: (0 if j.get("source") in _AUTO_APPLY_SOURCES else 1))

    seen_urls: set[str] = set()
    seen_keys: dict[str, list] = {}
    seen_ids: set[tuple[str, str]] = set()
    seen_bodies: set[str] = set()
    deduped = []
    dropped = {"url": 0, "key": 0, "id": 0, "body": 0}

    for job in jobs:
        url = job.get("url", "").strip()
        key = make_normalized_key(job)
        body_key = make_description_key(job)
        # A board's own id, scoped to that board. LinkedIn hands the same
        # posting back under more than one URL, so neither the URL set nor the
        # company|title|location key collapsed it and the job appeared twice -
        # visibly, as duplicate React keys in the UI. Scoping by source matters:
        # a bare numeric id is not unique across boards.
        source_id = str(job.get("source_job_id") or "").strip()
        id_key = (job.get("source", ""), source_id) if source_id else None

        if url and url in seen_urls:
            dropped["url"] += 1
            continue
        # A shared company+title is only a duplicate if the BODY agrees too.
        # Keeping the kept-jobs themselves (not just their keys) is what makes
        # that comparison possible, and is why seen_keys became a dict.
        if key in seen_keys:
            if any(same_posting(job, kept) for kept in seen_keys[key]):
                dropped["key"] += 1
                continue
            seen_keys[key].append(job)      # same title, different opening
        else:
            seen_keys[key] = [job]
        if id_key and id_key in seen_ids:
            dropped["id"] += 1
            continue
        if body_key and body_key in seen_bodies:
            dropped["body"] += 1
            continue

        if url:
            seen_urls.add(url)
        if id_key:
            seen_ids.add(id_key)
        if body_key:
            seen_bodies.add(body_key)

        job["normalized_key"] = key
        if body_key:
            job["description_key"] = body_key
        deduped.append(job)

    with open(DEDUPED_OUTPUT, "w", encoding="utf-8") as f:
        json.dump(deduped, f, indent=2, ensure_ascii=False)

    from collections import Counter
    by_source = Counter(j.get("source", "unknown") for j in deduped)
    print(
        f"[dedupe] {len(jobs)} filtered -> {len(deduped)} unique (uncapped) "
        f"| dropped {dict(dropped)} | by source: {dict(by_source)} "
        f"-> saved to {DEDUPED_OUTPUT}"
    )
    return deduped


if __name__ == "__main__":
    dedupe_jobs()

