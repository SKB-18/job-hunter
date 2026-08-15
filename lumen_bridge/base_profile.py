"""Locked facts about the candidate - FILL THIS IN WITH YOUR OWN.

Everything here is assembled by Python, never written by the model. The model
only supplies per-JD wording (summary, skills, bullets, projects). That
guarantees dates, institutions, section order, achievements and the design block
can never drift, which is what a model-written resume otherwise gets wrong.

The values below are PLACEHOLDERS. Replace them with your own details before
building anything: nothing in this file is invented per job, so whatever is here
is what lands on every resume.
"""
from __future__ import annotations

CONTACT = {
    "name": "Your Name",
    "location": "City, ST",                 # never replaced with the JD location
    "email": "you@example.com",
    "phone": "+1-555-0100",
    "social_networks": [
        {"network": "LinkedIn", "username": "your-linkedin-handle"},
        {"network": "GitHub", "username": "your-github-handle"},
    ],
}

# Education is fixed. Only the coursework highlight is JD-tunable, and even that
# is picked from real coursework by the model.
EDUCATION = [
    {
        "institution": "Example University",
        "area": "Your Field | GPA: 4.0/4.0",
        "degree": "M.S.",
        "start_date": "2024-08",
        "end_date": "2026-05",
        "location": "City, ST",
        # Shown when the model has nothing better for this JD.
        "default_highlight": "Coursework: list your relevant coursework here",
    },
]

# Roles in reverse-chronological order. `end_date: "present"` marks the current
# one - its bullets are written in present continuous.
EXPERIENCE = [
    {
        "company": "Example Employer",
        "default_position": "Software Engineer",
        "location": "City, ST",
        "start_date": "2025-01",
        "end_date": "present",        # "present" -> bullets in present continuous
        # How far the model may restyle the title for a given JD. Keep this
        # honest: it is what stops a junior role being retitled as a senior one.
        "title_rule": "May be retitled to match the JD's wording at the same "
                      "level; never promoted to senior, staff or lead.",
        # What the role actually covered. The model may not claim beyond it.
        "scope_lock": "Describe the real scope of this role here, so bullets "
                      "cannot inflate it.",
    },
]

# Month a core project started/ended, so dates never drift between builds.
CORE_PROJECT_DATES = {
    "Your Project Name": ("2025-01", "2025-04"),
}

# Real projects whose provenance must never be reworded (dates AND labels).
LOCKED_REAL_PROJECT_DATES: dict[str, tuple[str, str]] = {}

LOCKED_PROJECT_LABELS: dict[str, str] = {}

CERTIFICATIONS = [
    "Example Cloud Practitioner Certification",
    "Example Cloud Fundamentals Certification",
]

# Appended verbatim, always last, never replaced.
ACHIEVEMENTS_VERBATIM = [
    "Academic: describe scholarships, honours or competition results here",
    "Other: describe anything else that belongs verbatim on every resume",
]

LOCALE = {
    "language": "en",
    # The word rendercv substitutes for an ongoing `end_date: present`. It must
    # be the literal word, matching the hand-built base resume: setting it to a
    # date made the current the present role role render as "Aug 2026 - Aug 2026" instead of
    # "Aug 2026 - Present", which reads as a one-month job that already ended.
    "present": "Present",
    "date_template": "MONTH_ABBREVIATION YEAR",
    "to": "–",
    "abbreviations_for_months": [
        "Jan", "Feb", "Mar", "Apr", "May", "Jun",
        "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
    ],
}

# Phrases the rules ban outright.
BANNED_PHRASES = [
    "leveraged", "leveraging", "spearheaded", "cutting-edge", "robust end-to-end",
    "passionate", "synergy", "utilized", "innovative solutions",
]

# Achievement labels must name a capability, never employer/role fit.
BANNED_ACHIEVEMENT_LABELS = [
    "company fit", "product fit", "role fit", "job fit", "jd fit",
    "platform fit", "growth data fit", "trading systems fit", "company platform fit",
]

COMPANY_ORDER = [e["company"] for e in EXPERIENCE]


def experience_by_company(company: str) -> dict | None:
    for entry in EXPERIENCE:
        if entry["company"] == company:
            return entry
    return None
