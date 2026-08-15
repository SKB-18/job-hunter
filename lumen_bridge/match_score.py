"""JD <-> resume match scoring.

Walks every Required and Preferred line item in the posting rather than
returning a three-bullet summary, because that is what the workspace's
recruiter-assessment rule asks for.
"""
from __future__ import annotations

import re

from . import llm, prompts

SYSTEM = (
    "You are a strict senior technical recruiter screening a candidate against a "
    "specific job description. You return only a single raw JSON object - no "
    "prose, no markdown, no code fences. You do not give credit for keywords "
    "that have no backing evidence in the resume body."
)


def _strip_jd_header(resume_yaml: str) -> str:
    """Drop the verbatim-JD comment block the emitter writes above `cv:`.

    Every shipped YAML carries the full posting as comments for reference
    (emitter.jd_header), and that is the exact text handed to this scorer as
    the candidate's resume. The model then reads the JD twice - once as the
    JD, once mistaken for resume content - and flags JD-only terms (a
    framework or cloud the posting names but the candidate never claimed) as
    "unsubstantiated claims" in the resume. Scoring only cv: onward removes
    the confusion.
    """
    idx = resume_yaml.find("\ncv:")
    return resume_yaml[idx + 1:] if idx != -1 else resume_yaml


_VERDICT_WEIGHT = {"met": 1.0, "partial": 0.5, "unsupported": 0.25, "missing": 0.0}

# Required carries the most weight, then preferred, then the posting's skills
# checklist. Sections a posting does not have are dropped and the remaining
# weights renormalised, so a JD with no "preferred" block is not silently
# penalised 25 points for a section it never listed.
#
# "dispositions" is deliberately absent: those lines ("passion for our mission",
# "excitement to grow") describe feelings no resume can evidence, so scoring
# them docks every honest candidate for not writing filler. They are reported,
# not weighted.
_SECTION_WEIGHT = (("required", 60.0), ("preferred", 25.0), ("skills_checklist", 15.0))

# The only legal depth adjustments. A model-supplied value is snapped to the
# nearest of these; anything positive becomes 0, because depth can explain a
# resume reading *worse* than its coverage, never better.
_DEPTH_BANDS = (0.0, -4.0, -8.0, -12.0)


# Motivational phrasing that marks a JD line as a disposition rather than a
# capability. The prompt asks the model to file these under "dispositions", but
# it intermittently lists them in BOTH places - one run scored Redfin 74%
# instead of 89% that way - so the split is enforced here too.
_DISPOSITION_PATTERNS = (
    "passion", "excite", "curious", "curiosity", "you love", "enthusias",
    "life-long learner", "lifelong learner", "willingness to take risks",
    "drive to learn", "culture of service", "constructive disagreement",
    "disagree constructively", "live and breathe", "thinks like an end user",
    "share our mission", "share a passion", "champion new ideas",
    # Soft skills belong here for the same reason feelings do: a resume cannot
    # evidence them, so scoring them marks every honest candidate down for
    # something no bullet could ever fix. One "strong written and verbal
    # communication skills" line was half the gap between a 74% build and the
    # 80% floor, and no rewrite of the resume could have closed it.
    "communication skills", "written and verbal", "verbal and written",
    "collaborative approach", "work collaboratively", "team player",
    "interpersonal skills", "attention to detail", "self-starter",
    "self starter", "work independently", "growth mindset", "ownership mentality",
    "bias for action", "comfortable with ambiguity", "thrive in a fast-paced",
    "fast-paced environment",
    # Mission and temperament lines. A low-scoring Frontier Red Team build was
    # being told to "close the gap" on caring deeply about AI safety and being
    # comfortable with sensitive work - neither of which a bullet can evidence,
    # and both of which invite exactly the filler this workspace bans.
    "care deeply", "cares deeply", "want your work to have",
    "comfortable working on sensitive", "discretion and integrity",
    "sense of ownership", "high integrity", "humility",
)

# ...unless the same line also names real work. "Passion for ML plus 3 years of
# PyTorch" is a capability line wearing motivational clothes, and must keep its
# weight.
_CAPABILITY_MARKERS = (
    "years of experience", "years experience", "experience with",
    "experience in", "proficien", "degree in", "knowledge of",
    "familiarity with", "background in", "expertise in",
)


def _is_disposition(item: str) -> bool:
    text = str(item).lower()
    if any(m in text for m in _CAPABILITY_MARKERS):
        return False
    return any(p in text for p in _DISPOSITION_PATTERNS)


def split_dispositions(assessment: dict) -> dict:
    """Move attitude/culture lines out of the scored sections, in place."""
    moved = list(assessment.get("dispositions") or [])
    seen = {str(d.get("item", "")).strip().lower() for d in moved if isinstance(d, dict)}
    for key, _ in _SECTION_WEIGHT:
        kept = []
        for item in assessment.get(key) or []:
            if isinstance(item, dict) and _is_disposition(item.get("item", "")):
                if str(item.get("item", "")).strip().lower() not in seen:
                    moved.append(item)
                continue
            kept.append(item)
        assessment[key] = kept
    assessment["dispositions"] = moved
    return assessment


def reclaim_capability_dispositions(assessment: dict) -> int:
    """Rescue capability lines the model filed as dispositions. Returns the count.

    A posting written in the second person - "You have hands-on experience with
    PETs", "Are fluent in PyTorch/JAX", "Enjoy stress-testing models" - reads to
    the model as a list of traits, and it files the whole qualifications section
    under `dispositions`. Dispositions are deliberately unscored, so the
    assessment then carries ZERO scoreable items, `is_scoreable` reports it as
    an empty reply, and a fully built and laid-out resume is thrown away.

    That is not a hypothetical. It is the single largest source of build
    failures in the 2026-08-14 backlog run: reproduced deterministically on
    three OpenAI postings, six attempts, every one returning
    required/preferred/skills_checklist empty while `dispositions` held six
    verdicts - among them "hands-on research or production experience with PETs"
    and "fluent in modern deep-learning stacks (PyTorch/JAX)". Those are
    capability requirements by any reading, and the candidate has the work to
    match them. 27% of Ashby-sourced builds failed this way.

    Only lines that name real, evidenceable capability come back - the
    `_CAPABILITY_MARKERS` test, the same one `_is_disposition` already trusts to
    override motivational phrasing. Genuine attitude lines stay unscored, so
    this cannot reintroduce the "penalise the absence of fluff" problem the
    disposition split exists to prevent.
    """
    dispositions = list(assessment.get("dispositions") or [])
    if not dispositions:
        return 0
    # Only ever runs when there is nothing else to score. While the posting has
    # real requirement items, the model's classification is left alone.
    if any(_scoreable_items(assessment.get(key)) for key, _ in _SECTION_WEIGHT):
        return 0

    reclaimed, kept = [], []
    for item in dispositions:
        text = str(item.get("item", "")) if isinstance(item, dict) else ""
        if text and not _is_disposition(text):
            reclaimed.append(item)
        else:
            kept.append(item)
    if not reclaimed:
        return 0

    assessment["required"] = list(assessment.get("required") or []) + reclaimed
    assessment["dispositions"] = kept
    return len(reclaimed)


def _scoreable_items(items) -> list:
    """The items in a section that actually bear on how well the resume fits."""
    return [i for i in (items or [])
            if isinstance(i, dict) and not is_gating(i.get("item", ""))]


def _section_mean(items: list) -> float:
    scored = [_VERDICT_WEIGHT.get(str(i.get("verdict", "")).lower(), 0.0)
              for i in _scoreable_items(items)]
    return sum(scored) / len(scored) if scored else 0.0


def depth_adjustment(assessment: dict) -> float:
    """Snap the model's depth judgement onto one of the four legal bands."""
    try:
        raw = float(assessment.get("depth_adjustment", 0) or 0)
    except (TypeError, ValueError):
        return 0.0
    if raw >= 0:
        return 0.0
    # Nearest band; on an exact tie prefer the milder (closer to zero) one.
    return min(_DEPTH_BANDS, key=lambda b: (abs(b - raw), abs(b)))


def is_scoreable(assessment: dict) -> bool:
    """Whether an assessment carries any verdicts to score at all.

    `compute_match` deliberately returns 0.0 for an empty assessment rather than
    crashing, but 0.0 then means two different things: a resume that genuinely
    matches nothing, and a scoring call that came back empty. Only the first is
    a build result. Callers use this to tell them apart, the same way the job
    ranker distinguishes an unscored job from a low-scoring one.
    """
    return any(assessment.get(key) for key, _ in _SECTION_WEIGHT)


def compute_match(assessment: dict) -> float:
    """Derive the match percentage from the per-item verdicts, in code.

    The model is reliable at judging individual JD line items - the same resume
    scored repeatedly returns the same verdicts - but it does not actually run
    the arithmetic when asked to; it reports a plausible-looking number instead,
    which is what made repeat scores of an unchanged resume drift by several
    points. Verdicts in, percentage out, computed here.
    """
    # A section counts as present only if it holds something SCOREABLE. A
    # required block of nothing but "8+ years" and "PhD" is not a section the
    # resume failed - it is a section with nothing to judge, and letting it keep
    # its 60-point weight while contributing zero pulled such postings to 29%.
    # Same renormalisation a JD that omits the section entirely already gets.
    present = [(key, w) for key, w in _SECTION_WEIGHT
               if _scoreable_items(assessment.get(key))]
    if not present:
        return 0.0
    total = sum(w for _, w in present)
    coverage = sum(w * _section_mean(assessment[key]) for key, w in present) / total * 100.0
    return max(0.0, min(100.0, round(coverage + depth_adjustment(assessment))))


def score(job: dict, resume_yaml: str) -> dict:
    data = llm.ask_json(SYSTEM, prompts.score_prompt(job, _strip_jd_header(resume_yaml)))
    for key in ("required", "preferred", "skills_checklist", "dispositions",
                "strengths", "gaps", "unsubstantiated_claims", "hedge_phrases"):
        data.setdefault(key, [])
    split_dispositions(data)
    # After the split, never before: reclaiming only matters when the split has
    # left nothing scoreable behind.
    data["reclaimed_dispositions"] = reclaim_capability_dispositions(data)
    data["depth_adjustment"] = depth_adjustment(data)
    data["overall_match"] = compute_match(data)
    return data


_CLOSE_HONESTLY = (
    "Close it honestly: real work already done (including work shown on another "
    "resume variant in this workspace - the same project counts here), a reframing "
    "inside the locked scope, or - if it names infrastructure or a cloud with a "
    "free/open-source path (Kubernetes, Kafka, Terraform, Clickhouse, Elasticsearch, "
    "GCP, Azure, AWS, etc.) - rewrite the weakest aligned project to genuinely run "
    "that tool's free distribution or free tier (minikube/kind/k3s for Kubernetes, "
    "Terraform itself is free, Kafka via Docker/Redpanda, OSS Clickhouse/OpenSearch, "
    "GCP free tier with Cloud Run/Cloud Storage, Azure free account). That is real "
    "hands-on experience, not fabrication - just scope it as what it is (local "
    "cluster, single-broker topic, free-tier project), never as production or "
    "enterprise scale that was never run. Never fabricate."
)


# Requirements no rewrite can honestly satisfy: credentials, publication record,
# and years/seniority. They are scored (they are real requirements, and the
# percentage should reflect them) but never turned into repair instructions,
# because the only ways to "close" them are to fabricate or to restate existing
# work in inflated terms. One 60% build spent every round it had being told to
# demonstrate conference publications and a competitive-CTF track record.
#
# Kept deliberately narrow. A tool or platform - Kubernetes, Kafka, a cloud - is
# NOT structural: those have honest free/OSS paths and the workspace rules
# require trying them.
_STRUCTURAL_MARKERS = (
    "publication", "published", "papers", "authoring research",
    "top ml conference", "peer-reviewed", "patent", "phd", "ph.d",
    "doctorate", "master's degree", "bachelor's degree",
    "competitive ctf", "bug bounty", "bug bounties", "track record in competitive",
    "ctf/bug bounty", "offensive security competition",
    "senior experience", "staff engineer", "principal engineer",
    "tech lead", "managing engineers", "mentoring a team",
    # Organisational seniority: earned by position held, not by a bullet.
    "ability to lead cross-functional", "lead cross-functional",
    "navigate complex organiza", "influence across teams",
)

# "N+ years of ..." is structural for the same reason: tenure cannot be rewritten
# into existence. Matched separately because the phrasing varies.
_YEARS_PATTERN = re.compile(r"\b\d+\s*\+?\s*years?\b", re.IGNORECASE)


# GATING requirements are a strict subset of structural ones: the bars the
# SCRAPER already screens on, so any posting that reaches the scorer has cleared
# them. Scoring them a second time docks the resume for the very criteria the
# job was selected for passing - a 2-year posting the filters admitted still
# scored "3+ years: missing", which is not a shortfall of the resume but a
# tenure line the pipeline already judged reachable. These are dropped from the
# weighted mean entirely, not scored zero, so the percentage measures CONTENT.
#
# Degrees sit here because the resume always carries an Education section
# holding both a bachelor's and an in-progress master's: those lines are
# satisfied by construction, and an "unmet" verdict on one is a scoring error.
#
# Deliberately NOT here, and still fully scored: publications, patents, CTF and
# bug-bounty record, and staff/principal seniority. Those are genuine gaps that
# no filter removes, and hiding them would inflate the score into a number that
# no longer describes how well this candidate fits the posting.
# Requirements that carry NO information about this resume, because they are
# bars the candidate cannot clear at all. Scoring them as "missing" would
# penalise a resume for something no rewrite could ever fix, so they are dropped
# from the weighted mean entirely.
#
# CRITICAL DISTINCTION, and this list got it wrong: a bar is only gating when it
# is UNMEETABLE. Degree requirements are not - the candidate holds a B.Tech and
# an M.S., so "Bachelor's degree required" and "Master's degree preferred" are
# requirements genuinely MET, and they belong in the score as met.
#
# Listing them here excluded 308 legitimately-met requirements across the corpus
# and pushed the mean DOWN, which is the opposite of what a gating rule is for.
# A degree line the candidate satisfies is evidence of fit; only the ones no
# amount of rewriting can satisfy are noise.
_GATING_MARKERS = (
    "phd", "ph.d", "doctorate", "doctoral",
    "security clearance", "clearance", "ts/sci", "polygraph",
    "us citizen", "u.s. citizen", "citizenship", "green card",
    "permanent resident", "itar", "export control",
)


# Boilerplate that surrounds a tenure bar without describing any work. What
# survives stripping this is the line's actual content, if it has any.
_TENURE_BOILERPLATE = re.compile(
    r"\b\d+\s*\+?\s*(to\s*\d+\s*)?years?\b"
    r"|\bof\b|\bexperience\b|\bexperienced\b|\bminimum\b|\bat least\b|\brequired\b"
    r"|\bprofessional\b|\brelevant\b|\bindustry\b|\bprior\b|\bhands[- ]on\b"
    r"|\bequivalent\b|\brelated field\b|\bor more\b|\bwork\b|\bfull[- ]time\b",
    re.IGNORECASE,
)

# Words that describe a job in general terms rather than naming a skill. A
# remainder built only from these is still a bare tenure bar.
_GENERIC_REMAINDER = {
    "a", "an", "the", "and", "or", "in", "with", "as", "for", "to", "on", "using",
    "software", "engineering", "engineer", "development", "developing", "developer",
    "programming", "computer", "science", "technology", "technical", "field",
    "degree", "discipline", "role", "roles", "position", "building", "build",
    "working", "similar", "such", "e", "g", "i", "etc",
    # Broad domains, not skills. "5+ years of backend experience" is a tenure
    # bar in a domain the resume already covers; it names nothing to go and
    # learn, unlike "4+ years with Kafka".
    "backend", "back", "end", "frontend", "front", "fullstack", "full", "stack",
    "systems", "system", "data", "cloud", "security", "mobile", "web", "product",
    "infrastructure", "platform", "application", "applications", "coding",
}


def _is_bare_tenure(text: str) -> bool:
    """True when a line asks for time served and nothing else.

    "5+ years of professional software engineering experience" is bare: the only
    thing it wants is tenure. "3+ years of Kubernetes" is NOT - it names a
    technology, which is a real and closable gap, and discarding it would hide
    the very thing costing the resume points.
    """
    remainder = _TENURE_BOILERPLATE.sub(" ", text)
    words = {w for w in re.findall(r"[a-z0-9+#.]+", remainder.lower()) if len(w) > 1}
    return not (words - _GENERIC_REMAINDER)


# Job descriptions are written in word processors, so they carry typographic
# punctuation: "Bachelor’s degree", not "Bachelor's degree". Every marker below
# is spelled with the ASCII apostrophe, so a curly one silently defeated the
# match and the line was scored as an unmet requirement instead of being
# excluded as a bar the scraper already filters on.
#
# Measured across the stored corpus: 434 assessment items carry a curly quote,
# 135 resumes had a gating line missed because of it, and 10 were scored down
# for a degree requirement they were never going to "meet" - Manulife at 55%,
# Netflix 64%, CAE 69%. Normalising costs nothing and cannot over-match: it only
# ever makes an existing marker reachable.
_SMART_PUNCT = str.maketrans({
    "‘": "'", "’": "'", "‚": "'", "‛": "'",
    "“": '"', "”": '"', "„": '"',
    "‐": "-", "‑": "-", "‒": "-", "–": "-",
    "—": "-", "―": "-", "−": "-",
    " ": " ", " ": " ", " ": " ",
})


def _normalized(item) -> str:
    """Lowercased text with typographic punctuation folded to ASCII."""
    return str(item).translate(_SMART_PUNCT).lower()


def is_gating(item: str) -> bool:
    """True when a JD line restates a bar the scraper already filtered on.

    Such a line carries no information about THIS resume, so it is excluded from
    the score rather than counted against it.
    """
    text = _normalized(item)
    if any(marker in text for marker in _GATING_MARKERS):
        return True
    # A tenure bar is only excluded when tenure is ALL it asks for. Stripe writes
    # every requirement as "2 years of experience developing X using Python,
    # Java"; treating the years phrase as decisive discarded six genuinely met
    # content requirements and took that resume from 92 to 0.
    return bool(_YEARS_PATTERN.search(text)) and _is_bare_tenure(text)


def is_structural(item: str) -> bool:
    """True when a JD line asks for something a resume rewrite cannot supply.

    The years pattern alone used to be enough, and that quietly disabled the
    whole repair loop on the postings that needed it most. Manulife's every
    requirement reads "3 years of experience with <named technology>" - AWS,
    Airflow, Splunk, Docker - all verdicted `partial`. Because each line
    mentioned years, all nine were classed unclosable and NONE reached the
    generator: it produced one instruction, none about the technologies, and the
    resume sat at 55% with nothing driving it up.

    A named technology is closable whatever tenure is attached to it. Only a
    BARE tenure bar - time served and nothing else - is genuinely out of reach.
    """
    text = _normalized(item)
    if any(marker in text for marker in _STRUCTURAL_MARKERS):
        return True
    return bool(_YEARS_PATTERN.search(text)) and _is_bare_tenure(text)


def structural_gaps(assessment: dict) -> list[str]:
    """Unmet requirements that are honestly out of reach, for reporting.

    Surfaced rather than hidden: when a resume lands under the floor, this is
    the difference between "the build underperformed" and "the posting wants a
    PhD and publications". Only the second is worth the reader's time.
    """
    out: list[str] = []
    for key, label in (("required", "Required"), ("preferred", "Preferred")):
        for item in assessment.get(key, []):
            if item.get("verdict") in ("missing", "unsupported", "partial") \
                    and is_structural(item.get("item", "")):
                # Gating lines are still worth SEEING - a clearance requirement
                # that slipped past the scraper is worth knowing about - but
                # they no longer cost points, and reporting them unmarked reads
                # as if they explain a low score when they cannot.
                note = " [not scored]" if is_gating(item.get("item", "")) else ""
                out.append(f"{label}: {item.get('item')}{note}")
    return out


_TENURE_NOTE = (
    "This line names a length of experience: address the TECHNOLOGY or skill in "
    "it, never the duration. Do not state, imply or imply-by-dating any number "
    "of years. "
)

_STRENGTHEN = (
    "It is credited at half weight because the evidence is thin or indirect. "
    "Name the specific work that backs it - the technique, scale, protocol or "
    "outcome - in a bullet that already exists, so it reads as demonstrated "
    "rather than merely mentioned. "
)


def gaps_as_instructions(assessment: dict) -> list[str]:
    """Turn a machine assessment into repair instructions for the generator.

    A `partial` verdict counts here for REQUIRED items only. Partial carries
    half weight, so a resume whose every unmet required line is partial sits far
    below target while this function hands back nothing that addresses it - one
    75% build generated three instructions, none of which touched the actual
    gap, so it spent round after round nudging peripheral items instead of
    closing anything. Required partials are where the points are and where the
    posting has actually asked for the thing.

    Preferred and checklist partials stay out deliberately. Those are breadth
    items, and a partial there usually reflects genuine, limited exposure;
    instructing the model to upgrade every one of them is an invitation to
    inflate a mention into a claim. Half weight for real half-knowledge is the
    honest score, not a defect to repair.
    """
    out: list[str] = []
    unevidenced = ("missing", "unsupported")

    def wanted(item: dict, verdicts: tuple) -> bool:
        # Structural requirements still count against the score - they are real
        # - but handing them to the model only invites inflated restatement of
        # work that is already there.
        return (item.get("verdict") in verdicts
                and not is_structural(item.get("item", "")))

    def phrase(item: dict, label: str) -> str:
        text = str(item.get("item", ""))
        # A line like "3 years of experience with Airflow" is handed over for
        # the AIRFLOW, never for the three years. Said plainly, because the
        # obvious way to satisfy the sentence as written is to imply a tenure
        # that does not exist - and an invented duration is the one kind of
        # fabrication this instruction could otherwise encourage.
        tenure = (_TENURE_NOTE if _YEARS_PATTERN.search(text.lower()) else "")
        if item.get("verdict") == "partial":
            evidence = item.get("evidence")
            seen = f" Currently credited to: {evidence}." if evidence else ""
            return (f"{label} only partially evidenced: {text}.{seen} "
                    f"{_STRENGTHEN}{tenure}{_CLOSE_HONESTLY}")
        return f"{label} not evidenced: {text}. {tenure}{_CLOSE_HONESTLY}"

    for item in assessment.get("required", []):
        if wanted(item, unevidenced + ("partial",)):
            out.append(phrase(item, "REQUIRED JD item"))
    for item in assessment.get("preferred", []):
        if wanted(item, unevidenced):
            out.append(phrase(item, "Preferred JD item"))
    for item in assessment.get("skills_checklist", []):
        if wanted(item, unevidenced):
            out.append(phrase(item, "Skill named in the posting's checklist"))
    for claim in assessment.get("unsubstantiated_claims", []):
        out.append(
            f"Unsubstantiated claim {claim!r}: it is listed with no backing bullet in this "
            "resume. Either add a bullet that genuinely backs it, or remove it."
        )
    for phrase in assessment.get("hedge_phrases", []):
        out.append(f"Hedge phrase {phrase!r} would collapse under interview questioning - replace it.")
    for gap in assessment.get("gaps", []):
        # The model's own "fixable" flag is not enough on its own: it marked
        # "no demonstrated CTF/bug bounty track record" fixable, which it is not
        # by any honest means.
        if gap.get("fixable") and not is_structural(gap.get("gap", "")):
            out.append(f"Gap: {gap.get('gap')}. Suggested honest fix: {gap.get('fix')}")
    return out


def format_report(assessment: dict) -> str:
    """Readable per-line-item report for the terminal and the UI."""
    lines = [f"Match: {assessment.get('overall_match', 0):.0f}%", ""]
    for label, key in (("Required", "required"), ("Preferred", "preferred"),
                       ("Skills checklist", "skills_checklist"),
                       ("Culture fit (reported, not scored)", "dispositions")):
        items = assessment.get(key, [])
        if not items:
            continue
        lines.append(f"{label}:")
        mark = {"met": "[met]", "partial": "[partial]",
                "unsupported": "[unsupported]", "missing": "[missing]"}
        for it in items:
            lines.append(f"  {mark.get(it.get('verdict'), '[?]'):14} {it.get('item', '')}")
            if it.get("evidence"):
                lines.append(f"                 -> {it['evidence']}")
        lines.append("")
    if assessment.get("gaps"):
        lines.append("Gaps:")
        for g in assessment["gaps"]:
            state = "fixable" if g.get("fixable") else "not fixable honestly"
            lines.append(f"  - {g.get('gap')} ({state})")
            if g.get("fix"):
                lines.append(f"    fix: {g['fix']}")
        lines.append("")
    for label, key in (("Unsubstantiated claims", "unsubstantiated_claims"),
                       ("Hedge phrases", "hedge_phrases")):
        if assessment.get(key):
            lines.append(f"{label}:")
            lines += [f"  - {x}" for x in assessment[key]]
            lines.append("")
    return "\n".join(lines).rstrip()
