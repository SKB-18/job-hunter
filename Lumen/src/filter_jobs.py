"""
filter_jobs.py
Filters raw_jobs.json by: title relevance, entry-level signals, US/remote location.
Outputs filtered_jobs.json.
"""
import hashlib
import json
import os
import re
import sqlite3
import yaml
from datetime import datetime, timedelta

# ── Path resolution ─────────────────────────────────────────────────────────
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTPUT_DIR = os.path.join(BASE_DIR, "output")
DB_PATH = os.path.join(BASE_DIR, "db", "jobs.db")

RAW_INPUT = os.path.join(OUTPUT_DIR, "raw_jobs.json")
FILTERED_OUTPUT = os.path.join(OUTPUT_DIR, "filtered_jobs.json")

# Titles that match target roles.
#
# These now come from job_categories.yaml via src/categories.py, so the
# categories selected in config.yaml drive BOTH what gets fetched and what
# survives filtering. Selecting a category pulls all of its subcategories.
# The list below is only a fallback for when the taxonomy file is missing.
_FALLBACK_TITLE_KEYWORDS = [
    "software engineer", "software developer", "swe",
    "ai engineer", "ml engineer", "machine learning engineer",
    "artificial intelligence engineer", "deep learning", "computer vision",
    "ai researcher", "ml researcher",
    "backend engineer", "backend developer",
    "full stack", "fullstack", "full-stack",
    "ai platform", "platform engineer",
    "data engineer", "data scientist", "data analyst",
    "llm engineer", "generative ai", "gen ai",
    "java engineer", "java developer",
    "python engineer", "python developer",
    "react developer", "android developer",
    "application developer", "systems engineer",
    "ui/ux developer", "ui developer", "ux developer",
    "database administrator",
    "new grad", "early career", "entry level", "entry-level",
]


def get_title_keywords(config: dict | None = None) -> list[str]:
    """Title fragments for the selected categories, from the taxonomy."""
    try:
        from categories import title_keywords
    except ImportError:
        try:
            from src.categories import title_keywords
        except ImportError:
            return _FALLBACK_TITLE_KEYWORDS
    try:
        keywords = title_keywords(config)
        return keywords or _FALLBACK_TITLE_KEYWORDS
    except Exception:
        return _FALLBACK_TITLE_KEYWORDS


# Kept as a module-level name so existing imports keep working.
TITLE_KEYWORDS = get_title_keywords()

# Only checked against the TITLE — these disqualify the role itself.
# Kept as a list for callers that iterate it, but matching goes through
# _TITLE_SENIORITY_RE below: substring tests with padded spaces missed every
# title that *started* with the word ("Lead Engineer") and every compound the
# list did not spell out exactly ("Staff Software Engineer" vs "staff engineer",
# which is how Staff+ roles were reaching the board as entry level).
TITLE_SENIORITY_EXCLUDE = [
    "senior", "sr.", "sr", "staff", "principal",
    "lead", "tech lead", "director", "manager", "vp",
    "vice president", "head of", "architect",
    "intern", "internship", "co-op", "coop",
]

_TITLE_SENIORITY_RE = re.compile(
    r"\b(?:"
    r"senior|sr\.?|principal|distinguished|fellow|"
    r"staff\+?|"                       # Staff, Staff+, Staff Software Engineer
    r"lead|tech\s+lead|team\s+lead|"
    r"director|manager|managing|vp|vice\s+president|head\s+of|"
    r"architect|"
    r"intern|internship|co-?op"
    r")\b",
    re.I,
)

# "Member of Technical Staff" is a standard individual-contributor title at AI
# labs and is not a Staff-level role; the word must not disqualify it.
_TECHNICAL_STAFF_RE = re.compile(r"\b(?:member\s+of\s+)?technical\s+staff\b", re.I)


def _title_is_senior(title: str) -> bool:
    """Seniority from the WORDS in a title only.

    `title_level_floor` is deliberately NOT consulted here. A numeral in a
    title is not a years-of-experience requirement, and treating it as one
    invents a bar the posting never stated: "Software Engineer III" that asks
    for 2+ years is reachable, and the level says nothing to the contrary. The
    experience floor in the description is what decides, with the ranker's
    `senior_level` disqualifier covering postings that state no years at all.
    """
    t = (title or "")
    if _TECHNICAL_STAFF_RE.search(t):
        # Strip the phrase, then judge whatever else the title says.
        t = _TECHNICAL_STAFF_RE.sub(" ", t)
    return bool(_TITLE_SENIORITY_RE.search(t))

# Checked against title + FULL description — explicit experience requirements
DESCRIPTION_EXPERIENCE_EXCLUDE = [
    # 3+ years and above (roles requiring up to 2 years are allowed)
    "5+ years", "6+ years", "7+ years", "8+ years", "10+ years",
    "3+ years", "4+ years", "five years", "seven years",
    "minimum 3 years", "minimum 4 years", "minimum 5 years",
    "at least 3 years", "at least 4 years", "at least 5 years",
    "3 years of experience", "4 years of experience", "5 years of experience",
    "3 years experience", "4 years experience", "5 years experience",
    "3+ years experience", "4+ years experience", "5+ years experience",
]

# ── H1B / Visa sponsorship ─────────────────────────────────────────────────

# Companies in the USCIS LCA public dataset known to regularly sponsor H1B.
# This is a representative subset — add more as needed.
_KNOWN_H1B_SPONSORS: set[str] = {
    # Big tech
    "google", "amazon", "microsoft", "meta", "apple", "netflix",
    "salesforce", "oracle", "ibm", "intel", "qualcomm", "nvidia",
    # Cloud / infra
    "aws", "azure", "gcp", "cloudflare", "datadog", "hashicorp",
    "mongodb", "elastic", "snowflake", "databricks", "cockroachdb",
    # AI / ML
    "openai", "anthropic", "cohere", "scale ai", "anyscale", "together ai",
    "hugging face", "wandb", "perplexity",
    # Fintech / SaaS
    "stripe", "brex", "ramp", "rippling", "shopify", "atlassian",
    "twilio", "zendesk", "hubspot", "intercom", "amplitude",
    # Other notable
    "reddit", "discord", "notion", "figma", "canva", "airtable",
    "retool", "vercel", "supabase", "github", "gitlab",
    "uber", "lyft", "airbnb", "pinterest", "dropbox", "zoom",
    "palantir", "waymo", "tesla", "spacex", "rivian",
    # The IT staffing and consulting firms that used to be listed here
    # (Infosys, TCS, Wipro, Cognizant, HCL, Capgemini, Accenture, Deloitte,
    # PwC) do sponsor H1B readily, but their listings are placements at an
    # unnamed client. They are excluded outright by is_staffing_agency, so
    # boosting them here only fought that decision.
}

# Positive signals in job description that explicitly confirm sponsorship
_H1B_POSITIVE_SIGNALS = [
    "h1b", "h-1b", "visa sponsorship", "sponsor visa", "sponsorship available",
    "sponsorship provided", "sponsorship considered",
    "will sponsor", "does sponsor", "we sponsor",
    "sponsorship for this role", "immigration assistance",
    "opt/cpt", "opt cpt", "f1 visa", "work authorization provided",
    "opt eligible", "opt friendly", "opt accepted",
    # NOTE: "corp to corp", "c2c", "w2 contract" and "contract to hire" used to
    # count as positive sponsorship signals. They are agency contracting terms,
    # so they were promoting exactly the body-shop listings that are now
    # excluded outright - see is_staffing_agency.
]


# ── staffing agencies, body shops and consultancies ─────────────────────────

# Named firms whose listings are placements at an unnamed client rather than a
# role on their own team. Matched as substrings of the company name.
# IT services and consulting multinationals. These are NOT staffing agencies:
# they employ engineers directly, run their own delivery teams, and are among
# the largest H1B sponsors in the US - which is exactly why they are separated
# out. Their engineers do work on client projects, which is the resemblance,
# but the employer on the offer letter is the firm itself.
# Controlled by EXCLUDE_IT_CONSULTANCIES so this is a policy choice, not a
# classification buried in a body-shop list.
_IT_CONSULTANCIES = {
    "infosys", "tata consultancy", "tcs ", "wipro", "cognizant", "hcl",
    "capgemini", "accenture", "deloitte", "pwc", "kpmg", "ernst & young",
    "tech mahindra", "mindtree", "mphasis", "virtusa", "syntel", "ust global",
    "larsen & toubro", "birlasoft", "zensar", "hexaware", "cyient",
    "persistent systems", "happiest minds", "qualitest", "avanade", "resultant",
}

# False: the IT consultancies above are treated as real employers. They hire
# onto their own payroll and sponsor H1B at scale, which is decisive for a
# candidate who needs sponsorship. Only true placement firms are filtered.
EXCLUDE_IT_CONSULTANCIES = False

_STAFFING_FIRMS = {
    # US staffing / contract shops - these place a contractor at an unnamed
    # client and never employ them.
    "randstad", "robert half", "insight global", "teksystems", "kforce",
    "apex systems", "collabera", "judge group", "aerotek", "motion recruitment",
    "jobot", "cybercoders", "diverse lynx", "compunnel", "eteam", "artech",
    "mastech", "nlb services", "akkodis", "adecco", "manpower", "experis",
    "modis", "beacon hill", "robert walters", "michael page", "hays ",
    "harnham", "signature consultants", "ledgent", "addison group",
    "russell tobin", "planet technology", "eliassen", "genuent", "softworld",
    "talentburst", "prosum", "kellton", "photon interactive", "sunrise systems",
    "us tech solutions", "pyramid consulting", "intelliswift", "amtec",
    "belcan", "sgs technologie", "v-soft", "infojini", "dexian", "yoh ",
    "on-board", "integrated resources", "spectraforce", "acadia technologies",
    "stefanini", "zolon", "empower professionals", "saxon global",
    "tekwissen", "danta", "leadstack", "avance consulting", "aditi consulting",
}

# Shapes that mark a listing as a placement even when the firm is not named.
_STAFFING_NAME_PATTERNS = re.compile(
    r"\b(?:"
    r"staffing|staff\s+aug|recruit(?:ing|ers?|ment)?|talent\s+(?:solutions|acquisition|partners|group)|"
    # Bare "Consulting"/"Consultancy" in a company name. The named IT services
    # multinationals are exempted before this is reached, so what is left is
    # the long tail of small placement shops ("Tech Consulting", "Prowess
    # Consulting") that advertise a role and staff it from whoever is on bench.
    r"consultanc(?:y|ies)|consulting|consultants?|"
    r"resourcing|placements?|manpower|workforce\s+solutions|outsourc(?:ing|ed)|"
    r"it\s+services|technology\s+staffing|search\s+(?:group|partners|firm)|"
    r"employment\s+agency|headhunt"
    r")\b",
    re.I,
)


# Phrases that only appear when the advertised employer is placing someone at
# somebody else's company. Deliberately narrow: "client" alone is everyday
# language at agencies and product companies alike, so only the contracting
# vocabulary counts. Broadening the COMPANY-name pattern instead was tried and
# would have dropped Amazon Web Services, Snap Inc., Reddit, MSCI, S&P Global,
# BAE Systems and L3Harris - "Inc", "Group", "Technologies" and "Solutions" are
# not agency markers.
_STAFFING_BODY_PATTERNS = re.compile(
    r"(?:"
    # "Our client is a seed-stage startup" - the employer is somebody else.
    # SINGULAR and followed by a description of that company. Plural "our
    # clients" is a product company talking about its own customers and matched
    # Datadog, Wealthfront, IBM, Scale AI.
    r"\bour\s+client\s+(?:is|are|seeks?|is\s+seeking|is\s+looking|partners?)\b|"
    r"\bour\s+client,\s+a\b|\bfor\s+our\s+client\b|"
    r"\bclient\s+partner\b|"
    r"\bthe\s+client'?s?\s+(?:site|office)\b|"
    # Contracting vocabulary with no innocent reading.
    r"\bcorp\s*(?:-|to|2)\s*corp\b|\bc2c\b|\bw2\s+only\b|\b1099\s+contract\b|"
    r"\bthird[\s-]party\s+candidates?\b|"
    r"\bstaffing\s+(?:agency|firm|partner)\b|"
    r"\bplaced\s+with\s+(?:a|our)\s+client\b|"
    r"\bcontract\s+(?:duration|length)\s*:\s*\d"
    # NOTE: "third-party vendors" is deliberately absent - Goldman Sachs and
    # Meta both use it about ordinary supplier coordination.
    r")",
    re.I,
)


def is_staffing_agency(company: str, description: str = "") -> bool:
    """True when the posting is an agency placement rather than a direct role.

    Excluded because the advertised employer is not the actual one: the role,
    team and stack are whatever the unnamed client happens to need, so the
    resume cannot be tailored honestly and the match score means nothing. They
    also dominate keyword searches, crowding out direct postings.

    Two independent signals, either sufficient: a named firm or agency wording
    in the COMPANY name, or contracting vocabulary in the BODY that only makes
    sense when placing a candidate elsewhere.
    """
    # Decided first and returned outright: the generic pattern below matches
    # "consultanc(y)", which is in "Tata Consultancy Services", so leaving this
    # check further down let the pattern override the exemption entirely.
    if is_it_consultancy(company):
        return EXCLUDE_IT_CONSULTANCIES

    name = f" {(company or '').lower().strip()} "
    if any(firm in name for firm in _STAFFING_FIRMS):
        return True
    if _STAFFING_NAME_PATTERNS.search(company or ""):
        return True
    return bool(_STAFFING_BODY_PATTERNS.search(description or ""))


def is_it_consultancy(company: str) -> bool:
    """True for the IT services multinationals (TCS, Capgemini, Accenture...).

    Kept separate from `_STAFFING_FIRMS` because the two are not the same thing
    and the trade-off differs: these firms hire onto their own payroll and
    sponsor H1B at scale, so excluding them costs real, reachable openings.
    """
    name = f" {(company or '').lower().strip()} "
    return any(firm in name for firm in _IT_CONSULTANCIES)


# ── salary floor ────────────────────────────────────────────────────────────

# "$120,000 - $160,000", "$120K-$160K", "USD 130,000", "$65/hour", "up to $180k".
_SALARY_RE = re.compile(
    r"(?:\$|USD\s*|US\$\s*)\s*"
    r"(\d{1,3}(?:,\d{3})+|\d{2,7}(?:\.\d+)?|\d{2,3}(?=\s*[kK]\b))"
    r"\s*([kK])?"
    r"(?:\s*(?:/|per\s+)\s*(hour|hr|year|yr|annum|month|mo)\b)?",
    re.I,
)

# Hourly rates are quoted for the same roles as salaries; 2080 = 40h x 52wk.
_HOURS_PER_YEAR = 2080
_MONTHS_PER_YEAR = 12


def _as_annual(amount: float, unit: str | None) -> float | None:
    """Normalise one quoted figure to an annual salary, or None if it is noise."""
    unit = (unit or "").lower()
    if unit in ("hour", "hr"):
        return amount * _HOURS_PER_YEAR if 7 <= amount <= 500 else None
    if unit in ("month", "mo"):
        return amount * _MONTHS_PER_YEAR if 1_000 <= amount <= 100_000 else None
    # No unit given. Treat only plausible annual figures as salaries so that
    # equity counts, headcounts and "$5 billion in payments" are ignored.
    return amount if 10_000 <= amount <= 2_000_000 else None


# Money that is not base pay. A SpaceX posting quoting "$105,000 - $150,000/per
# year" also offers "a 10% differential, up to an additional $20,000 annually"
# for holding a clearance - taking the lowest figure in the text read that as a
# $20,000 salary and would have dropped the job.
_SALARY_NOISE = re.compile(
    r"\b(?:bonus|differential|equity|stock|rsus?|options?|relocation|sign[\s-]?on|"
    r"signing|401\s*\(?k\)?|allowance|stipend|reimbursement|per\s+diem|"
    r"additional|on\s+top|match(?:es|ing)?|raised|funding|valuation|revenue|"
    r"discount|savings|budget|tuition)\b",
    re.I,
)


def salary_floor(text: str) -> float | None:
    """The LOWEST annual BASE salary a posting advertises, or None if it states none.

    The lower bound of a range is what the posting actually commits to, and it
    is what a candidate is compared against, so "$120,000 - $180,000" reads as
    120,000. Returning None for silence is load-bearing: most good postings
    quote no salary at all, and treating that as zero would discard them.

    Figures sitting in bonus, equity or relocation language are ignored, since
    those are additions to base pay rather than the pay itself.
    """
    if not text:
        return None
    found: list[float] = []
    for m in _SALARY_RE.finditer(text):
        raw = m.group(1).replace(",", "")
        try:
            amount = float(raw)
        except ValueError:
            continue
        if m.group(2):                      # a trailing K
            amount *= 1_000
        annual = _as_annual(amount, m.group(3))
        if annual is None:
            continue
        # Judge the sentence the figure sits in, not the whole posting.
        window = text[max(0, m.start() - 120): m.end() + 80]
        if _SALARY_NOISE.search(window):
            continue
        found.append(annual)
    return min(found) if found else None


def salary_ceiling(text: str) -> float | None:
    """The HIGHEST annual base salary a posting advertises, or None.

    Same parsing as `salary_floor`, same noise rules; only the end of the range
    differs.
    """
    if not text:
        return None
    found: list[float] = []
    for m in _SALARY_RE.finditer(text):
        raw = m.group(1).replace(",", "")
        try:
            amount = float(raw)
        except ValueError:
            continue
        if m.group(2):
            amount *= 1_000
        annual = _as_annual(amount, m.group(3))
        if annual is None:
            continue
        window = text[max(0, m.start() - 120): m.end() + 80]
        if _SALARY_NOISE.search(window):
            continue
        found.append(annual)
    return max(found) if found else None


def meets_salary_floor(title: str, description: str, minimum: float | None) -> bool:
    """Whether a posting could pay at or above the configured floor.

    Two silences and one range, each resolved in the candidate's favour:

    A posting that quotes NO salary passes. Most good postings omit it - 7,486
    of 12,009 in the last scrape - and treating silence as zero would discard
    the bulk of the board. High-paying AI and platform roles are among the least
    likely to publish a band.

    A posting quoting a RANGE is judged on its TOP, not its bottom. This is the
    opposite of the seniority rule, and deliberately so: for experience the
    floor decides whether the candidate is eligible, but for pay the ceiling
    decides whether the job is worth having. Reading the bottom dropped 607 of
    916 salary rejections in the last scrape - among them a Databricks "AI
    Engineer" at $117,300-$201,650 and a Twilio "Software Engineer (L2)" at
    $116,960-$171,900, both plainly above the cap at the top of their bands.
    A posting that will pay $200k is not a sub-$120k job because its band opens
    a little under.

    Only a posting whose BEST advertised figure is still under the floor is
    dropped - "Technical Support Engineer 1" at $66,000 stays dropped.
    """
    if not minimum:
        return True
    best = salary_ceiling(f"{title}\n{description}")
    return True if best is None else best >= float(minimum)


def is_h1b_friendly(company: str, description: str) -> bool:
    """Return True if the job is likely H1B-friendly.

    Passes if EITHER:
    - The company name matches a known H1B sponsor, OR
    - The description contains an explicit positive sponsorship signal.

    When neither is present the job is still included (benefit of the doubt),
    but it will have been through the hard negative-signal check first.
    """
    company_lower = company.lower()
    if any(sponsor in company_lower for sponsor in _KNOWN_H1B_SPONSORS):
        return True
    desc_lower = description.lower()
    if any(sig in desc_lower for sig in _H1B_POSITIVE_SIGNALS):
        return True
    return False


# Phrases that indicate no visa sponsorship — hard exclude
_NO_SPONSORSHIP_SIGNALS = [
    "ITAR requirements",  
    "no sponsorship",
    "sponsorship not available",
    "will not sponsor",
    "cannot sponsor",
    "does not provide sponsorship",
    "unable to sponsor",
    "not able to sponsor",
    "without sponsorship",
    "must be authorized to work",
    "must be legally authorized",
    "must have work authorization",
    "must already be authorized",
    "u.s. citizens only",
    "us citizens only",
    "citizens only",
    "green card only",
    "green card holders only",
    "permanent resident only",
    "permanent residents only",
    "citizenship required",
    # "U.S. Person" is the export-control term for a citizen, permanent
    # resident or protected individual. Palantir's "What We Require: U.S.
    # Person Required" states the same bar as a citizenship line without using
    # the word, so it was passing every check.
    "u.s. person required",
    "us person required",
    "must be a u.s. person",
    "must be a us person",
    "security clearance required",
    "clearance required",
    "active clearance",
    "must be a u.s. citizen",
    "must be a us citizen",
]


# Phrases that only mean "no visa sponsorship" in the right context. Read
# literally they also match export-control boilerplate, which is standard text
# at companies that sponsor readily: Cloudflare's postings say "authorization to
# receive software or technology controlled under these U.S. export laws
# WITHOUT SPONSORSHIP for an export license" - a sentence about export licences,
# not visas. That single phrase was discarding 132 postings.
_AMBIGUOUS_SPONSORSHIP_SIGNALS = {
    "without sponsorship",
    "must be authorized to work",
    "must be legally authorized",
    "must have work authorization",
    "must already be authorized",
}

# Words that identify the surrounding sentence as being about immigration.
_VISA_CONTEXT = re.compile(
    r"\b(?:visa|h-?1b|immigration|work\s+permit|employment\s+authorization|"
    r"sponsor(?:ship)?\s+for\s+employment|now\s+or\s+in\s+the\s+future)\b", re.I
)
# ...and words that identify it as being about export control instead.
_EXPORT_CONTEXT = re.compile(
    r"\b(?:export|itar|ear\b|deemed\s+export|export\s+licen[cs]e|"
    r"technology\s+control)\b", re.I
)


# Hard refusals, matched by shape rather than exact wording - a fixed substring
# list kept missing ordinary rephrasings ("unable to PROVIDE VISA sponsorship"
# is not "unable to sponsor").
_NO_SPONSORSHIP_RE = re.compile(
    r"(?:"
    # \b matters: without it, `can'?t` matches the "cant" inside "appliCANTs",
    # so "we welcome applicants requiring visa sponsorship" read as a refusal.
    r"\b(?:un(?:able|willing)|not\s+able|cannot|can'?t|will\s+not|won'?t|do(?:es)?\s+not)\b"
    r"[^.\n]{0,40}?\bsponsor"
    r"|\bno\s+(?:visa\s+|h-?1b\s+|employment\s+)?sponsorship\b"
    r"|\bsponsorship\s+is\s+not\s+(?:available|offered|provided)\b"
    r"|\bwe\s+do\s+not\s+sponsor\b"
    r")",
    re.I,
)


def requires_no_sponsorship(title: str, description: str) -> bool:
    """Return True (i.e. disqualify) if the job explicitly excludes visa sponsorship.

    Unambiguous refusals match outright. Phrases that also appear in export
    control language are only trusted when the surrounding window reads as
    immigration text and not as export text.
    """
    text = f"{title} {description}".lower()
    if _NO_SPONSORSHIP_RE.search(text):
        return True
    for sig in _NO_SPONSORSHIP_SIGNALS:
        low = sig.lower()
        idx = text.find(low)
        while idx != -1:
            if low not in _AMBIGUOUS_SPONSORSHIP_SIGNALS:
                return True
            window = text[max(0, idx - 220): idx + len(low) + 220]
            if _VISA_CONTEXT.search(window) and not _EXPORT_CONTEXT.search(window):
                return True
            idx = text.find(low, idx + 1)
    return False


# ── PhD-only postings ───────────────────────────────────────────────────────

_PHD_MENTION = re.compile(r"\bph\.?\s?d\.?\b|\bdoctoral\b|\bdoctorate\b", re.I)

# Doctoral roles that never spell out "PhD" in the title. A postdoc by
# definition follows a doctorate, so the title alone is the disqualifier.
_POSTDOC_TITLE = re.compile(r"\bpost[\s-]?doc(?:toral)?\b", re.I)

# A PhD named alongside a lesser degree, or hedged, is reachable with a master's.
_PHD_SOFTENED = re.compile(
    r"(?:"
    r"ph\.?\s?d\.?\s*(?:or|/|,)\s*(?:equivalent|ms|m\.s\.|master)"
    r"|(?:ms|m\.s\.|bs|b\.s\.|master'?s?|bachelor'?s?|advanced\s+degree)"
    r"\s*(?:,\s*)?(?:or|/|to)?\s*ph\.?\s?d\.?"
    r"|ph\.?\s?d\.?[^.\n]{0,30}\b(?:preferred|a plus|nice to have|desirable|bonus|ideally)\b"
    r"|\b(?:preferred|plus|bonus|ideally|desirable)\b[^.\n]{0,30}ph\.?\s?d\.?"
    r"|ph\.?\s?d\.?\s*\(?\s*or\s+equivalent"
    r")",
    re.I,
)

# An unhedged demand for the doctorate itself.
_PHD_REQUIRED = re.compile(
    r"(?:"
    r"ph\.?\s?d\.?[^.\n]{0,40}\b(?:is\s+)?(?:required|require[sd]?|mandatory|must)\b"
    r"|\b(?:must\s+(?:have|hold|possess)|requires?)\b[^.\n]{0,40}ph\.?\s?d\.?"
    r"|\bph\.?\s?d\.?\s+(?:degree\s+)?(?:in|is)\b[^.\n]{0,40}\brequired\b"
    r"|\bearned\s+doctorate\b"
    r")",
    re.I,
)


# ── employment type ─────────────────────────────────────────────────
# Full-time is the target. Contract roles are kept - they are full-time hours
# and a real route in - but internships, co-ops and part-time student jobs are
# not what this search is for, and a resume built for one is wasted quota.
#
# Part-time and student work are the bar; "contract", "W2" and "C2C" are NOT,
# which is why they are absent here. Two postings on the board were part-time
# student worker roles ("Part-Time Student Worker - Hardware Software
# Integration Engineer") and there was no check of any kind to catch them.
_NON_FULLTIME_TITLE = re.compile(
    r"(?:"
    r"\bintern(?:ship)?\b"
    r"|\bco[\s-]?op\b"
    r"|\bpart[\s-]?time\b"
    r"|\bsummer\s+(?:analyst|associate|program)\b"
    r"|\bstudent\s+(?:worker|assistant|trainee)\b"
    r"|\bwork[\s-]study\b"
    r"|\bapprentice(?:ship)?\b"
    r"|\bfellow(?:ship)?\b"
    r")",
    re.I,
)

# "Internship" inside a body is usually the company describing its OTHER
# programmes ("we also run a summer internship"), so the body is read only for
# an explicit employment-type declaration.
_NON_FULLTIME_DECLARED = re.compile(
    r"(?:"
    r"(?:employment|job|position|schedule)\s*type\s*:?\s*"
    r"(?:is\s+)?(?:part[\s-]?time|intern(?:ship)?|co[\s-]?op|temporary)"
    r"|\bthis\s+is\s+a\s+part[\s-]?time\s+(?:role|position|job)\b"
    r"|\bhours\s*:?\s*(?:up\s+to\s+)?(?:1[0-9]|2[0-9])\s*hours?\s*(?:per|/)\s*week\b"
    r")",
    re.I,
)


def is_not_full_time(title: str, description: str = "") -> bool:
    """True for internships, co-ops and part-time roles.

    Contract and W2 postings deliberately return False: the candidate wants
    full-time work, and a contract role is full-time work.
    """
    if _NON_FULLTIME_TITLE.search(title or ""):
        # "Contract Student Worker ... (Full-time)" - an explicit full-time
        # marker in the title beats the student-worker phrasing.
        if re.search(r"\bfull[\s-]?time\b", title or "", re.I):
            return False
        return True
    return bool(_NON_FULLTIME_DECLARED.search(description or ""))


# ── security clearance ──────────────────────────────────────────────
# A US security clearance requires US citizenship. An international student
# cannot hold one and cannot be sponsored for one, so a clearance requirement is
# an absolute bar - unlike a degree or a years-of-experience line, no amount of
# resume tailoring can reach it. It belongs with PhD-only and citizenship, not
# with "preferred" qualifications.
#
# The old handling was three literal phrases buried in the sponsorship list
# ("security clearance required", "clearance required", "active clearance"),
# which caught 5 of 209 clearance postings. TS/SCI, Secret, polygraph, Q
# clearance and "must be able to obtain a clearance" all went straight through -
# Booz Allen, BAE, L3Harris, General Dynamics, Sandia and Palantir among them.
_CLEARANCE_MENTION = re.compile(
    r"(?:"
    r"\bts\s*/\s*sci\b"
    r"|\btop[\s-]secret\b"
    r"|\b(?:secret|security|dod|doe|government|federal)\s+clearance\b"
    r"|\bclearance\b"
    r"|\bpolygraph\b"
    r"|\b[ql]\s+clearance\b"
    r"|\bsci\s+eligib\w*"
    r")",
    re.I,
)

# Clearance named as a bonus, not a bar. These postings stay: plenty of firms
# list "clearance a plus" on roles they fill with non-cleared staff every day,
# and dropping them would cost real jobs for a line that is explicitly optional.
_CLEARANCE_OPTIONAL = re.compile(
    r"\b(?:"
    r"clearance[^.\n]{0,30}\b(?:is\s+)?(?:a\s+)?(?:plus|bonus|nice[\s-]to[\s-]have|desirable|preferred|advantageous)"
    r"|(?:preferred|desired|bonus|plus|nice[\s-]to[\s-]have)[^.\n]{0,30}clearance"
    r"|willing(?:ness)?\s+to\s+obtain[^.\n]{0,30}clearance"
    r"|ability\s+to\s+obtain[^.\n]{0,20}clearance[^.\n]{0,20}(?:preferred|a\s+plus)"
    r")",
    re.I,
)


def requires_security_clearance(title: str, description: str) -> bool:
    """True when the posting demands a clearance the candidate cannot obtain.

    Errs toward DROPPING, which is the opposite of the other filters here, and
    deliberately so. Elsewhere a wrongly-kept job costs one build; here a
    wrongly-kept job cannot be applied to at all, so keeping it wastes a build
    AND a top-200 slot. A clearance line that is explicitly optional is still
    kept - see _CLEARANCE_OPTIONAL.
    """
    text = f"{title}\n{description}"
    if not _CLEARANCE_MENTION.search(text):
        return False

    # Judged one SENTENCE at a time. Scanning the whole description for an
    # optional phrase and then for a requirement phrase reads both out of
    # context: "an active security clearance is a plus" contains "active
    # clearance", and "preferred but not required" contains "required", so a
    # whole-text check called both of them hard requirements.
    #
    # A posting is dropped when SOME sentence demands a clearance outright. A
    # sentence that mentions one only to call it optional does not count, and
    # neither does one that negates the requirement.
    for sentence in re.split(r"(?<=[.!?;:])\s+|\n+", text):
        if not _CLEARANCE_MENTION.search(sentence):
            continue
        if _CLEARANCE_OPTIONAL.search(sentence):
            continue                       # "clearance a plus" - not a bar
        if re.search(r"\bnot\s+(?:required|mandatory)\b", sentence, re.I):
            continue                       # "preferred but not required"
        if re.search(
            r"\b(?:must|required|require[sd]?|mandatory|need\s+to\s+(?:have|hold)"
            r"|active|current|existing|hold(?:s|ing)?|possess)\b",
            sentence, re.I,
        ):
            return True
        # A bare "TS/SCI" or "polygraph" with no hedging is a requirement in
        # practice - these terms do not appear on roles open to non-citizens.
        if re.search(r"\bts\s*/\s*sci\b|\bpolygraph\b|\b[ql]\s+clearance\b",
                     sentence, re.I):
            return True
    return False


def requires_phd_only(title: str, description: str) -> bool:
    """True when the posting demands a doctorate the candidate cannot satisfy.

    The candidate holds a bachelor's and is a master's student, so a PhD-only
    posting is an unreachable structural requirement - no rewrite can close it
    and building for it only burns quota. Postings that name a PhD *alongside*
    a master's, or hedge it ("PhD preferred", "PhD or equivalent experience"),
    are kept: a master's satisfies those.

    Errs toward keeping. A job wrongly dropped here is invisible, whereas a job
    wrongly kept only costs one build.
    """
    # The TITLE decides on its own, before anything in the body is consulted.
    #
    # This check used to sit below the _PHD_SOFTENED test, which made it dead
    # code: a body that mentioned "MS or PhD preferred" anywhere - a line most
    # research postings carry - returned False and rescued a title that said
    # PhD outright. All four PhD-titled postings in the store evaluated to
    # False, and "PhD Machine Learning/AI Researcher" sat on the board.
    #
    # A hedge in the body cannot soften the name of the job. "Postdoctoral
    # Researcher" is a doctoral role whatever its qualifications list says.
    if _PHD_MENTION.search(title or "") or _POSTDOC_TITLE.search(title or ""):
        return True

    # Body mentions are read from the REQUIRED section only. A doctorate named
    # under "Preferred Qualifications" or "The Extras That Set You Apart" is a
    # nice-to-have, and one named in company boilerplate is not a requirement at
    # all - MeshyAI's posting scored as PhD-gated on its founder's biography.
    required = _required_section(description or "")
    if not _PHD_MENTION.search(required):
        return False
    if _PHD_SOFTENED.search(required):
        return False
    return bool(_PHD_REQUIRED.search(required))

# US state abbreviations — catches "Columbus, OH", "Chicago, IL" etc.
# Case-insensitive: callers lowercase the location before checking it, and an
# uppercase-only pattern silently failed on every one of them - "Indianapolis,
# IN" and "Dublin, OH" were being read as India and Ireland.
_US_STATE_ABBR = re.compile(
    r",\s*("
    r"AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|"
    r"MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|"
    r"WA|WV|WI|WY|DC"
    r")(\s|$)",
    re.I,
)



def load_config():
    with open(os.path.join(BASE_DIR, "config.yaml"), encoding="utf-8") as f:
        return yaml.safe_load(f)


# Query parameters that identify *which* posting a URL points at. Everything
# else in a query string is tracking noise and is dropped.
_ID_QUERY_KEYS = {
    "gh_jid", "gh_src", "jid", "jobid", "job_id", "gid", "id", "currentjobid",
    "posting_id", "postingid", "requisitionid", "req_id", "reqid", "vacancyid",
    "lever_id", "ashby_jid", "jobpostingid",
}


def normalize_url(url: str) -> str:
    """A stable identity for one posting.

    Boards hand back the same job under URLs that differ only in tracking
    parameters, scheme, host case or a trailing slash, so comparing raw strings
    let an already-applied job reappear in a later scrape. Only cosmetic parts
    are stripped - the path still distinguishes two different postings.

    The identifying query parameter is KEPT. Dropping the whole query string
    looked equivalent but collapsed every posting on a board that carries its id
    there (`...greenhouse.io/mongodb?gh_jid=12345`) onto one key, so a single
    applied job hid every other opening at that company: 6 applied URLs were
    measured silently discarding 237 jobs across 196 distinct company+title
    pairs. A missed job is invisible, which makes that the expensive direction
    to be wrong in.
    """
    u = str(url or "").strip()
    if not u:
        return ""
    u = u.split("#", 1)[0]                         # fragment is never identity
    base, _, query = u.partition("?")
    base = re.sub(r"^https?://", "", base, flags=re.I)
    base = re.sub(r"^www\.", "", base, flags=re.I)
    base = base.rstrip("/").lower()

    ids = []
    for part in query.split("&"):
        key, _, value = part.partition("=")
        if key.strip().lower() in _ID_QUERY_KEYS and value.strip():
            ids.append(f"{key.strip().lower()}={value.strip().lower()}")
    if ids:
        base = base + "?" + "&".join(sorted(ids))
    return base


def posting_fingerprint(company: str, title: str, description: str) -> str:
    """Identity for the same opening re-listed under a new URL.

    Boards re-post and syndicate, so one application can come back next week on
    a different link. Company AND title AND the body all have to agree - the
    same role really is listed separately per location and per level, and
    collapsing those would silently hide openings the candidate never applied
    to. Whitespace and case are normalised because re-posts differ in both.
    """
    company = re.sub(r"\s+", " ", str(company or "").strip().lower())
    title = re.sub(r"\s+", " ", str(title or "").strip().lower())
    body = re.sub(r"\W+", " ", str(description or "")).strip().lower()
    if not company or not title or len(body) < 200:
        return ""          # too thin to identify safely; fall back to URL/id
    return hashlib.sha1(
        f"{company}|{title}|{body[:2000]}".encode("utf-8")
    ).hexdigest()


def load_applied_keys() -> tuple[set, set, set]:
    """(normalized URLs, source_job_ids, posting fingerprints) already applied to.

    Identity-only, on three independent keys. Matching on company+title alone
    would look more thorough and would quietly drop *different* openings at the
    same company - the expensive kind of mistake, because a missed job is
    invisible.
    """
    empty: tuple[set, set, set] = (set(), set(), set())
    if not os.path.exists(DB_PATH):
        return empty
    try:
        conn = sqlite3.connect(DB_PATH)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(applied_jobs)")}
        has_desc = "description" in cols
        rows = conn.execute(
            "SELECT url, source_job_id, title, company"
            + (", description" if has_desc else "")
            + " FROM applied_jobs"
        ).fetchall()
        conn.close()
    except Exception:
        return empty

    urls = {normalize_url(r[0]) for r in rows if r[0]}
    ids = {str(r[1]).strip() for r in rows if r[1] and str(r[1]).strip()}
    prints = set()
    if has_desc:
        for r in rows:
            fp = posting_fingerprint(r[3], r[2], r[4])
            if fp:
                prints.add(fp)
    urls.discard("")
    return urls, ids, prints


def load_applied_urls() -> set:
    """Back-compat shim for callers that only want the URL set."""
    return load_applied_keys()[0]


# Disciplines that are not software/AI/data, however junior the posting is.
# `always_allow_titles` in the taxonomy passes anything containing "new grad" or
# "entry level" so that a new-grad SWE role is never missed, but that admitted
# every new-grad opening at hardware-heavy employers - SpaceX propulsion,
# mechanical and PCBA technician roles were sorting to the top of the board.
_NON_SOFTWARE_DISCIPLINES = re.compile(
    r"\b(?:"
    r"mechanical|propulsion|aerodynamic|turbomachinery|thermal|structural|"
    r"civil|chemical|biomedical|biochemical|petroleum|mining|nuclear|"
    r"manufacturing|production\s+technician|technician|machinist|welder|"
    r"avionics|mechatronic|materials|metallurg|optical|photonics|laser|"
    r"hvac|facilities|industrial\s+engineer|process\s+engineer|"
    r"field\s+service|maintenance|assembler|fabricat"
    r")\b",
    re.I,
)

# ...unless the title also carries an unambiguous software signal, so
# "Hardware Security Engineer" and "ML Systems Engineer" are not casualties.
_SOFTWARE_SIGNAL = re.compile(
    r"\b(?:software|swe|sde|backend|back-end|frontend|front-end|full[\s-]?stack|"
    r"web|mobile|android|ios|data|machine\s+learning|ml|ai|artificial\s+intelligence|"
    r"llm|nlp|computer\s+vision|platform|cloud|devops|sre|site\s+reliability|"
    r"security|infrastructure|systems?\s+engineer|developer|programmer|"
    r"qa|sdet|test\s+automation|database|analytics|analyst|scientist)\b",
    re.I,
)


def is_off_discipline(title: str) -> bool:
    """True when a title is plainly outside software/AI/data."""
    t = title or ""
    if _SOFTWARE_SIGNAL.search(t):
        return False
    return bool(_NON_SOFTWARE_DISCIPLINES.search(t))


def is_relevant_title(title: str, keywords: list[str] | None = None) -> bool:
    t = title.lower()
    if is_off_discipline(t):
        return False
    return any(kw in t for kw in (keywords or TITLE_KEYWORDS))


# Words spelled out rather than written as digits.
_WORD_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "twelve": 12, "fifteen": 15,
}

# "5+ years of experience", "minimum of six years", "at least 4 yrs", "3-5 years".
# Anchored to an experience word so a stray "founded 3 years ago" is not a
# seniority signal. The first number is the one that matters: a "3-5 years"
# range still asks for 3.
_YEARS_RE = re.compile(
    r"(?:(?:minimum|at least|min\.?)\s+(?:of\s+)?)?"
    r"\b(\d{1,2}|" + "|".join(_WORD_NUMBERS) + r")\s*"
    # The upper end of a range, and ONLY as part of a range. Leaving the
    # separator optional let this slot absorb a stray digit instead: in "100
    # years of experience" the first group took "10", this one took the "0",
    # and a company boasting of its century read as a ten-year requirement.
    r"(?:\+|plus)?\s*(?:(?:-|–|—|to)\s*\d{1,2}\s*)?"
    r"(?:\+)?\s*(?:years?|yrs?)\b"
    r"(?:[^.\n]{0,40}?\bexperience\b)?",
    re.I,
)

# The most experience a posting may ask for and still be worth applying to.
# The candidate has exactly two years, so a two-year bar is met and a three-year
# one is not. The comparison is > not >=: a posting asking for 2 is IN range, a
# posting asking for 3 is out.
#
# Briefly 3 - which admitted a band of roles the candidate cannot actually
# clear, and those postings scored poorly precisely because the resume could not
# evidence the tenure they wanted.
MAX_YEARS_EXPERIENCE = 2


# Headings that start the optional half of a spec. Years quoted below one of
# these are aspirational, not a gate, so they must not disqualify a posting.
_PREFERRED_HEADING = re.compile(
    r"(?:^|\n)[^\S\n]*[^\n]{0,40}?\b("
    r"preferred\s+qualifications?|preferred\s+skills?|nice[\s-]to[\s-]haves?|"
    r"bonus\s+points?|it'?s\s+a\s+plus|pluses|desired\s+qualifications?|"
    r"good\s+to\s+have|what\s+will\s+set\s+you\s+apart|"
    r"even\s+better|extra\s+credit|preferred\s+experience"
    r")\b[^\n]{0,40}",
    re.I,
)


def _required_section(description: str) -> str:
    """The part of a spec that actually gates the application.

    Everything from the first "preferred qualifications" style heading onward is
    dropped. Scanning the whole description treated "5+ years preferred" as a
    hard bar and discarded roles that only required two.
    """
    text = description or ""
    m = _PREFERRED_HEADING.search(text)
    return text[: m.start()] if m else text


# No engineering role asks for more than this. A larger figure anchored to the
# word "experience" is describing something other than the candidate - almost
# always the employer:
#
#   KLA        "With over 40 years of semiconductor process control experience"
#   Raytheon   "the strength of more than 100 years of experience"
#   DoorDash   "2-4 years" whose dash arrived as a mojibake byte, read as "24"
#
# All three were being dropped as too senior. KLA does gate above the bar - but
# on a line further down that this figure was hiding - while Raytheon and
# DoorDash were reachable and lost outright.
_IMPLAUSIBLE_YEARS = 15

# Company-history phrasing sitting just before the figure. "over 3 years of
# experience" is an ordinary requirement, so the word "over" cannot disqualify
# on its own; it is the subject that matters, and these mark the subject as the
# employer rather than the applicant.
# Deliberately narrow. A bare "we" or "our" is not evidence either way - "We
# need at least seven years of experience" is a requirement stated in the first
# person - so only phrasings that put the years in the employer's possession
# count, plus the fixed boilerplate openers.
_COMPANY_HISTORY = re.compile(
    r"(?:we(?:'ve| have| bring)|our\s+(?:\w+\s+){0,2}|has\s+been|"
    r"founded|established|history|legacy|heritage|track\s+record|"
    r"combined|collective|strength\s+of)"
    r"[^.]{0,40}\b(?:over|more\s+than|nearly|almost)\s*$",
    re.IGNORECASE)


def _years_mentioned(text: str) -> list[int]:
    """Every year figure in `text` that gates the APPLICANT, in order.

    Anchoring on the word "experience" alone was not enough to tell a
    requirement from a boast. Both read "N years of ... experience"; only the
    subject differs, and the subject is usually 40 characters upstream.
    """
    found = []
    for m in _YEARS_RE.finditer(text):
        raw = m.group(1).lower()
        years = _WORD_NUMBERS.get(raw)
        if years is None:
            try:
                years = int(raw)
            except ValueError:
                continue
        window = text[m.start():m.end() + 60].lower()
        if "experience" not in window and "exp." not in window:
            continue
        if years > _IMPLAUSIBLE_YEARS:
            continue
        # Ignoring a figure can only ever KEEP a posting, never drop one, so a
        # guard that fires too eagerly costs a little noise on the board while
        # one that fires too rarely costs jobs. That is the direction to err in.
        if _COMPANY_HISTORY.search(text[max(0, m.start() - 60):m.start()]):
            continue
        found.append(years)
    return found


def min_years_required(description: str) -> int | None:
    """The smallest experience bar the posting actually sets, or None.

    Specs routinely offer alternative routes in ("option 1: a degree and 2
    years; option 2: 4 years") and list a required tier beside a preferred one.
    Taking the *lowest* figure in the required section reflects what it takes to
    be eligible; taking any figure, as before, meant one aspirational "4 years"
    could hide a role open to new grads. Walmart's Software Engineer III and a
    Google SWE posting were both being dropped this way.
    """
    years = _years_mentioned(_required_section(description).lower())
    return min(years) if years else None


def _demands_too_many_years(text: str) -> bool:
    """Kept for callers that only want the boolean verdict."""
    minimum = min_years_required(text)
    return minimum is not None and minimum > MAX_YEARS_EXPERIENCE


# ── seniority tiers, most junior first ──────────────────────────────────────

# Explicit new-grad language outranks any year count in the body.
_NEW_GRAD_MARKERS = [
    "new grad", "new graduate", "recent graduate", "university grad",
    "college grad", "entry level", "entry-level", "early career",
    "early in career", "campus hire", "rotational program", "graduate program",
    "0-1 years", "0-2 years", "no prior experience",
]

TIER_NEW_GRAD = "new_grad"
TIER_ENTRY = "entry"
TIER_EARLY_MID = "early_mid"
TIER_SENIOR = "senior"

# Lower sorts first. The candidate targets new-grad and entry roles ahead of
# early-mid ones, so this is the order the board should present.
#
# NEW_GRAD and ENTRY share rank 0 deliberately. A posting that states no
# experience requirement at all is classified ENTRY, and most postings state
# none - so ranking ENTRY below NEW_GRAD pushed every silent posting behind
# every one that happened to use the words "new grad", even when the silent one
# was the better job. Silence is not a weaker signal than a label: a role that
# never asks for years is exactly as reachable as one advertised to graduates,
# and the two should compete on merit rather than on phrasing.
TIER_PRIORITY = {
    TIER_NEW_GRAD: 0,
    TIER_ENTRY: 0,
    TIER_EARLY_MID: 2,
    TIER_SENIOR: 9,
}

# A posting reachable only at the very bottom of its own range - "2 to 5 years",
# "2+ years" beside a 4-year line - sits BELOW every ordinary early-mid role
# without being dropped. It is worth applying to and should not be discarded,
# but it should not outrank a role squarely aimed at two years either.
TIER_STRETCH_RANK = 5


# The upper half of an explicit range. _years_mentioned reads "2 to 5 years" as
# just [2] - the anchor is the word "years", which follows only the second
# number - so the commonest way of writing a range was invisible to the stretch
# check, which is precisely the case it exists to catch.
#
# Used ONLY for ranking. Eligibility still reads the floor, so widening what is
# visible here cannot start dropping jobs.
_RANGE_RE = re.compile(
    r"\b(\d{1,2})\s*(?:-|–|—|\bto\b)\s*(\d{1,2})\s*\+?\s*years?\b", re.IGNORECASE)


def _range_bounds(text: str) -> list[int]:
    out: list[int] = []
    for m in _RANGE_RE.finditer(text):
        window = text[m.start():m.end() + 60].lower()
        if "experience" not in window and "exp." not in window:
            continue
        out.extend((int(m.group(1)), int(m.group(2))))
    return out


def is_stretch(description: str) -> bool:
    """True when a posting is only just within reach.

    Eligibility is decided by the LOWEST year figure, because specs offer
    alternative routes in ("a degree and 2 years, or 4 years without") and
    reading the highest would discard roles that are genuinely open. But a
    posting whose required section also names 3+ years is asking for more than
    the candidate has anywhere but its floor, and ranking it alongside a true
    entry role overstates it.
    """
    section = _required_section(description or "").lower()
    years = _years_mentioned(section) + _range_bounds(section)
    if not years:
        return False
    return min(years) <= MAX_YEARS_EXPERIENCE and max(years) > MAX_YEARS_EXPERIENCE


# A posting that states its own level. Government and staffing listings publish
# the whole labor-category rate card - "Junior (0-2), Full Performance (3-5),
# Senior (6-10), Expert (11-15)" - so the lowest figure in the text is 0 even
# when the advertised role is the Expert one. Those are not alternative routes
# into one job the way "option 1: 2 years / option 2: 4 years" is, so the
# declared level wins over any year arithmetic.
_DECLARED_LEVEL_RE = re.compile(
    # The separator may not cross a line. With \s* on both sides it did, and
    # Samsara's "Minimum requirements for the role:\nCurrent Senior pursuing a
    # Bachelor's degree" was read as a declared senior level - a posting titled
    # "Software Engineer I - New Grad" dropped on the strength of the sentence
    # establishing that it is for students.
    r"\b(?:position|job|labou?r\s+category|role|grade)[ \t]*(?:level|title|band)?[ \t]*[:\-][ \t]*"
    r"[^\n]{0,60}?\b(senior|expert|principal|staff|lead|advanced|iii|iv|v)\b",
    re.I,
)

# "Senior" is also the fourth year of a US degree. In that sense it is the
# strongest new-grad signal a posting can carry, so it must never be read as
# seniority.
_STUDENT_SENIOR_RE = re.compile(
    r"\b(?:current|graduating|rising|college|university|academic|final[\s-]year)\s+seniors?\b"
    r"|\bseniors?\s+(?:pursuing|standing|enrolled|studying|graduating|undergraduate|"
    r"in\s+(?:their|the)\s+final)\b",
    re.I,
)


def declares_senior_level(description: str) -> bool:
    """True when the posting names its own level and that level is senior."""
    text = description or ""
    m = _DECLARED_LEVEL_RE.search(text)
    if not m:
        return False
    # Check the match itself, not the whole posting: a genuinely senior role may
    # still mention student programmes elsewhere in its boilerplate.
    around = text[m.start():min(len(text), m.end() + 40)]
    return not _STUDENT_SENIOR_RE.search(around)


def seniority_tier(title: str, description: str) -> str:
    """Classify a posting by the experience it actually demands.

    New-grad and entry roles rank ahead of early-mid ones; only postings whose
    *minimum* qualifications exceed the cutoff are called senior.
    """
    if _title_is_senior(title):
        return TIER_SENIOR
    if declares_senior_level(description or ""):
        return TIER_SENIOR

    title_lower = (title or "").lower()
    blob = f"{title_lower}\n{(description or '').lower()}"
    minimum = min_years_required(description or "")

    if any(m in blob for m in _NEW_GRAD_MARKERS) and (minimum is None or minimum <= 1):
        return TIER_NEW_GRAD
    if minimum is None or minimum == 0:
        return TIER_ENTRY
    if minimum == 1:
        return TIER_ENTRY
    if minimum <= MAX_YEARS_EXPERIENCE:
        return TIER_EARLY_MID
    return TIER_SENIOR


def is_entry_level(title: str, description: str) -> bool:
    """True when the posting is reachable: new-grad, entry, or early-mid."""
    return seniority_tier(title, description) != TIER_SENIOR


# Keywords indicating a location is remote/anywhere
_REMOTE_KEYWORDS = ["remote", "anywhere", "worldwide", "distributed", "nationwide"]

# Country/region keywords for common locations
_LOCATION_KEYWORDS: dict[str, list[str]] = {
    "united states": ["united states", " us ", "u.s.", "usa", "new york", "san francisco",
                      "seattle", "chicago", "austin", "boston", "los angeles", "denver",
                      "atlanta", "miami", "washington", "county", "metropolitan"],
    "india": ["india", "bangalore", "bengaluru", "mumbai", "delhi", "hyderabad",
              "chennai", "pune", "noida", "gurugram", "gurgaon", "kolkata"],
    "united kingdom": ["united kingdom", "uk", "england", "london", "manchester",
                       "birmingham", "bristol", "edinburgh"],
    "canada": ["canada", "toronto", "vancouver", "montreal", "ontario", "british columbia"],
    "australia": ["australia", "sydney", "melbourne", "brisbane", "perth"],
    "germany": ["germany", "berlin", "munich", "hamburg", "frankfurt"],
}


# Countries, regions and cities that mark a posting as NOT in the United States.
# Checked before the remote shortcut: "Remote - Spain" and "Remote, EMEA" are
# remote jobs the candidate still cannot take, and they were passing.
_NON_US_MARKERS = [
    # countries / regions
    "spain", "estonia", "ireland", "portugal", "poland", "germany", "france",
    "italy", "netherlands", "belgium", "sweden", "norway", "denmark", "finland",
    "switzerland", "austria", "czech", "romania", "bulgaria", "hungary",
    "greece", "croatia", "serbia", "ukraine", "lithuania", "latvia",
    "united kingdom", "england", "scotland", "wales", "northern ireland",
    "india", "china", "japan", "korea", "singapore", "malaysia", "indonesia",
    "thailand", "vietnam", "philippines", "taiwan", "hong kong",
    "australia", "new zealand", "canada", "mexico", "brazil", "argentina",
    "chile", "colombia", "peru", "uruguay", "costa rica", "panama",
    "israel", "turkey", "egypt", "nigeria", "kenya", "south africa",
    "united arab emirates", "dubai", "abu dhabi", "saudi", "qatar",
    "emea", "apac", "latam", "anz", "europe", "asia", "africa",
    # unambiguous foreign cities
    "london", "dublin", "berlin", "munich", "paris", "madrid", "barcelona",
    "amsterdam", "lisbon", "warsaw", "prague", "stockholm", "copenhagen",
    "zurich", "milan", "rome", "tallinn", "vilnius", "riga", "bucharest",
    "bangalore", "bengaluru", "mumbai", "delhi", "hyderabad", "chennai",
    "pune", "noida", "gurugram", "gurgaon", "kolkata",
    "toronto", "vancouver", "montreal", "ottawa", "calgary",
    "sydney", "melbourne", "brisbane", "perth", "auckland",
    "tokyo", "osaka", "seoul", "beijing", "shanghai", "shenzhen", "bangkok",
    "tel aviv", "sao paulo", "mexico city", "buenos aires", "santiago",
]

# "US" / "USA" anywhere overrides a foreign-looking string, so "Remote (US)"
# and "Remote - US, Canada" are kept. Matched on word boundaries rather than
# padded spaces: a bare "us" is followed by a comma or bracket at least as often
# as by a space, and " us " missed every one of those.
_US_MARKER_RE = re.compile(
    r"\b(?:united\s+states|u\.?s\.?a|us|nationwide)\b", re.I
)


# Major US cities named without a state. A multi-site posting like "Hybrid -
# San Francisco, New York City, London" is a US role with an overseas office,
# not a London role, so the US city has to count as a US marker.
_US_CITY_MARKERS = [
    c for c in _LOCATION_KEYWORDS["united states"]
    if c not in ("united states", " us ", "u.s.", "usa")
] + [
    "san jose", "palo alto", "mountain view", "sunnyvale", "santa clara",
    "cupertino", "menlo park", "redmond", "bellevue", "portland", "phoenix",
    "dallas", "houston", "san diego", "philadelphia", "detroit", "minneapolis",
    "pittsburgh", "nashville", "charlotte", "raleigh", "salt lake city",
    "boulder", "irvine", "san mateo", "brooklyn", "manhattan", "nyc",
]


# A trailing ISO-3166 country code, which is how SmartRecruiters ends every
# location: "Gerlingen, BW, de", "bangalore, in", "Pittsburgh, PA, us".
#
# CASE IS THE SIGNAL, and it is not a guess. Across every stored location that
# ends in two letters: uppercase is ALWAYS a US state (CA 1092, NY 304, WA 294,
# ... plus a literal "US" 13 times) and lowercase is ALWAYS an ISO country code
# (de 65, in 33, br 6, us 2, es/ro/co 1 each). Not one counter-example either
# way, so the two namespaces never actually overlap in the data - only in a
# case-insensitive regex.
_TRAILING_COUNTRY = re.compile(r",\s*([a-z]{2})\s*$")


def trailing_country_code(loc: str) -> str | None:
    """The ISO country code a location ends with, or None if it ends in a state.

    This exists because those codes collide head-on with the US state list and
    the state list wins. `_US_STATE_ABBR` is case-insensitive - deliberately, so
    "Indianapolis, IN" stops reading as India - and the cost was:

        'Gerlingen, BW, de'  ->  ", de"  matched DELAWARE
        'bangalore, in'      ->  ", in"  matched INDIANA
        'Bogota, DC, co'     ->  ", co"  matched COLORADO

    `_mentions_us` therefore returned True and `is_non_us_location` refused to
    disqualify them. Of 109 stored locations ending in a country code, 107 were
    foreign - 65 German, 33 Indian - and the two largest groups were exactly the
    two that collide. Bosch alone put dozens of German-language postings
    ("Praktikum...", "Werkstudent...") on the board this way.

    Matching lowercase only is what keeps "Columbus, OH" a US location: an
    uppercase trailing pair is never treated as a country.
    """
    m = _TRAILING_COUNTRY.search((loc or "").strip())
    return m.group(1) if m else None


def _mentions_us(loc: str) -> bool:
    # Deliberately does NOT consult trailing_country_code. This is called with an
    # already-lowercased string, and lowercasing destroys the only thing that
    # separates a country code from a state: "Dublin, OH" becomes "dublin, oh"
    # and would read as a country. The country-code test therefore lives in
    # is_non_us_location, which still has the original.
    if _US_MARKER_RE.search(loc) or _US_STATE_ABBR.search(loc):
        return True
    return any(city in loc.lower() for city in _US_CITY_MARKERS)


def is_non_us_location(location: str) -> bool:
    """True when a posting is clearly outside the United States.

    A foreign marker only disqualifies when nothing in the string also points at
    the US, so genuinely multi-region postings ("Remote - US, Canada") survive
    while "Remote - Spain" does not.
    """
    loc = (location or "").lower().strip()
    if not loc:
        return False
    # An explicit non-US country code is decisive on its own. The marker list
    # below is city and country NAMES, so it can never match "de" or "in", and
    # "Gerlingen, BW, de" would otherwise pass as unrecognised rather than
    # foreign - naming every small German town is not a maintainable list.
    code = trailing_country_code(location or "")
    if code is not None:
        return code != "us"
    if _mentions_us(loc):
        return False
    return any(marker in loc for marker in _NON_US_MARKERS)


def _location_matches(job_loc: str, configured: str) -> bool:
    """Return True if job_loc matches the configured location or is remote."""
    loc = job_loc.lower().strip()
    # A foreign country outranks the remote shortcut. Checking remote first let
    # "Remote - Spain" through, which is how non-US jobs reached the dashboard.
    if is_non_us_location(loc):
        return False
    # Accept remote jobs that are not pinned to another country
    if any(r in loc for r in _REMOTE_KEYWORDS):
        return True
    conf = configured.lower().strip()
    # Direct substring match
    if conf in loc or loc in conf:
        return True
    # Check known keyword list for configured location
    keywords = _LOCATION_KEYWORDS.get(conf, [])
    return any(kw in loc for kw in keywords)


def is_us_or_remote(location: str, source: str = "", configured_location: str = "United States") -> bool:
    if not location:
        return True
    # An explicit foreign location is decisive, ahead of every per-source
    # shortcut below - those were letting non-US postings through unchecked.
    if "united states" in configured_location.lower() or configured_location.lower() in ("us", "usa"):
        if is_non_us_location(location):
            return False
        # The same "City, Region, country" shape, resolved the other way.
        # Nothing below recognises it: _US_STATE_ABBR wants whitespace or
        # end-of-string after the state, and "Pittsburgh, PA, us" has a comma,
        # so a genuinely US posting from SmartRecruiters would fall through to
        # the keyword match and fail there.
        if trailing_country_code(location or "") == "us":
            return True
    # Adzuna only returns jobs for the country it was queried for — trust it unconditionally
    if source == "adzuna":
        return True
    # For US, also check state abbreviations
    if "united states" in configured_location.lower() or configured_location.lower() in ("us", "usa"):
        if _US_STATE_ABBR.search(location):
            return True
    return _location_matches(location, configured_location)


def is_recent(posted_at: str, hours: int) -> bool:
    """Return True if posted within `hours` hours, or if date is unparseable."""
    if not posted_at:
        return True  # be lenient when date is missing
    formats = [
        "%Y-%m-%dT%H:%M:%S.%fZ",
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d",
    ]
    for fmt in formats:
        try:
            dt = datetime.strptime(posted_at[: len(fmt)], fmt)
            cutoff = datetime.utcnow() - timedelta(hours=hours)
            return dt >= cutoff
        except (ValueError, TypeError):
            continue
    return True  # unknown format -> include


def filter_jobs():
    config = load_config()
    hours = config["filters"].get("posted_within_hours", 24)
    configured_location = config["filters"].get("location", "United States")
    blocked_companies = [c.lower() for c in config.get("blocked_companies", [])]
    # 0 or absent disables the floor entirely.
    min_salary = config["filters"].get("min_salary") or 0

    # Read the taxonomy fresh so a category change in the UI takes effect on the
    # very next run without restarting anything.
    title_keywords = get_title_keywords(config)
    print(f"[filter] {len(title_keywords)} title keyword(s) from the selected categories.")

    with open(RAW_INPUT, encoding="utf-8") as f:
        jobs = json.load(f)

    applied_urls, applied_ids, applied_prints = load_applied_keys()
    if applied_urls or applied_ids or applied_prints:
        print(f"[filter] Excluding already-applied jobs "
              f"({len(applied_urls)} URL(s), {len(applied_ids)} source id(s), "
              f"{len(applied_prints)} fingerprint(s)).")

    filtered = []
    reasons = {"applied": 0, "title": 0, "seniority": 0, "location": 0,
               "sponsorship": 0, "phd_only": 0, "clearance": 0,
               "stale": 0, "blocked": 0,
               "below_salary": 0,
               "staffing": 0, "passed": 0}

    for job in jobs:
        title = job.get("title", "")
        description = job.get("description", "")
        location = job.get("location", "")
        posted_at = job.get("posted_at", "")
        company_lower = job.get("company", "").lower()

        # Identity match only: same normalized URL, or same source id from the
        # same source. A bare id is not unique across boards, so it is scoped.
        job_id = str(job.get("source_job_id") or "").strip()
        fingerprint = posting_fingerprint(
            job.get("company"), job.get("title"), job.get("description")
        )
        already = (
            (normalize_url(job.get("url")) in applied_urls
             if job.get("url") else False)
            or (bool(job_id) and job_id in applied_ids)
            or (bool(fingerprint) and fingerprint in applied_prints)
        )
        if already:
            reasons["applied"] += 1
            continue

        if blocked_companies and any(b in company_lower for b in blocked_companies):
            reasons["blocked"] += 1
            continue

        if is_staffing_agency(job.get("company", ""), description):
            reasons["staffing"] += 1
            continue

        if not meets_salary_floor(title, description, min_salary):
            reasons["below_salary"] += 1
            continue

        if not is_relevant_title(title, title_keywords):
            reasons["title"] += 1
            continue

        tier = seniority_tier(title, description)
        if tier == TIER_SENIOR:
            reasons["seniority"] += 1
            continue
        job["seniority_tier"] = tier
        # A stretch posting keeps its tier - it IS reachable - but sorts below
        # every ordinary early-mid role, so the board leads with the jobs
        # squarely aimed at the experience the candidate actually has.
        stretch = is_stretch(description)
        job["tier_rank"] = TIER_STRETCH_RANK if stretch else TIER_PRIORITY[tier]
        job["stretch"] = stretch
        job["min_years_required"] = min_years_required(description)

        if not is_us_or_remote(location, source=job.get("source", ""), configured_location=configured_location):
            reasons["location"] += 1
            continue

        if requires_no_sponsorship(title, description):
            reasons["sponsorship"] += 1
            continue

        if requires_phd_only(title, description):
            reasons["phd_only"] += 1
            continue

        if is_not_full_time(title, description):
            reasons["not_full_time"] += 1
            continue

        # A clearance requires US citizenship, so this is an absolute bar for an
        # international candidate - not a stretch, not a preference. Counted
        # separately from sponsorship so the run summary shows how much of the
        # defence sector is being excluded rather than hiding it in one bucket.
        if requires_security_clearance(title, description):
            reasons["clearance"] += 1
            continue

        # Date filter: be lenient on Greenhouse (dates can be old posting refreshes)
        # Only apply strict date filter to LinkedIn/Glassdoor/Adzuna.
        # Counted like every other drop - this was the one silent `continue` in
        # the loop, so a source vanishing here left no trace in the summary.
        if job.get("source") in ("linkedin", "glassdoor", "adzuna", "jobright"):
            if not is_recent(posted_at, hours):
                reasons["stale"] += 1
                continue

        # Tag H1B friendliness so the AI ranker can boost confirmed sponsors
        job["h1b_friendly"] = is_h1b_friendly(job.get("company", ""), description)

        reasons["passed"] += 1
        filtered.append(job)

    with open(FILTERED_OUTPUT, "w", encoding="utf-8") as f:
        json.dump(filtered, f, indent=2, ensure_ascii=False)

    h1b_count = sum(1 for j in filtered if j.get("h1b_friendly"))
    from collections import Counter
    by_source = Counter(j.get("source", "unknown") for j in filtered)
    by_tier = Counter(j.get("seniority_tier", "?") for j in filtered)
    print(f"[filter] seniority mix: "
          + ", ".join(f"{t}={by_tier.get(t, 0)}"
                      for t in (TIER_NEW_GRAD, TIER_ENTRY, TIER_EARLY_MID)))
    print(
        f"[filter] {len(jobs)} raw -> {len(filtered)} passed "
        f"(dropped: applied={reasons['applied']}, title={reasons['title']}, "
        f"seniority={reasons['seniority']}, location={reasons['location']}, "
        f"sponsorship={reasons['sponsorship']}, phd_only={reasons['phd_only']}, "
        f"clearance={reasons['clearance']}, "
        f"stale={reasons['stale']}, staffing={reasons['staffing']}, "
        f"below_salary={reasons['below_salary']}, "
        f"blocked={reasons['blocked']}) "
        f"| by source: {dict(by_source)} "
        f"| h1b_friendly={h1b_count}/{len(filtered)} -> saved to {FILTERED_OUTPUT}"
    )
    return filtered


if __name__ == "__main__":
    filter_jobs()
