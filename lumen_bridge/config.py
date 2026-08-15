"""Paths, thresholds and locked design values for the Candidate resume rules."""
from __future__ import annotations

import os
from pathlib import Path

# ── Workspace layout ────────────────────────────────────────────────
WORKSPACE = Path(__file__).resolve().parent.parent
BRIDGE_DIR = WORKSPACE / "lumen_bridge"
RESUMES_DIR = WORKSPACE / "resumes"                       # role YAML sources
PDF_DIR = WORKSPACE / "rendercv_output" / "resumes"       # rendered PDFs
BASE_CV = WORKSPACE / "Candidate_Name_CV.yaml"   # base resume
PROJECT_POOL = BRIDGE_DIR / "base" / "PROJECT_POOL.md"
AGENTS_MD = WORKSPACE / "AGENTS.md"
ROLE_RULES_MD = WORKSPACE / ".cursor" / "rules" / "role-resumes.mdc"

SOUNDNESS_CHECKER = WORKSPACE / "check_technically_sound.py"
PROJECT_SORTER = WORKSPACE / "sort_projects_by_date.py"

DB_PATH = BRIDGE_DIR / "state" / "lumen_resumes.db"
WORK_DIR = BRIDGE_DIR / "state" / "work"        # scratch renders, LLM payloads

for _d in (DB_PATH.parent, WORK_DIR, RESUMES_DIR, PDF_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# ── Naming ──────────────────────────────────────────────────────────
YAML_NAME = "Candidate_Name_{slug}_CV.yaml"
PDF_NAME = "Candidate_Name_{slug}_CV.pdf"

# ── Quality gates (AGENTS.md) ───────────────────────────────────────
# A page that is merely "well filled" is fine; it does not need to hug 98%.
# Widening this from the old 95-99 window also cuts render time - most of a
# build's cost is the layout search retrying candidates that miss a narrow
# window, and a wider window is satisfied by far more (font, ratio) pairs.
PAGE1_FILL_MIN = 90.0     # strictly greater than
PAGE1_FILL_MAX = 99.0     # inclusive (allows +1% for PDF measurement precision)
MAX_PAGES = 2
# Page 1 alone cannot tell an over-tightened layout from a right-sized one:
# page 1 is full either way, because the slack all falls to the bottom of the
# last page. A final page below this is reported so a resume that was squeezed
# harder than its content needed is visible rather than silent.
LAST_PAGE_FILL_MIN = 92.0
# Matching is a two-stage process, so it has two sets of thresholds.
#
# Stage 1, the first build: the model is working from the JD alone and lands
# around 80-85%. Chasing 90+ here burns rounds rewriting projects it already got
# right - which is how a build could actually score *lower* after "closing gaps".
# BUILD_* are the thresholds for this stage.
#
# Stage 2, after the senior recruiter assessment: a human-quality review names
# the specific weaknesses, and applying it is what carries the resume past 90.
# MATCH_* are the thresholds for the shipped article.
BUILD_FLOOR = 80.0        # a first build below this is not worth reviewing
BUILD_TARGET = 85.0       # preferred landing zone before the assessment
MATCH_FLOOR = 90.0        # shippable only at or above this, post-assessment
MATCH_TARGET = 95.0       # aim (memory: target ~95%)
# LLM repair passes per generation.
#
# Four, until round 4 was measured across 658 build sequences: it ran 153 times
# (11% of every repair round spent) and cleared a resume's violations ZERO
# times. It reduced the count in 32% of those runs, so it was doing something -
# but never enough to finish, and a resume with one outstanding violation ships
# the same as one with two. The round was buying a smaller remainder, not a
# clean result.
#
# Three also fits what the first build is FOR. It is judged against BUILD_TARGET
# (85), not MATCH_TARGET (95) - the recruiter assessment is what carries a
# resume to 95, and a build that cannot satisfy the rulebook in three passes is
# one for the assessment to fix, not a fourth identical pass.
MAX_REPAIR_ROUNDS = 3

# Gap-closing rounds during a build, measured against BUILD_FLOOR/BUILD_TARGET.
# Consecutive non-improving gap-closing rounds before giving up. Each
# round costs a full layout search, and a job whose gaps are a real
# seniority mismatch will never beat its own first build.
STUCK_ROUNDS = 2

# Three is a ceiling, not a budget to spend: STUCK_ROUNDS stops a plateau after
# two, and a build at or above BUILD_FLOOR leaves after round 1 for the
# assessment to finish.
#
# Builds used to crawl upward over many rounds (46 -> 67 -> 75, still climbing
# when the budget ran out) because gaps_as_instructions withheld every `partial`
# verdict - the round was handed three peripheral items while the real 25-point
# gap went unmentioned. Now that round 1 receives the whole gap, a build that
# cannot land in two or three rounds is not short of rounds; it is short of
# honest evidence, and more rounds only burn rate limit.
MATCH_ROUNDS = 3

# Below this, a build is not merely imperfect - the targeting went wrong - and
# it earns extra rounds to climb out. Above it, a resume in the 70s is left
# alone: it is close enough to review by hand, and grinding it upward costs a
# full layout search per round for a point or two. Set deliberately at 70 and
# not at BUILD_FLOOR (80) so the 70-79 band is treated as finished.
RESCUE_SCORE = 70.0
RESCUE_ROUNDS = 3

# ── Overflow recovery, in strict order ──────────────────────────────
# Two pages is a hard cap, but content is never thinned casually to meet it.
# When a build genuinely will not fit:
#   1. spacing compression        (the COMPRESSION_LEVELS ladder, no content lost)
#   2. MERGE points               (fold two bullets into one, keeping both meanings)
#   3. REMOVE the weakest point   (last resort only, and reported as outstanding)
# Step 2 lands a project at the normal 5-bullet floor, so it stays inside the
# rulebook. Step 3 is the only path that goes below it, and never past
# ABSOLUTE_BULLET_FLOOR.
# Merge rounds raised 2 -> 4 -> 6. When the ladder runs out the build FAILS and
# produces NO RESUME AT ALL, which is a far worse outcome than one more lossless
# merge. Four rounds rescued OpenAI, Meta and Lightfield but still lost Tapestry,
# two Google roles and ServiceNow - about 3% of a 139-build run, and the densest
# postings are not the ones to give up on.
#
# Merging folds two bullets into one keeping both meanings, so extra passes cost
# WORDS, never facts. Trim stays at 2: that step does remove a point, and its
# scarcity is the whole reason it is a last resort.
# Merge rounds went 2 -> 4 -> 6 chasing failures, and 6 was treating the
# symptom: each round is a model call PLUS a full layout search, so the ladder
# was the dominant cost of a build and it ran on most of them.
#
# The real fix is upstream - weighting project depth by relevance
# (DEEP_PROJECT_COUNT) removes roughly six lines before layout ever runs, which
# is most of what the merges were recovering. With less to claw back, 3 rounds
# is enough, and prune now backs up the tail case that 6 was there for.
# Below this many characters a posting carries no requirements to score against,
# so scoring it is guaranteed to return nothing. Set at 400 because the stored
# corpus has only 7 postings below it and 3 below 200 - it catches the genuinely
# empty ones without touching a terse but real spec.
MIN_SCOREABLE_DESCRIPTION = 400

OVERFLOW_MERGE_ROUNDS = 3
OVERFLOW_TRIM_ROUNDS = 2

# 4. PRUNE the least JD-relevant projects - the last rung before the build fails
#    outright and produces no resume at all.
#
# Trim removes ONE bullet from anywhere in the document per pass. By the time
# six merges and two trims have run, the remaining overflow is more than one
# line and trim is too small an instrument: both build_v12 failures walked the
# entire ladder and were still over.
#
# Prune concentrates the loss instead of spreading it. It takes the one or two
# projects FURTHEST from this job description and removes a point or two from
# them, so what is lost is what this employer was least likely to read. It does
# NOT shrink a project wholesale and never drops one: the floor is still
# ABSOLUTE_BULLET_FLOOR, exactly as for trim.
# Raised 2 -> 3 rather than restoring merge rounds. Measured on build_v13: one
# build in 23 exhausted 3 merges, 2 trims and 2 prunes and still failed, so the
# tail needed one more rung somewhere.
#
# Worth being clear about the trade this makes. Merging is LOSSLESS - it folds
# two bullets into one keeping both facts - while prune removes points. Adding
# a prune round instead of a merge round buys the same rescue more cheaply in
# time and tokens, and pays for it in content: three rounds can remove up to six
# points, all from the projects furthest from the posting.
#
# That is an acceptable trade only because of what prune protects. It never
# touches the two most JD-relevant projects, never drops a project, never goes
# below ABSOLUTE_BULLET_FLOOR, and keyword survival still gates every removal -
# so what is lost is depth on work this employer was least likely to read, never
# a keyword and never a project.
OVERFLOW_PRUNE_ROUNDS = 3
ABSOLUTE_BULLET_FLOOR = 4

# Each rendercv render is a 2-4s subprocess, and the layout search can run up to
# MAX_LAYOUT_ATTEMPTS of them - the dominant cost of a build, far above the LLM
# calls. Renders are independent and already isolated in their own temp folders,
# so they are run in parallel batches. Candidate priority order is preserved:
# a batch returns its earliest compliant layout, exactly as the serial search did.
# The old ceiling of 6 predated this machine and left most of a 22-core box
# idle during the slowest step of every build. Renders are independent
# subprocesses in separate temp folders, so the only real limit is cores.
LAYOUT_WORKERS = max(2, min(12, (os.cpu_count() or 4) // 2))

# How many resumes a batch builds at once. Most of a build is spent waiting on
# model calls, so overlapping builds reclaims that idle time; the render bursts
# are what has to be kept from oversubscribing the box, which is why
# generate_batch divides the core budget by the batch width while it runs.
#
# The ceiling is the Azure deployment's token budget, not cores. Measured: a
# build spends ~117k tokens over ~7.7 min, so each concurrent build draws about
# 15.2k tokens/min against a 250k TPM limit (headers: x-ratelimit-limit-tokens).
#
#   width 5  ->  76k/min (30%)  - ran clean
#   width 12 -> 182k/min (73%)  - here, leaves room for bursts
#   width 22 -> 334k/min (134%) - every build died on 429
#
# 22 was tried and lost all nine builds in flight to rate limiting. Raise this
# only alongside a measured drop in tokens per resume, or a quota increase.
#
# Sized against CORES as well as tokens. The token ceiling above says 12 is
# safe; the CPU accounting says it is not. Every batch build takes at least 2
# render workers - render_budget.workers_per_build has a floor of 2, because one
# worker serialises the layout search - so twelve builds claim 24 render
# subprocesses on a 22-core box before an interactive build asks for anything.
# Measured mid-batch with one interactive build running: 29 subprocesses in use,
# CPU at 88%, and the interactive build crawling because the cores it was
# allotted were already spoken for.
#
# So the width leaves room for the interactive build the pause exists to
# protect: cores minus a reserve, divided by the per-build floor.
INTERACTIVE_RESERVE_CORES = 4
BATCH_WORKERS = max(
    1, min(12, ((os.cpu_count() or 4) - INTERACTIVE_RESERVE_CORES) // 2)
)

PROJECT_COUNT = 6
# Healthonyx and Causica are the standing core - they are on every resume.
CORE_PROJECTS = ("Healthonyx", "Causica")
# A third project may be promoted to core when the ROLE genuinely aligns with it
# (a payments JD and AuroraPay, a privacy JD and FedPrivacyLab). Promotion only
# changes billing - a promoted project is one of the 6 and takes an aligned slot
# with it, so the shape becomes 3 core + 3 aligned. It is never a 7th project.
THIRD_CORE_ELIGIBLE = (
    "FedPrivacyLab", "Private Pulse", "Reddit Clone",
    "Cloud Job Scheduler", "AuroraPay",
)
MAX_CORE_PROJECTS = 3
# Numbers prove a claim was measured, but a bullet is technically sound when it
# names a real mechanism - soundness is not the same thing as a metric. So the
# rule is a FLOOR per project, never a per-bullet requirement: enough measured
# bullets that the project is evidently real, and the rest free to carry
# architecture, failure modes and method instead of bolted-on numbers.
PROJECT_NUMERIC_BULLETS_MIN = 2
# The tech list beside a project is what a keyword scan reads. Listing 3 tools
# for a project whose bullets name a dozen makes the resume look thinner than
# it is, and it starves the Skills-coverage rule that feeds off this list.
PROJECT_TECH_MIN = 5
# An ALIGNED slot exists to align. A real pool project may fill one, but only
# when it genuinely shares this JD's stack - keeping a Java/Spring payments
# project on a React/TypeScript product posting spends a slot proving depth the
# role never asked about. So each aligned project must name at least this many
# technologies that the job description itself names. Below that, the model must
# compose a project on the JD's own stack instead.
ALIGNED_JD_TECH_MIN = 2

# ── Keyword density ─────────────────────────────────────────────────
# No constants, on purpose. Density and repetition are judgement calls the
# model makes in context; the rule lives in prompts.py under "KEYWORD DENSITY".
# Thresholds were tried here and deleted - they fought good bullets, because a
# number cannot see whether a repeated term is true or whether a long line is
# load-bearing.

# ── Reusing the resumes already in this workspace ───────────────────
# There are hundreds of hand-tuned role resumes here. Citing the closest ones in
# the prompt keeps wording consistent with what has already been shipped, and
# starting from the closest one ("retarget") reuses interview-tested bullets
# instead of re-deriving them.
USE_REFERENCE_RESUMES = True
REFERENCE_COUNT = 3
# "auto"  - retarget the closest existing resume when it is close enough
# "off"   - always write fresh content from the rulebook and project pool
# <slug>  - always start from that specific workspace resume
BASE_RESUME_MODE = "auto"
# Similarity below this means nothing in the workspace is close enough to be a
# useful starting point, so a fresh build is better than retargeting a bad fit.
BASE_SIMILARITY_FLOOR = 1.0
# Project depth, weighted by relevance rather than flat.
#
# The house standard was 6 bullets on EVERY project. That made the document
# reliably 1-2 lines too long, and the overflow ladder then spent up to 8 model
# calls and 8 full layout searches per build clawing the space back - the single
# largest avoidable cost in a build, paid on the majority of them.
#
# Fixing the input beats fixing the recovery. The purpose of a resume here is to
# match this job description and carry its keywords; the 6th bullet on the LEAST
# relevant project serves neither. So the two projects closest to the posting
# keep 6, and the rest target 5. Same keywords, same projects, roughly six fewer
# lines - which is most of the overflow, removed before it happens.
PROJECT_BULLET_TARGET = 6
# How many projects earn the full 6. The rest target DEEP_PROJECT_FALLBACK.
DEEP_PROJECT_COUNT = 2
DEEP_PROJECT_FALLBACK = 5
# Skills row bounds. Lived only inside validators._skill_violations, so the
# repair prompt could not quote the limit it was about to make the model break.
SKILLS_ROWS = (4, 8)
CORE_BULLETS = (5, 6)
ALIGNED_BULLETS = (5, 6)
EXPERIENCE_BULLETS = (4, 5)
# Synthetic project dates live inside a window, not just under a ceiling. The
# floor is when the M.S. actually began (Example University, Aug 2024): a graduate
# project cannot predate graduate school, and anything earlier lands inside the
# full-time Employer B role in India, where a "Graduate systems project" is a
# contradiction the reader will notice. Only synthetics are bounded - real pool
# projects carry locked dates and are exempt, so a genuine undergrad project can
# still be added to the pool with its true dates.
SYNTHETIC_DATE_FLOOR = "2024-08"
SYNTHETIC_DATE_CEILING = "2026-01"
# The shortest a project may plausibly have run. Used to bound how late a
# synthetic may START: it still has to finish under the ceiling.
PROJECT_MIN_DURATION_MONTHS = 3

# ── Locked design (AGENTS.md "Default visual baseline" + full black) ─
PT_PER_CM = 28.3465
PAGE_HEIGHT_PT = 792.0

DESIGN_FIXED = {
    "theme": "engineeringclassic",
    "page": {
        "size": "us-letter",
        "top_margin": "0.90cm",
        "bottom_margin": "0.90cm",
        "left_margin": "0.86cm",
        "right_margin": "0.86cm",
        "show_last_updated_date": False,
    },
    "colors": {
        "text": "rgb(0, 0, 0)",
        "name": "rgb(0, 0, 0)",
        "connections": "rgb(0, 0, 0)",
        "section_titles": "rgb(0, 0, 0)",
        "links": "rgb(0, 0, 0)",
        "last_updated_date_and_page_numbering": "rgb(128, 128, 128)",
    },
    "header": {
        "alignment": "center",
        "name_font_family": "New Computer Modern",
        "name_font_size": "13pt",
        "name_bold": True,
        "connections_font_family": "New Computer Modern",
        "use_icons_for_connections": False,
        "use_urls_as_placeholders_for_connections": False,
        "separator_between_connections": "|",
        "horizontal_space_between_connections": "0.31cm",
        "vertical_space_between_name_and_connections": "0.18cm",
        "vertical_space_between_connections_and_first_section": "0.26cm",
    },
    "section_titles": {
        "type": "with-full-line",
        "font_family": "New Computer Modern",
        "font_size": "0.95em",
        "bold": True,
        "line_thickness": "0.5pt",
        # one value, applied to every section -> equal title gaps by construction
        "vertical_space_above": "0.20cm",
        "vertical_space_below": "0.12cm",
    },
    "links": {"underline": False, "use_external_link_icon": False},
    "entries": {
        "date_and_location_width": "4.15cm",
        "left_and_right_margin": "0cm",
        "horizontal_space_between_columns": "0.08cm",
        "allow_page_break_in_entries": True,
        "short_second_row": False,
    },
    "highlights": {
        "bullet": "•",
        "left_margin": "0.28cm",
        "top_margin": "0.165cm",
        "horizontal_space_between_bullet_and_highlight": "0.45em",
        "summary_left_margin": "0cm",
    },
    "text": {
        "font_family": "New Computer Modern",
        "alignment": "justified",
        "date_and_location_column_alignment": "right",
    },
}

# Spacing hierarchy knobs the autofitter is allowed to move.
# wrapped-line gap = leading * font_size      (leading per compression level)
# bullet gap       = BULLET_RATIO * wrapped-line gap   (rule: 15-25% larger)
# entry gap        = entry_ratio * bullet gap          (rule: larger than bullet)
# LEADING_EM is the house default; COMPRESSION_LEVELS[0] mirrors it.
LEADING_EM = 0.530
BULLET_RATIO = 1.20                     # mid of the mandated 1.15-1.25 window
FONT_GRID = [round(7.80 + 0.05 * i, 2) for i in range(13)]   # 7.80 .. 8.40
# Upper bound keeps entry spacing near house style: the shipped resumes sit at
# an entry:bullet ratio of about 1.44-1.47, so 1.80 is the loosest layout worth
# shipping. Anything denser than that window can reach is reported, not hidden.
ENTRY_RATIO_GRID = [round(1.30 + 0.05 * i, 2) for i in range(11)]  # 1.30 .. 1.80

# ── Overflow handling ───────────────────────────────────────────────
# Two pages is a hard cap. When a resume genuinely carries more content than
# fits, AGENTS.md says to reclaim space in this order - margins, then header
# spacing, then font size - before cutting anything. Each level below is one
# rung of that ladder. Level 0 is the house default and is what almost every
# resume ships at; the tighter levels are only tried when the level above
# cannot reach two pages, and the level actually used is always reported.
#
# The spacing hierarchy is preserved at every level: the bullet gap stays
# BULLET_RATIO x the wrapped-line gap, and the entry gap stays above it.
COMPRESSION_LEVELS = [
    {
        "label": "house default",
        "top_margin": "0.90cm", "bottom_margin": "0.90cm",
        "left_margin": "0.86cm", "right_margin": "0.86cm",
        "name_to_connections": "0.18cm", "connections_to_first_section": "0.26cm",
        "section_space_above": "0.20cm", "section_space_below": "0.12cm",
        "highlights_top_margin": "0.165cm",
        "leading_em": 0.530,
        "font_floor": 7.80,
    },
    {
        "label": "margins reclaimed",
        "top_margin": "0.78cm", "bottom_margin": "0.78cm",
        "left_margin": "0.80cm", "right_margin": "0.80cm",
        "name_to_connections": "0.16cm", "connections_to_first_section": "0.22cm",
        "section_space_above": "0.18cm", "section_space_below": "0.10cm",
        "highlights_top_margin": "0.150cm",
        "leading_em": 0.530,
        "font_floor": 7.80,
    },
    {
        "label": "margins + header reclaimed",
        "top_margin": "0.70cm", "bottom_margin": "0.70cm",
        "left_margin": "0.75cm", "right_margin": "0.75cm",
        "name_to_connections": "0.14cm", "connections_to_first_section": "0.18cm",
        "section_space_above": "0.16cm", "section_space_below": "0.09cm",
        "highlights_top_margin": "0.140cm",
        "leading_em": 0.520,
        "font_floor": 7.50,
    },
    {
        "label": "maximum compression",
        "top_margin": "0.65cm", "bottom_margin": "0.65cm",
        "left_margin": "0.70cm", "right_margin": "0.70cm",
        "name_to_connections": "0.12cm", "connections_to_first_section": "0.16cm",
        "section_space_above": "0.14cm", "section_space_below": "0.08cm",
        "highlights_top_margin": "0.130cm",
        "leading_em": 0.510,
        "font_floor": 7.20,
    },
]


def font_grid_for(level: int) -> list[float]:
    """Font sizes available at a compression level, largest-first floor applied."""
    floor = COMPRESSION_LEVELS[level]["font_floor"]
    grid = [f for f in FONT_GRID if f >= floor]
    step = 0.05
    extra, f = [], round(FONT_GRID[0] - step, 2)
    while f >= floor - 1e-9:
        extra.append(f)
        f = round(f - step, 2)
    return sorted(set(grid + extra))

# ── Azure OpenAI ────────────────────────────────────────────────────
LUMEN_DIR = WORKSPACE / "Lumen"
LUMEN_ENV = LUMEN_DIR / ".env"
LUMEN_CONFIG = LUMEN_DIR / "config.yaml"
AZURE_API_VERSION = "2025-03-01-preview"


# Values shipped in config.example.yaml / config.yaml as fill-me-in markers.
# Treating them as configured would produce a confusing 404 from Azure instead
# of a clear "you have not set this yet".
PLACEHOLDERS = {"YOUR_DEPLOYMENT_NAME", "YOUR_RESOURCE", "", None}


def _real(value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text in PLACEHOLDERS or "YOUR_" in text:
        return None
    return text


def azure_settings() -> dict:
    """Read Azure endpoint/deployment/key from Lumen's config.yaml + .env.

    Placeholder values count as unset, so `doctor` and the UI banner say
    "not configured" rather than letting a build fail deep inside an API call.
    """
    import yaml
    from dotenv import load_dotenv

    load_dotenv(LUMEN_ENV)
    cfg = {}
    if LUMEN_CONFIG.exists():
        cfg = yaml.safe_load(LUMEN_CONFIG.read_text(encoding="utf-8")) or {}
    azure = cfg.get("azure_openai", {}) or {}
    return {
        "endpoint": _real(azure.get("endpoint")),
        "deployment": _real(azure.get("deployment")),
        "api_version": azure.get("api_version", AZURE_API_VERSION),
        "api_key": _real(os.getenv("AZURE_OPENAI_API_KEY")),
    }
