"""Reuse the resumes already in this workspace.

There are hundreds of hand-tuned role resumes here. Generating every new one
from scratch throws that away and re-derives wording that was already refined by
hand. This module indexes them so a new build can either:

  * cite them as REFERENCE material in the prompt (what wording has worked for
    adjacent roles), or
  * start from the closest one as a BASE and edit it toward the new JD, which
    reuses proven bullets and keeps the portfolio coherent.

Every resume in the workspace is a valid source: the role YAMLs in `resumes/`,
the legacy ones at the workspace root, and the base `Candidate_Name_CV`.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml

from . import base_profile as bp
from . import config as cfg

# Words too common across every resume to carry signal.
STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "into", "over", "under",
    "using", "used", "use", "a", "an", "of", "to", "in", "on", "at", "by", "as",
    "is", "are", "was", "were", "be", "been", "it", "its", "or", "but", "not",
    "we", "our", "you", "your", "they", "their", "will", "can", "may", "must",
    "have", "has", "had", "do", "does", "did", "so", "if", "then", "than",
    "engineer", "engineering", "software", "experience", "work", "working",
    "team", "teams", "role", "job", "company", "new", "grad", "years", "year",
    "about", "across", "per", "via", "more", "most", "also", "including",
    "candidate", "candidate", "name", "cv", "resume",
}

TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9+#.\-]{1,}")


def tokens(text: str) -> list[str]:
    out = []
    for raw in TOKEN.findall(str(text or "").lower()):
        word = raw.strip(".-")
        if len(word) > 2 and word not in STOPWORDS:
            out.append(word)
    return out


@dataclass
class ResumeRecord:
    path: Path
    slug: str
    company: str
    role: str
    jd_text: str
    content: dict
    terms: Counter = field(default_factory=Counter)

    @property
    def label(self) -> str:
        return f"{self.company} - {self.role}" if self.company else self.path.stem


# ── parsing ─────────────────────────────────────────────────────────
def _jd_header(text: str) -> str:
    """The JD comment block above `cv:`, stripped of the leading '# '."""
    head = text.split("\ncv:", 1)[0]
    lines = [re.sub(r"^#\s?", "", ln) for ln in head.splitlines() if ln.startswith("#")]
    return "\n".join(lines).strip()


def parse_resume(path: Path) -> ResumeRecord | None:
    """Read one workspace resume YAML into a content dict the emitter can use."""
    try:
        text = path.read_text(encoding="utf-8")
        doc = yaml.safe_load(text)
    except Exception:
        return None
    if not isinstance(doc, dict) or "cv" not in doc:
        return None

    sections = (doc.get("cv") or {}).get("sections") or {}
    if not sections:
        return None

    def section(*names):
        for name in names:
            for key in sections:
                if str(key).strip().lower() == name:
                    return sections[key]
        return None

    summary = section("summary")
    if isinstance(summary, list) and summary:
        summary = str(summary[0])
    else:
        summary = ""

    skills = []
    for row in section("skills") or []:
        if isinstance(row, dict) and row.get("label"):
            skills.append({"label": str(row["label"]),
                           "details": str(row.get("details", ""))})

    experience = []
    for entry in section("professional experience", "experience") or []:
        if not isinstance(entry, dict) or not entry.get("company"):
            continue
        experience.append({
            "company": str(entry["company"]),
            "position": str(entry.get("position", "")),
            "highlights": [str(h) for h in entry.get("highlights") or []],
        })

    projects = []
    for entry in section("projects") or []:
        if not isinstance(entry, dict) or not entry.get("name"):
            continue
        projects.append({
            "name": str(entry["name"]),
            "start_date": str(entry.get("start_date", "")),
            "end_date": str(entry.get("end_date", "")),
            "location": str(entry.get("location", "")),
            "highlights": [str(h) for h in entry.get("highlights") or []],
        })

    achievements = []
    for entry in section("achievements") or []:
        bullet = entry.get("bullet") if isinstance(entry, dict) else entry
        bullet = str(bullet or "")
        # The Academic/Sports pair is appended by the emitter, never carried.
        if bullet and bullet not in bp.ACHIEVEMENTS_VERBATIM:
            achievements.append(bullet)

    if not projects and not experience:
        return None

    stem = path.stem
    trimmed = re.sub(r"^Candidate_Name_|_CV$", "", stem)
    parts = trimmed.split("_", 1)
    company = parts[0] if parts else stem
    role = parts[1].replace("_", " ") if len(parts) > 1 else ""

    jd_text = _jd_header(text)
    record = ResumeRecord(
        path=path, slug=stem, company=company, role=role,
        jd_text=jd_text, content={
            "summary": summary, "skills": skills, "experience": experience,
            "projects": projects, "achievements": achievements,
            "education_highlights": {},
        },
    )

    # What this resume is "about": the JD it targeted plus its own keywords.
    blob = " ".join([
        jd_text, summary, role,
        " ".join(f"{s['label']} {s['details']}" for s in skills),
        " ".join(f"{p['name']} {p['location']}" for p in projects),
        " ".join(e["position"] for e in experience),
    ])
    record.terms = Counter(tokens(blob))
    return record


# ── index ───────────────────────────────────────────────────────────
def resume_paths() -> list[Path]:
    """Every candidate resume YAML in the workspace, newest first."""
    seen: set[Path] = set()
    paths: list[Path] = []
    for pattern in ("resumes/Candidate*.yaml", "Candidate*.yaml", "K_Candidate*.yaml"):
        for path in cfg.WORKSPACE.glob(pattern):
            if path in seen or "BATTULA" in path.name:
                continue
            seen.add(path)
            paths.append(path)
    return sorted(paths, key=lambda p: p.stat().st_mtime, reverse=True)


# path -> (mtime, parsed record). Survives across index() calls, so a resume is
# parsed once and re-parsed only if it actually changes on disk.
_PARSE_CACHE: dict[Path, tuple[int, "ResumeRecord | None"]] = {}


def index() -> list[ResumeRecord]:
    """All parseable workspace resumes, parsing only what changed since last call.

    THIS USED TO RE-PARSE EVERY RESUME ON EVERY CALL, and it is called once per
    build to choose a retarget base. The old form cached the whole list under a
    signature built from the 400 newest filenames and mtimes:

        signature = tuple((p.name, int(p.stat().st_mtime))
                          for p in resume_paths()[:400])
        return _index_cached(signature)      # @lru_cache(maxsize=1)

    resume_paths() sorts NEWEST FIRST, so every resume a batch finished writing
    reordered that list, changed the signature, and evicted the single cache
    entry - the batch invalidated its own cache with each resume it produced.
    Measured at 1,695 resumes: cold 82.6s, "warm" 86.3s. The cache never hit
    once, and the cost grew linearly with the corpus, which is why throughput
    drifted from 51s per resume to 134s as the portfolio filled up.

    Keying by path means an unchanged resume is never re-read, so the steady
    state is a stat() per file rather than a YAML parse per file.
    """
    records: list[ResumeRecord] = []
    live: set[Path] = set()
    for path in resume_paths():
        live.add(path)
        try:
            mtime = int(path.stat().st_mtime)
        except OSError:
            continue                     # vanished mid-scan; skip this round
        cached = _PARSE_CACHE.get(path)
        if cached is None or cached[0] != mtime:
            cached = (mtime, parse_resume(path))
            _PARSE_CACHE[path] = cached
        if cached[1]:
            records.append(cached[1])

    # Drop entries for deleted files so the cache cannot grow without bound.
    for stale in set(_PARSE_CACHE) - live:
        _PARSE_CACHE.pop(stale, None)
    return records


def _idf(records: list[ResumeRecord]) -> dict[str, float]:
    total = max(len(records), 1)
    doc_freq: Counter = Counter()
    for record in records:
        doc_freq.update(set(record.terms))
    return {term: math.log(total / (1 + freq)) + 1.0 for term, freq in doc_freq.items()}


def find_similar(job: dict, top_n: int = 4,
                 records: list[ResumeRecord] | None = None) -> list[tuple[ResumeRecord, float]]:
    """Rank workspace resumes by how well they match this job description.

    Scored with IDF-weighted term overlap, so terms that appear on every resume
    (Python, REST) count for little and distinguishing ones (Triton, Airflow,
    federated) dominate.
    """
    records = records if records is not None else index()
    if not records:
        return []

    idf = _idf(records)
    query = Counter(tokens(
        f"{job.get('title', '')} {job.get('title', '')} "
        f"{job.get('company', '')} {job.get('description', '')}"
    ))
    if not query:
        return []

    scored = []
    for record in records:
        overlap = set(query) & set(record.terms)
        if not overlap:
            continue
        score = sum(idf.get(t, 1.0) * math.log(1 + query[t]) for t in overlap)
        # Normalise so long resumes do not win purely on breadth.
        score /= math.sqrt(sum(record.terms.values()) or 1)
        scored.append((record, round(score, 4)))

    scored.sort(key=lambda pair: pair[1], reverse=True)
    return scored[:top_n]


# ── prompt material ─────────────────────────────────────────────────
def reference_block(job: dict, top_n: int = 3, bullets_per_project: int = 2) -> str:
    """Markdown showing how adjacent roles were handled, for the tailor prompt."""
    matches = find_similar(job, top_n)
    if not matches:
        return ""

    out = [
        "════════════════════════════════",
        "PAST RESUMES FOR ADJACENT ROLES (reference only)",
        "════════════════════════════════",
        "These are real resumes already shipped from this workspace for similar",
        "postings. Reuse wording, project choices and framing that fit this JD -",
        "that keeps the portfolio coherent and the bullets interview-tested. Do",
        "NOT copy a project that does not fit this posting, and never copy a",
        "project whose dates would break the rules.",
        "",
    ]
    for record, score in matches:
        out.append(f"--- {record.label}  (similarity {score}) ---")
        if record.content["summary"]:
            out.append(f"Summary: {record.content['summary'][:400]}")
        skills = ", ".join(s["label"] for s in record.content["skills"])
        if skills:
            out.append(f"Skills rows: {skills}")
        for project in record.content["projects"]:
            dates = f"{project['start_date']} -> {project['end_date']}"
            out.append(f"  * {project['name']}  [{dates}]  {project['location']}")
            for bullet in project["highlights"][:bullets_per_project]:
                out.append(f"      - {bullet[:260]}")
        out.append("")
    return "\n".join(out)


def load_base_content(identifier: str) -> tuple[dict, ResumeRecord]:
    """Load one workspace resume as a starting-point content object.

    `identifier` may be a full path, a file stem, or a slug fragment.
    """
    candidate = Path(identifier)
    if candidate.is_file():
        record = parse_resume(candidate)
        if record:
            return record.content, record
        raise ValueError(f"{identifier} is not a readable resume YAML")

    wanted = re.sub(r"[^a-z0-9]", "", identifier.lower())
    for record in index():
        if wanted and wanted in re.sub(r"[^a-z0-9]", "", record.slug.lower()):
            return record.content, record
    raise ValueError(f"No workspace resume matches {identifier!r}")


def auto_base(job: dict, min_score: float = 0.0) -> tuple[dict, ResumeRecord] | None:
    """The closest existing resume to this job, if there is a usable one."""
    matches = find_similar(job, top_n=1)
    if not matches:
        return None
    record, score = matches[0]
    if score < min_score:
        return None
    return record.content, record
