"""Rule engine.

`validate_content` runs the AGENTS.md content rules against the model's JSON
before anything is rendered, so violations can be fed straight back to the model
as a repair instruction. `validate_document` runs the checks that need the
assembled YAML text - notably the workspace's own check_technically_sound.py.
"""
from __future__ import annotations

import re
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

from . import base_profile as bp
from . import config as cfg

PROVENANCE_LABELS = {
    "graduate project", "graduate research project", "graduate systems project",
    "graduate capstone", "research project", "personal project",
}

# Case-sensitive on purpose: "PagedAttention-style" or "Redshift-style" claims a
# named product's behaviour without having used it, while lowercase compounds
# ("transaction-style", "production-style") are ordinary description.
HEDGE_PATTERNS = [
    re.compile(r"\b[A-Z][A-Za-z0-9]*-style\b"),
    re.compile(r"\bexposure to\b", re.IGNORECASE),
    re.compile(r"\bfamiliarity with\b", re.IGNORECASE),
    re.compile(r"\bworking knowledge of\b", re.IGNORECASE),
    re.compile(r"\bconceptual understanding\b", re.IGNORECASE),
]


@lru_cache(maxsize=1)
def _soundness_module():
    """Load check_technically_sound.py and borrow its own SOFT/TECH regexes.

    Importing the workspace script rather than copying its patterns means the
    pre-render check and the post-render gate can never drift apart: a bullet
    that passes here is one the checker will also accept.
    """
    import importlib.util

    spec = importlib.util.spec_from_file_location("_soundness", cfg.SOUNDNESS_CHECKER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _soft_re():
    return _soundness_module().SOFT


def _tech_re():
    return _soundness_module().TECH


def _norm(text: str) -> str:
    """Lowercase with punctuation flattened, for tolerant substring matching.

    Keeps '+' and '#' so 'C++' and 'C#' survive, and collapses everything else
    to single spaces so 'Microsoft Certified: Azure Fundamentals (AZ-900)' and
    'Azure Fundamentals' compare cleanly.
    """
    return re.sub(r"[^a-z0-9+#]+", " ", str(text).lower()).strip()


def _ym(value: str) -> tuple[int, int] | None:
    m = re.fullmatch(r"(\d{4})-(\d{2})", str(value).strip())
    return (int(m.group(1)), int(m.group(2))) if m else None


CEILING = _ym(cfg.SYNTHETIC_DATE_CEILING)
FLOOR = _ym(cfg.SYNTHETIC_DATE_FLOOR)


def _month_index(d: tuple[int, int]) -> int:
    """Absolute month number, so date spans are plain integer arithmetic."""
    return d[0] * 12 + d[1] - 1


def _month_label(index: int) -> str:
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def _is_movable(project: dict) -> bool:
    """True when a project's dates are not pinned by the rulebook."""
    name = str(project.get("name", "")).lower()
    locked = {**bp.CORE_PROJECT_DATES, **bp.LOCKED_REAL_PROJECT_DATES}
    return not any(k.lower() in name for k in locked)


def spread_movable_dates(content: dict) -> bool:
    """Re-date movable projects onto evenly spaced slots. True if anything moved.

    The three date rules - distinct starts, distinct ends, one project per slice
    of the M.S. window - are pure arithmetic, and the validator already computes
    the exact windows it wants filled. Sending them to the model instead spent a
    full repair round (~14k tokens and ~50s) doing integer division, and a round
    that failed to satisfy them cost another. Locked core and real-pool dates are
    never touched; only projects the rulebook leaves free move, each keeping its
    own duration.
    """
    projects = content.get("projects") or []
    free = [p for p in projects if _is_movable(p)]
    if len(free) < 2 or not FLOOR or not CEILING:
        return False

    span_lo = _month_index(FLOOR)
    span_hi = _month_index(CEILING) - cfg.PROJECT_MIN_DURATION_MONTHS
    if span_hi <= span_lo:
        return False

    n = len(free)
    edges = [span_lo + round(i * (span_hi - span_lo + 1) / n) for i in range(n + 1)]

    # Keep the existing chronology: the earliest project keeps the earliest
    # slot, so re-dating never reshuffles how the resume reads.
    def current_start(p):
        ym = _ym(p.get("start_date", ""))
        return _month_index(ym) if ym else span_lo

    ceiling_index = _month_index(CEILING)
    changed = False

    for i, project in enumerate(sorted(free, key=current_start)):
        start_ym = _ym(project.get("start_date", ""))
        end_ym = _ym(project.get("end_date", ""))
        duration = (
            _month_index(end_ym) - _month_index(start_ym)
            if start_ym and end_ym else cfg.PROJECT_MIN_DURATION_MONTHS
        )
        duration = max(cfg.PROJECT_MIN_DURATION_MONTHS, duration)

        # Land inside slice i. The +i offset keeps starts in distinct months
        # even where two slices round to the same first month.
        start = max(span_lo, min(edges[i] + i % max(1, edges[i + 1] - edges[i]), span_hi))
        end = min(start + duration, ceiling_index)
        if end - start < cfg.PROJECT_MIN_DURATION_MONTHS:
            start = max(span_lo, end - cfg.PROJECT_MIN_DURATION_MONTHS)

        new_start, new_end = _month_label(start), _month_label(end)
        if project.get("start_date") != new_start or project.get("end_date") != new_end:
            project["start_date"], project["end_date"] = new_start, new_end
            changed = True

    return changed


#: Skills rows that describe credentials rather than capabilities. A tech token
#: must never be appended to one of these - "Certifications: AWS Certified Cloud
#: Practitioner; ...; Redis" claims a certification that does not exist.
_NON_TECH_SKILL_LABELS = ("certification", "award", "language", "interest")


def cover_project_tech_in_skills(content: dict) -> bool:
    """Add project tech that no Skills row mentions. True if anything changed.

    This is bookkeeping, not judgement: the resume already asserts it used the
    technology - it is sitting in the project's own tech line - and the rule is
    simply that Skills must name everything the projects demonstrate, because a
    recruiter filtering on a keyword reads Skills and nothing else.

    It was costing model rounds. Measured across 74 builds of the 2026-08-14
    backlog run it was the third most common violation (112 of 865, 13%), and
    nine instances still shipped after exhausting all four repair rounds - the
    model would fix one row and knock another loose. Copying a token the resume
    already contains from one field into another does not need a ~14k-token
    round trip, for the same reason `spread_movable_dates` does not.

    Placement is by co-occurrence: the row already naming the most of that
    project's OTHER technologies is the row where this one belongs. Credential
    rows are never targets, and nothing is ever removed or reworded.
    """
    skills = content.get("skills") or []
    projects = content.get("projects") or []
    if not skills or not projects:
        return False

    targets = [
        r for r in skills
        if isinstance(r, dict)
        and not any(bad in str(r.get("label", "")).lower()
                    for bad in _NON_TECH_SKILL_LABELS)
    ]
    if not targets:
        return False

    def skills_blob() -> str:
        return _norm(" ".join(
            f"{r.get('label', '')} {r.get('details', '')}" for r in skills
        ))

    changed = False
    for project in projects:
        loc = str(project.get("location", ""))
        if "|" not in loc:
            continue
        techs = [t.strip() for t in loc.split("|", 1)[1].split(",") if t.strip()]
        heads = [_norm(re.split(r"[(]", t)[0]) for t in techs]

        for tech, head in zip(techs, heads):
            if len(head) < 2 or head in skills_blob():
                continue

            # Score each candidate row by how many of THIS project's other
            # technologies it already names. A project's stack tends to live
            # in one or two rows, so this puts the missing token beside its
            # own neighbours rather than wherever there happened to be room.
            def affinity(row: dict) -> int:
                blob = _norm(f"{row.get('label', '')} {row.get('details', '')}")
                return sum(1 for h in heads if h and h != head and h in blob)

            best = max(targets, key=affinity)
            if affinity(best) == 0:
                # Nothing related anywhere: fall back to the longest row, which
                # is the general-purpose one rather than a narrow specialism.
                best = max(targets, key=lambda r: len(str(r.get("details", ""))))

            details = str(best.get("details", "")).rstrip()
            best["details"] = f"{details}, {tech}" if details else tech
            changed = True

    return changed


def validate_content(content: dict, job: dict | None = None,
                     *, overflow_trimmed: bool = False) -> list[str]:
    """Return a list of human-readable rule violations (empty == compliant).

    `job` is optional; when supplied it enables the checks that need to know the
    target company, such as project names mirroring the employer.

    `overflow_trimmed` lowers the project bullet floor to
    cfg.ABSOLUTE_BULLET_FLOOR. Set it only after the overflow ladder has
    genuinely exhausted spacing compression and merging - the trim and prune
    passes are the only paths allowed to drop a point, and the build reports
    either as outstanding.

    Prune shares this floor rather than getting a lower one of its own: it
    thins the least JD-relevant projects by a point or two, it does not strip
    them, so a pruned project is still a project.
    """
    v: list[str] = []
    target_company = str((job or {}).get("company", "")).strip()

    # ── Summary ─────────────────────────────────────────────────────
    summary = (content.get("summary") or "").strip()
    if not summary:
        v.append("Summary is missing. It must be exactly one bullet.")
    else:
        plain = re.sub(r"\*+", "", summary).lstrip()
        if not plain.startswith("Engineer"):
            v.append(
                f"Summary must open with the plain word 'Engineer' (or 'Engineer "
                f"focused on ...'). It currently opens with: {plain[:60]!r}"
            )
        if "expertise" in summary.lower():
            v.append("Summary uses 'expertise' - banned in the summary opener.")
        if re.search(r"(?i)\b(company|platform|role|job|jd)\s+fit\b", summary):
            v.append("Summary contains a company/platform-fit recap - banned.")
        v += _banned_words(summary, "Summary")
        v += _hedges(summary, "Summary")
        if len(summary.split()) < 20:
            v.append(f"Summary is too thin ({len(summary.split())} words); write 2-4 sentences.")

    # ── Skills ──────────────────────────────────────────────────────
    skills = content.get("skills") or []
    lo, hi = cfg.SKILLS_ROWS
    if not lo <= len(skills) <= hi:
        v.append(f"Skills must have {lo}-{hi} rows; found {len(skills)}.")
    labels = " ".join(str(r.get("label", "")) for r in skills).lower()
    ai_row = next((r for r in skills if "ai tool" in str(r.get("label", "")).lower()), None)
    if ai_row is None:
        v.append(
            "Skills is missing the mandatory AI tooling row (label 'AI Tooling', "
            "listing Claude Code plus whichever of Codex / Cursor is honest)."
        )
    elif "claude code" not in _norm(ai_row.get("details", "")):
        # Claude Code is the daily build loop, so it is a fact about the toolset
        # rather than a per-JD keyword. Left optional ("whichever is honest"),
        # builds quietly shipped "Cursor, Codex" and dropped it.
        v.append(
            "The AI Tooling row must name Claude Code; it is the primary build "
            f"tool, not an optional keyword. Got: {ai_row.get('details')!r}."
        )

    # Certifications are credentials, not keywords: the row is always present and
    # always complete, never trimmed to make room for role-specific tooling.
    cert_row = next(
        (r for r in skills if "certification" in str(r.get("label", "")).lower()), None
    )
    if cert_row is None:
        v.append(
            "Skills is missing the mandatory 'Certifications' row listing: "
            + "; ".join(bp.CERTIFICATIONS)
        )
    else:
        cert_text = _norm(str(cert_row.get("details", "")))
        for cert in bp.CERTIFICATIONS:
            # Match on the distinctive head of the credential so wording may
            # vary ("Azure Fundamentals" vs "Microsoft Certified: Azure
            # Fundamentals (AZ-900)") without the check going blind.
            key = _norm(re.split(r"[(:]", cert)[0])
            if key and key not in cert_text:
                v.append(
                    f"Certifications row is missing {cert!r}. Every certification is "
                    "listed on every resume and is never dropped."
                )

    for row in skills:
        label = str(row.get("label", "")).strip()
        details = str(row.get("details", "")).strip()
        if not label:
            v.append("A skills row has no label.")
        if not details:
            v.append(f"Skills row {label!r} has no details.")
        v += _banned_words(details, f"Skills row {label!r}")
        v += _hedges(details, f"Skills row {label!r}")

    # ── Experience ──────────────────────────────────────────────────
    exp = content.get("experience") or []
    got = [e.get("company") for e in exp]
    if got != bp.COMPANY_ORDER:
        v.append(
            "Experience must be exactly these four companies in this order: "
            f"{bp.COMPANY_ORDER}. Received: {got}."
        )
    lo, hi = cfg.EXPERIENCE_BULLETS
    for e in exp:
        company = e.get("company", "?")
        hl = e.get("highlights") or []
        if not lo <= len(hl) <= hi:
            v.append(f"{company}: needs {lo}-{hi} bullets; found {len(hl)}.")
        pos = str(e.get("position", "")).strip()
        if not pos:
            v.append(f"{company}: position title is empty.")
        if company == "Example University" and "Research Assistant" not in pos:
            v.append(f"Example University title must keep 'Research Assistant'; got {pos!r}.")
        if company == "Perspect AI" and "Intern" not in pos:
            v.append(f"Perspect AI title must retain 'Intern'; got {pos!r}.")
        v += _bullet_violations(hl, f"{company} experience")
        v += _tense_violations(hl, _profile_end_date(company), f"{company} experience")

    # ── Projects ────────────────────────────────────────────────────
    projects = content.get("projects") or []
    if len(projects) != cfg.PROJECT_COUNT:
        v.append(
            f"Projects must be exactly {cfg.PROJECT_COUNT} (2 core + 4 JD-aligned, or "
            f"3 core + 3 aligned when a real pool project is promoted); "
            f"found {len(projects)}."
        )
    names = [str(p.get("name", "")) for p in projects]
    for core in cfg.CORE_PROJECTS:
        if not any(core.lower() in n.lower() for n in names):
            v.append(f"Core project '{core}' is missing and can never be dropped.")

    # A project heading is the NAME, nothing else. Every project's first bullet
    # already opens by saying what the project is, so "AccessGuard - Conditional
    # Access policy engine" states the same thing twice, one line apart, and
    # spends heading width on a label instead of on evidence. Capability
    # keywords belong in the tech line or a bullet, where they are backed.
    # " - ", " -- ", " : " and "Name: descriptor" all separate a name from a
    # tagline. A colon needs no leading space, so it is matched separately -
    # while "Multi-Tenant Gateway" must NOT match, which is why the dash form
    # requires spaces on both sides.
    for name in names:
        if re.search(r"\s[-–—]\s|:\s", name):
            v.append(
                f"Project name '{name}' carries a descriptor after a dash or "
                f"colon. Use the bare name - the first bullet already says what "
                f"it is, so the heading must not repeat it."
            )

    # A third project may be promoted to core when the role genuinely aligns with
    # it, which makes the resume 3 core + 3 aligned. It stays one of the 6, and
    # only a real pool project is eligible - promoting a synthetic project would
    # mean inventing something and then calling it foundational.
    declared_core = [
        p for p in projects if str(p.get("kind", "")).strip().lower() == "core"
    ]
    if len(declared_core) > cfg.MAX_CORE_PROJECTS:
        v.append(
            f"{len(declared_core)} projects are marked kind='core'; at most "
            f"{cfg.MAX_CORE_PROJECTS} may be ({', '.join(cfg.CORE_PROJECTS)} plus one "
            "role-aligned promotion). Mark the rest kind='aligned'."
        )
    for p in declared_core:
        name = str(p.get("name", "?"))
        standing = any(c.lower() in name.lower() for c in cfg.CORE_PROJECTS)
        eligible = any(c.lower() in name.lower() for c in cfg.THIRD_CORE_ELIGIBLE)
        if not standing and not eligible:
            v.append(
                f"Project '{name}' is marked kind='core' but only "
                f"{', '.join(cfg.THIRD_CORE_ELIGIBLE)} may be promoted to a third core "
                "slot. A synthetic project is always kind='aligned'."
            )

    seen_names: set[str] = set()
    for n in names:
        key = n.strip().lower()
        if key and key in seen_names:
            v.append(f"Project name {n!r} appears more than once; every project must be distinct.")
        seen_names.add(key)

    # A synthetic project must never mirror the employer's name.
    token = re.sub(r"[^a-z0-9]", "", target_company.lower())
    if len(token) >= 4:
        for n in names:
            if token in re.sub(r"[^a-z0-9]", "", n.lower()):
                v.append(
                    f"Project {n!r} carries the target company's name. Keywords belong in "
                    "the bullets, never in the project title."
                )

    seen_personal = 0
    for p in projects:
        name = str(p.get("name", "?"))
        hl = p.get("highlights") or []
        is_core = any(c.lower() in name.lower() for c in cfg.CORE_PROJECTS)
        blo, bhi = cfg.CORE_BULLETS if is_core else cfg.ALIGNED_BULLETS
        if overflow_trimmed:
            blo = cfg.ABSOLUTE_BULLET_FLOOR
        if not blo <= len(hl) <= bhi:
            kind = "core" if is_core else "aligned"
            v.append(
                f"Project '{name}' ({kind}) needs {blo}-{bhi} bullets; found {len(hl)}. "
                f"The {cfg.DEEP_PROJECT_COUNT} projects closest to this job description carry "
                f"{cfg.PROJECT_BULLET_TARGET}; the rest carry {cfg.DEEP_PROJECT_FALLBACK}. Add "
                f"bullets to reach that - never remove one merely to save space."
            )

        # The name is a name, not a description. A tagline stapled on ("Causica
        # - Causal Inference Platform") gets repeated by the mandatory first
        # bullet, which then reads like a database record rather than a
        # sentence: "**Causica - Causal Inference Platform** is a FastAPI
        # experiment system where...".
        if re.search(r"\s[-–—:]\s", name):
            head = re.split(r"\s[-–—:]\s", name)[0].strip()
            v.append(
                f"Project name {name!r} has a tagline appended. Use just {head!r} as the "
                f"name and put what it is into the first bullet: '**{head}** is a ...'."
            )

        if hl:
            first = re.sub(r"\*+", "", hl[0])
            stem = re.split(r"[^A-Za-z0-9]+", name)[0]
            if stem and stem.lower() not in first.lower():
                v.append(
                    f"Project '{name}': the first bullet must explain in plain English "
                    "what the project is and what it does, naming the project."
                )

        loc = str(p.get("location", ""))
        label = loc.split("|")[0].strip().lower()
        if label not in PROVENANCE_LABELS:
            v.append(
                f"Project '{name}': location must start with a provenance label "
                f"({', '.join(sorted(PROVENANCE_LABELS))}) followed by ' | ' and the "
                f"tech list. Got {loc!r}."
            )
        # Real projects carry a locked label: it states how the work actually
        # happened, so it is a fact and not a slot to be restyled.
        locked_label = next(
            (lbl for key, lbl in bp.LOCKED_PROJECT_LABELS.items()
             if key.lower() in name.lower()), None
        )
        if locked_label and label != locked_label.lower():
            v.append(
                f"Project '{name}': provenance label is locked to "
                f"{locked_label!r} (this is a real project); got {loc.split('|')[0].strip()!r}. "
                "Never relabel a real project to satisfy the personal-project cap."
            )
        elif label == "personal project":
            # Only synthetic projects count against the cap - a real personal
            # project is allowed to say so.
            seen_personal += 1
        if "|" not in loc:
            v.append(f"Project '{name}': location must be 'Label | Tech1, Tech2, ...'.")
        else:
            techs = [t.strip() for t in loc.split("|", 1)[1].split(",") if t.strip()]
            if len(techs) < cfg.PROJECT_TECH_MIN:
                v.append(
                    f"Project '{name}' lists only {len(techs)} technolog"
                    f"{'y' if len(techs) == 1 else 'ies'} beside it; name at least "
                    f"{cfg.PROJECT_TECH_MIN}. The bullets already demonstrate more than "
                    "this - list what the project actually used so a keyword scan sees it."
                )

        # Numbers are a per-project floor, never a per-bullet requirement: a
        # bullet is sound when it names a real mechanism. But a project with no
        # measured outcome anywhere reads as unevaluated, so a couple of bullets
        # have to carry a figure.
        measured = [h for h in hl if _has_measurement(str(h))]
        if hl and len(measured) < cfg.PROJECT_NUMERIC_BULLETS_MIN:
            v.append(
                f"Project '{name}' has {len(measured)} bullet(s) carrying a measurement; "
                f"at least {cfg.PROJECT_NUMERIC_BULLETS_MIN} must. Add a real figure "
                "(benchmark, load test, evaluation score, before/after) to bullets that "
                "genuinely had one - do NOT bolt numbers onto every bullet, and never "
                "invent one."
            )

        # Dates: locked for real projects, ceiling for synthetics.
        locked = {**bp.CORE_PROJECT_DATES, **bp.LOCKED_REAL_PROJECT_DATES}
        match = next((k for k in locked if k.lower() in name.lower()), None)
        if match:
            want = locked[match]
            for field in ("start_date", "end_date"):
                if str(p.get(field)) != want[field]:
                    v.append(
                        f"Project '{name}': {field} is locked to {want[field]} "
                        f"(real project); got {p.get(field)}."
                    )
        else:
            for field in ("start_date", "end_date"):
                d = _ym(p.get(field, ""))
                if d is None:
                    v.append(f"Project '{name}': {field} must be YYYY-MM; got {p.get(field)!r}.")
                elif d > CEILING:
                    v.append(
                        f"Project '{name}': synthetic {field} {p.get(field)} is after the "
                        f"{cfg.SYNTHETIC_DATE_CEILING} ceiling."
                    )
                elif d < FLOOR:
                    # A graduate project cannot predate graduate school. Anything
                    # earlier also lands inside the full-time Employer B role in India,
                    # where a "Graduate systems project" label contradicts itself.
                    v.append(
                        f"Project '{name}': synthetic {field} {p.get(field)} is before the "
                        f"{cfg.SYNTHETIC_DATE_FLOOR} floor, which is when the M.S. began. "
                        f"Synthetic projects live inside "
                        f"{cfg.SYNTHETIC_DATE_FLOOR}..{cfg.SYNTHETIC_DATE_CEILING}."
                    )
                elif d < FLOOR:
                    # A graduate project cannot predate graduate school, and
                    # anything before the M.S. start also collides with the
                    # full-time Employer B role.
                    v.append(
                        f"Project '{name}': synthetic {field} {p.get(field)} is before the "
                        f"{cfg.SYNTHETIC_DATE_FLOOR} floor, which is when the M.S. began. "
                        f"Move it inside {cfg.SYNTHETIC_DATE_FLOOR}..{cfg.SYNTHETIC_DATE_CEILING}."
                    )

        v += _bullet_violations(hl, f"project '{name}'")

    if seen_personal > 1:
        v.append(
            f"{seen_personal} SYNTHETIC projects are labelled 'Personal project'; use at "
            "most one when graduate/research provenance applies. Relabel a synthetic "
            "project - never a real one, whose label is locked."
        )

    # Spread across the timeline. Projects whose dates are NOT locked are free to
    # move, so they must not all pile into the same months. The old check only
    # fired when every start was byte-identical, which let four projects sharing
    # one Aug-Dec 2024 window through untouched.
    free = [
        p for p in projects
        if not any(k.lower() in str(p.get("name", "")).lower()
                   for k in {**bp.CORE_PROJECT_DATES, **bp.LOCKED_REAL_PROJECT_DATES})
    ]
    starts = [s for s in (_ym(p.get("start_date", "")) for p in free) if s]
    ends = [e for e in (_ym(p.get("end_date", "")) for p in free) if e]

    if len(starts) >= 2 and len(set(starts)) < len(starts):
        dupes = sorted({s for s in starts if starts.count(s) > 1})
        v.append(
            "Projects with movable dates must start in different months; "
            f"{['%04d-%02d' % d for d in dupes]} is reused. Spread them across "
            f"{cfg.SYNTHETIC_DATE_FLOOR}..{cfg.SYNTHETIC_DATE_CEILING}."
        )
    if len(ends) >= 2 and len(set(ends)) < len(ends):
        dupes = sorted({e for e in ends if ends.count(e) > 1})
        v.append(
            "Projects with movable dates must end in different months; "
            f"{['%04d-%02d' % d for d in dupes]} is reused. Stagger the finish dates."
        )
    # Even with distinct months, everything inside one semester still reads as a
    # single burst rather than a timeline. Four projects starting Sep, Oct, Nov
    # and Dec 2024 satisfy "different months" while leaving the whole Example University
    # -> UF span empty. So slice the window into as many equal parts as there are
    # movable projects and require every slice to be used. Core projects are not
    # in `free` at all, so their locked dates are never moved to satisfy this.
    span_lo = _month_index(FLOOR)
    span_hi = _month_index(CEILING) - cfg.PROJECT_MIN_DURATION_MONTHS
    n = len(starts)
    if n >= 2 and span_hi > span_lo:
        edges = [span_lo + round(i * (span_hi - span_lo + 1) / n) for i in range(n + 1)]

        def bucket(index: int) -> int:
            return next((i for i in range(n - 1, -1, -1) if index >= edges[i]), 0)

        used = {bucket(_month_index(s)) for s in starts}
        if len(used) < n:
            empty = [
                f"{_month_label(edges[i])}..{_month_label(edges[i + 1] - 1)}"
                for i in range(n) if i not in used
            ]
            v.append(
                f"Movable-date projects are not spread evenly between the M.S. start "
                f"({cfg.SYNTHETIC_DATE_FLOOR}) and {cfg.SYNTHETIC_DATE_CEILING}: nothing "
                f"starts in {', '.join(empty)}. Move a project into each empty window so "
                "the timeline runs from Example University through UF instead of bunching into "
                "one semester. Do NOT touch the locked core project dates."
            )

    # ── Aligned projects must actually align with THIS job description ──
    # The slot is named "aligned" because that is its job. Left to prose alone
    # the model kept whichever real pool projects were already in the base
    # resume and justified them after the fact - a Netic product build shipped a
    # Java/Spring payments project and a Django job scheduler onto a
    # React/TypeScript/LLM posting, spending two of four aligned slots on work
    # the role never asked about.
    jd_text = _norm(str(job.get("description", "")))

    def _jd_tech_hits(project: dict) -> int:
        loc = str(project.get("location", ""))
        if "|" not in loc:
            return 0
        hits = 0
        for tech in loc.split("|", 1)[1].split(","):
            head = _norm(re.split(r"[(]", tech)[0])
            if len(head) >= 2 and head in jd_text:
                hits += 1
        return hits

    aligned = [
        p for p in projects
        if not any(c.lower() in str(p.get("name", "")).lower() for c in cfg.CORE_PROJECTS)
        and str(p.get("kind", "")).strip().lower() != "core"
    ]
    scores = {str(p.get("name", "?")): _jd_tech_hits(p) for p in aligned}
    # Circuit breaker: if nothing clears the bar, this JD simply does not name
    # technologies in a matchable way (a pure-prose posting), and the check would
    # only produce noise. It fires when the JD is specific enough to judge.
    if scores and max(scores.values()) >= cfg.ALIGNED_JD_TECH_MIN:
        for name, hits in scores.items():
            if hits < cfg.ALIGNED_JD_TECH_MIN:
                v.append(
                    f"Aligned project '{name}' names only {hits} technolog"
                    f"{'y' if hits == 1 else 'ies'} that this job description mentions "
                    f"(needs {cfg.ALIGNED_JD_TECH_MIN}). An aligned slot must align: replace it with a "
                    "project built on THIS posting's stack, or with a real pool project "
                    "that genuinely fits. Do not keep a project just because the base "
                    "resume had it."
                )

    # ── Skills must cover the tech the resume actually demonstrates ─
    # A recruiter filtering on a keyword reads the Skills section first, so a
    # tool that only appears down in a project's tech list reads as absent.
    skills_text = _norm(" ".join(
        f"{r.get('label', '')} {r.get('details', '')}" for r in skills
    ))
    for p in projects:
        loc = str(p.get("location", ""))
        if "|" not in loc:
            continue
        for tech in loc.split("|", 1)[1].split(","):
            tech = tech.strip()
            # Parenthetical detail ("AWS (EC2, Lambda)") is covered by its head.
            head = _norm(re.split(r"[(]", tech)[0])
            if len(head) < 2 or head in skills_text:
                continue
            v.append(
                f"Project '{p.get('name', '?')}' lists {tech!r} in its tech list but no "
                "Skills row mentions it. Add it to the most relevant Skills row - "
                "skills coverage must include everything the projects demonstrate."
            )

    # ── Achievements ────────────────────────────────────────────────
    ach = content.get("achievements") or []
    if len(ach) != 3:
        v.append(f"Supply exactly 3 role-specific achievement bullets; found {len(ach)}.")
    for a in ach:
        text = str(a)
        label = text.split(":")[0].strip().lower()
        if label in bp.BANNED_ACHIEVEMENT_LABELS or label.endswith(" fit"):
            v.append(
                f"Achievement label {label!r} is an employer/role-fit label - banned. "
                "Name the demonstrated capability instead."
            )
        if ":" not in text:
            v.append(f"Achievement {text[:60]!r} must be formatted 'Capability Label: sentence'.")
        if label in ("academic", "sports"):
            v.append("Do not write the Academic/Sports bullets - they are appended verbatim.")
        if len(text.split()) < 8:
            v.append(f"Achievement is a stub ({len(text.split())} words): {text}")
        v += _banned_words(text, "Achievement")

    return v


# Digits that name a mechanism rather than measure an outcome. "p95 latency"
# and "RSA-2048" contain numbers but measure nothing on their own, so they must
# not satisfy the per-project measurement floor.
_MECHANISM_NUMBERS = re.compile(
    r"(?i)\b(?:p50|p95|p99|rsa-?\d+|sha-?\d+|aes-?\d+|az-?900|http/?\d|"
    r"oauth\s*2|ipv[46]|utf-?8|base64|s3|ec2|\d+-fold|\d+-actor|\d+-day|"
    r"\d+-step|\d+-week|\d+-month)\b"
)


def _has_measurement(text: str) -> bool:
    """True when the bullet reports a figure someone actually measured."""
    return bool(re.search(r"\d", _MECHANISM_NUMBERS.sub(" ", str(text))))


def _banned_words(text: str, where: str) -> list[str]:
    low = str(text).lower()
    return [
        f"{where} uses the banned word {phrase!r}: {str(text)[:90]}"
        for phrase in bp.BANNED_PHRASES
        if re.search(rf"\b{re.escape(phrase)}\b", low)
    ]


def _hedges(text: str, where: str) -> list[str]:
    out = []
    for pat in HEDGE_PATTERNS:
        m = pat.search(str(text))
        if m:
            out.append(
                f"{where} contains hedge phrase {m.group(0)!r} - state real work or "
                f"drop the claim: {str(text)[:90]}"
            )
    return out


# Past-tense openers that are really present-tense verbs or adjectives, so the
# "-ed" heuristic must not fire on them.
_TENSE_ALLOWED = {"lead", "need", "speed", "embed", "exceed", "feed", "read"}

# Irregular past tenses the "-ed" heuristic cannot see. "Built" is the common
# one in these bullets. Forms identical in both tenses (cut, set, put, split)
# are deliberately absent - they cannot be judged from the word alone.
_IRREGULAR_PAST = {
    "built": "build", "rebuilt": "rebuild", "led": "lead", "wrote": "write",
    "rewrote": "rewrite", "drove": "drive", "ran": "run", "made": "make",
    "took": "take", "grew": "grow", "brought": "bring", "taught": "teach",
    "kept": "keep", "sent": "send", "spent": "spend", "held": "hold",
    "found": "find", "began": "begin", "chose": "choose", "won": "win",
    "met": "meet", "dealt": "deal", "dug": "dig", "broke": "break",
    "oversaw": "oversee", "sought": "seek", "drew": "draw", "gave": "give",
    "went": "go", "saw": "see", "sped": "speed", "shrank": "shrink",
}


def _profile_end_date(company: str) -> str:
    """Experience dates are owned by the base profile, not by model output."""
    for e in bp.EXPERIENCE:
        if e.get("company") == company:
            return str(e.get("end_date", ""))
    return ""


# Verbs that double their final consonant before "-ing". The general CVC rule
# needs stress information this cannot see, so only the forms that actually
# open these bullets are listed; everything else takes the plain suffix.
_ING_DOUBLED = {
    "run", "cut", "set", "put", "split", "plan", "stop", "ship", "map",
    "trim", "fit", "get", "begin", "win", "drop", "tag", "flag", "log",
}


def _present_participle(base: str) -> str:
    """The "-ing" form of a base verb, for the suggestion text."""
    if base.endswith("ie"):                     # tie -> tying
        return base[:-2] + "ying"
    if base.endswith(("ee", "oe", "ye")):       # see -> seeing
        return base + "ing"
    if base.endswith("e"):                      # profile -> profiling
        return base[:-1] + "ing"
    if base in _ING_DOUBLED:                    # run -> running
        return base + base[-1] + "ing"
    return base + "ing"


def _tense_violations(highlights: list, end_date, where: str) -> list[str]:
    """A role still held reads in present continuous; a finished one in past.

    An ongoing role is work in progress, not a finished record and not a
    standing job description, so its bullets open with "-ing": "Profiling
    healthcare quality datasets...". Present simple ("Profile...") is flagged
    alongside past tense ("Profiled...") - both misstate where the work
    stands.

    Only the opening verb is checked. Later clauses legitimately mix tense - a
    result already banked stays past ("reducing p50 from 4.2 to 2.6 days") even
    inside a present-continuous bullet - so flagging those would be noise.
    """
    if str(end_date).strip().lower() != "present":
        return []
    v: list[str] = []
    for i, h in enumerate(highlights, 1):
        first = str(h).lstrip("*_ ").split(" ", 1)[0].strip("*_,.;:").lower()
        if not first or first.endswith("ing"):
            continue
        if first in _IRREGULAR_PAST:
            base, tense = _IRREGULAR_PAST[first], "past tense"
        elif first.endswith("ed") and first not in _TENSE_ALLOWED:
            base = first[:-3] + "y" if first.endswith("ied") else first[:-2]
            tense = "past tense"
        else:
            base, tense = first, "present simple tense"
        suggestion = _present_participle(base)
        v.append(
            f"{where} bullet {i} opens in {tense} ({first!r}) but the role is "
            f"ongoing (end date 'present'). Use present continuous: "
            f"{suggestion.capitalize()}..."
        )
    return v


def _bullet_violations(highlights: list, where: str) -> list[str]:
    v: list[str] = []
    for i, h in enumerate(highlights, 1):
        text = str(h)
        label = f"{where} bullet {i}"
        v += _banned_words(text, label)
        v += _hedges(text, label)
        if _soft_re().search(text):
            v.append(
                f"{label} reads as soft/documentation/collab filler. Rewrite it "
                f"with a mechanism + change + measurement: {text[:110]}"
            )
        elif not _tech_re().search(text):
            # Same bar check_technically_sound.py applies after rendering.
            # Catching it here means the repair loop can fix it instead of the
            # build shipping with an outstanding gate.
            # Deliberately does NOT prescribe a vocabulary. Naming infra terms
            # here ("percentiles, index/cache, queue, CI gate") pushed privacy
            # and product projects into borrowing backend words they had no
            # honest reason to use. Any real technical concept counts - a DP
            # mechanism, an evaluation method, a concurrency guarantee, a
            # rendering or state-management technique.
            v.append(
                f"{label} carries no concrete technical signal. Name the actual "
                f"technique, algorithm, protocol, data structure or failure mode this "
                f"work involved - whatever is true for THIS project's domain, not "
                f"borrowed infrastructure vocabulary: {text[:110]}"
            )
        if len(text.split()) < 8:
            v.append(f"{label} is a stub ({len(text.split())} words): {text}")
        # No upper word limit here on purpose. Whether a long bullet is a dump
        # or a genuinely dense mechanism depends on whether the detail is
        # load-bearing, which a word count cannot see. Length is guided in the
        # prompt instead. The stub floor stays: an eight-word bullet is empty
        # under any reading, which is what makes it safe to check with a number.
    return v


def run_soundness_checker(yaml_path: Path) -> tuple[bool, str]:
    """Run the workspace's own check_technically_sound.py. Zero hits required."""
    proc = subprocess.run(
        [sys.executable, str(cfg.SOUNDNESS_CHECKER), str(yaml_path)],
        cwd=str(cfg.WORKSPACE), capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )
    out = f"{proc.stdout}\n{proc.stderr}".strip()
    return proc.returncode == 0, out


def sort_projects(yaml_path: Path) -> bool:
    """Sort one resume's projects newest-first - mandatory before every render.

    Reuses sort_projects_by_date.py's own `reorder_file` rather than running the
    script, because the script globs every Candidate*.yaml in the workspace and
    would rewrite unrelated hand-built resumes as a side effect of a Lumen run.

    Returns True if the file was reordered.
    """
    import importlib.util

    spec = importlib.util.spec_from_file_location("_project_sorter", cfg.PROJECT_SORTER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return bool(module.reorder_file(yaml_path))


def parse_soundness_output(output: str) -> list[str]:
    """Turn checker output lines into repair instructions for the model."""
    issues = []
    for line in output.splitlines():
        if "SOFT [" in line or "WEAK_TECH [" in line:
            kind = "soft/documentation filler" if "SOFT [" in line else "no concrete technical signal"
            body = line.split("]", 1)[-1].strip()
            issues.append(
                f"check_technically_sound.py flagged a bullet for {kind}; rewrite it with a "
                f"named mechanism and a measurement: {body[:130]}"
            )
    return issues
