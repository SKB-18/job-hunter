"""The rules must not contradict each other.

The same rule is stated in four places - `config.py` (the numbers the code
gates on), `prompts.py` (the prose the model reads), `validators.py` (what is
enforced after the model replies) and the markdown docs (what a human reads).
Nothing keeps them in step automatically, and a resume built against a prompt
that disagrees with the validator burns repair rounds losing to a rule it was
never told about. These tests pin them together.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from lumen_bridge import base_profile as bp
from lumen_bridge import config as cfg
from lumen_bridge import prompts, validators

WORKSPACE = Path(__file__).resolve().parent.parent.parent
RULEBOOK = prompts._rulebook()
VALIDATOR_SRC = (WORKSPACE / "lumen_bridge" / "validators.py").read_text(encoding="utf-8")


# ── the prose the model reads matches the numbers the code gates on ──
@pytest.mark.parametrize("needle,label", [
    (f"{cfg.PAGE1_FILL_MIN}-{cfg.PAGE1_FILL_MAX}% fill", "page-1 fill window"),
    (f"exactly {cfg.PROJECT_COUNT}: 2 core", "project count"),
    # Depth is weighted by relevance now, not flat: the two projects closest to
    # the posting carry 6 and the rest carry 5. The flat "every project carries
    # 6" made the document reliably 1-2 lines too long, and the overflow ladder
    # then spent up to 8 model calls and 8 layout searches per build recovering
    # space the 6th bullet on an irrelevant project had cost.
    (f"CLOSEST to this job description carry {cfg.PROJECT_BULLET_TARGET}", "deep project target"),
    (f"Every other project carries {cfg.DEEP_PROJECT_FALLBACK}", "shallow project target"),
    (f"Never drop below {cfg.CORE_BULLETS[0]}", "project bullet floor"),
    (f"{cfg.EXPERIENCE_BULLETS[0]}-{cfg.EXPERIENCE_BULLETS[1]} bullets each", "experience bullets"),
    (cfg.SYNTHETIC_DATE_CEILING, "synthetic date ceiling"),
    (cfg.SYNTHETIC_DATE_FLOOR, "synthetic date floor"),
])
def test_rulebook_states_the_configured_value(needle, label):
    assert needle in RULEBOOK, f"rulebook does not state the configured {label}"


def test_skills_row_bounds_are_not_stricter_in_the_prompt_than_the_validator():
    """The model must not be told 'max 7' while the validator allows 8.

    With AI Tooling and Certifications both mandatory, a too-tight prompt
    bound pushes the model into dropping a real skills category.
    """
    lo, hi = map(int, re.search(r"(\d+) to (\d+) rows", RULEBOOK).groups())
    # The bound now lives in config and the validator reads it from there, so
    # this compares against the one definition rather than scraping the source
    # for a literal that could drift.
    vlo, vhi = cfg.SKILLS_ROWS
    assert vlo <= lo and hi <= vhi, (
        f"prompt asks for {lo}-{hi} skills rows but the validator allows {vlo}-{vhi}"
    )


def test_the_validator_reads_the_configured_skills_bound():
    """Guards the single source of truth the repair prompt now quotes."""
    assert "cfg.SKILLS_ROWS" in VALIDATOR_SRC
    assert re.search(r"if not \d+ <= len\(skills\) <= \d+", VALIDATOR_SRC) is None


# ── certifications reach the model and are enforced ─────────────────
def test_every_certification_is_in_the_rulebook():
    for cert in bp.CERTIFICATIONS:
        assert cert in RULEBOOK, f"{cert} is never shown to the model"


def test_certifications_are_not_empty():
    assert bp.CERTIFICATIONS, "the certifications row would be unenforceable"


# ── locked project facts are internally consistent ──────────────────
def test_locked_dates_and_locked_labels_cover_the_same_projects():
    """A project with locked dates is a real project, so its label is a fact too.

    When these drifted apart, Private Pulse had locked dates but a free label,
    and the 'at most one Personal project' cap silently relabelled it.
    """
    dated = set(bp.LOCKED_REAL_PROJECT_DATES) | set(bp.CORE_PROJECT_DATES)
    assert dated == set(bp.LOCKED_PROJECT_LABELS)


def test_every_locked_label_is_a_legal_provenance_label():
    for name, label in bp.LOCKED_PROJECT_LABELS.items():
        assert label.lower() in validators.PROVENANCE_LABELS, (
            f"{name} is locked to {label!r}, which the validator would reject"
        )


def test_real_projects_are_exempt_from_the_date_spread_rule():
    """Two real projects genuinely share Aug-Dec 2024, and that must be allowed.

    The spread rule exists to stop *synthetic* dates being stacked into one
    invented burst. If it ever applied to locked dates, the pool itself would
    be unbuildable.
    """
    starts = [v["start_date"] for v in bp.LOCKED_REAL_PROJECT_DATES.values()]
    assert len(set(starts)) < len(starts), (
        "fixture assumption changed: no locked real projects share a start month"
    )
    from . import fixtures as fx

    def use_two_real(c):
        for project, (name, dates) in zip(
            c["projects"][2:4], list(bp.LOCKED_REAL_PROJECT_DATES.items())[-2:]
        ):
            project["name"] = name
            project["start_date"] = dates["start_date"]
            project["end_date"] = dates["end_date"]
            project["location"] = (
                f"{bp.LOCKED_PROJECT_LABELS[name]} | Python, Docker, pytest"
            )
            project["highlights"][0] = (
                f"**{name}** is a distributed **queue**-backed service with "
                f"**schema** validation and **pytest** coverage in **CI**."
            )
    issues = " ".join(validators.validate_content(fx.mutate(use_two_real), fx.JOB)).lower()
    assert "different months" not in issues
    assert "same quarter" not in issues


# ── thresholds are ordered sanely ───────────────────────────────────
def test_match_floor_does_not_exceed_the_target():
    assert cfg.MATCH_FLOOR <= cfg.MATCH_TARGET


def test_the_two_matching_stages_are_ordered():
    """build floor <= build target <= shipping floor <= shipping target.

    A first build aims at BUILD_TARGET and is handed to a recruiter assessment,
    which lifts it past MATCH_FLOOR. If the build target ever exceeded the
    shipping floor the two stages would be the same stage.
    """
    assert cfg.BUILD_FLOOR <= cfg.BUILD_TARGET <= cfg.MATCH_FLOOR <= cfg.MATCH_TARGET


def test_the_build_prompt_asks_for_the_build_target_not_the_shipping_target():
    """The model must not be told to hit 95% in one pass.

    Chasing the shipping target on a first build is what pushed it into
    rewriting projects it had already got right, so a "gap-closing" round
    could score lower than the build it replaced.
    """
    from lumen_bridge.tests import fixtures as fx

    prompt = prompts.tailor_prompt(fx.JOB)
    assert f"targeting a genuine {cfg.BUILD_TARGET:.0f}% match" in prompt
    assert f"targeting a genuine {cfg.MATCH_TARGET:.0f}% match" not in prompt


def test_fill_window_is_a_real_window():
    assert cfg.PAGE1_FILL_MIN < cfg.PAGE1_FILL_MAX


def test_bullet_bounds_bracket_the_target():
    for lo, hi in (cfg.CORE_BULLETS, cfg.ALIGNED_BULLETS):
        assert lo <= cfg.PROJECT_BULLET_TARGET <= hi


# ── the docs do not contradict the live gate ────────────────────────
@pytest.mark.parametrize("doc", ["AGENTS.md", "LUMEN_GUIDE.md", "lumen_bridge/README.md"])
def test_docs_carry_no_stale_fill_window(doc):
    text = (WORKSPACE / doc).read_text(encoding="utf-8")
    fresh = f"{cfg.PAGE1_FILL_MIN:.0f}"
    for stale in (">95% and <=99%", "fill 95-99%", "page-1 fill `>95%"):
        assert stale not in text, (
            f"{doc} still states {stale!r}; the live gate is >{fresh}%"
        )


# The prose above was pinned, but the SOURCE files were not, and layout.py's
# module docstring sat at the pre-widening "(95, 98]" long after the gate moved
# to (90, 99]. Any file that restates the window as an interval must agree with
# config, so the numbers only live in one place.
@pytest.mark.parametrize("src", sorted(
    p.name for p in (WORKSPACE / "lumen_bridge").glob("*.py")
))
def test_no_source_file_restates_a_stale_fill_window(src):
    text = (WORKSPACE / "lumen_bridge" / src).read_text(encoding="utf-8")
    live = (f"{cfg.PAGE1_FILL_MIN:.0f}", f"{cfg.PAGE1_FILL_MAX:.0f}")
    for lo, hi in re.findall(r"\((\d{2}),\s*(\d{2})\]", text):
        assert (lo, hi) == live, (
            f"lumen_bridge/{src} states the fill window as ({lo}, {hi}] but the "
            f"live gate is ({live[0]}, {live[1]}]"
        )


# ── the two legal project shapes are stated together ────────────────
@pytest.mark.parametrize("venue", [
    "AGENTS.md", "LUMEN_GUIDE.md", "lumen_bridge/base/PROJECT_POOL.md",
])
def test_wherever_the_core_split_is_stated_the_promotion_is_too(venue):
    """2 core + 4 aligned and 3 core + 3 aligned are both legal.

    AGENTS.md led with "PRIMARY RULE: 2 core + 4 JD-aligned" and never mentioned
    the promotion, so the top-level rulebook contradicted config, prompts and
    validators, all of which allow MAX_CORE_PROJECTS = 3.
    """
    flat = re.sub(r"\s+", " ", (WORKSPACE / venue).read_text(encoding="utf-8"))
    assert "3 core + 3 aligned" in flat, (
        f"{venue} states the 2+4 shape without the 3+3 promotion that "
        f"MAX_CORE_PROJECTS={cfg.MAX_CORE_PROJECTS} allows"
    )


# ── the ongoing role must render as "Present" ───────────────────────
def test_present_is_the_word_not_a_date():
    """`locale.present` is substituted for an ongoing `end_date: present`.

    Set to a date, the current the present role role rendered as "Aug 2026 - Aug 2026",
    which reads as a one-month job that already ended.
    """
    assert bp.LOCALE["present"] == "Present"


def test_the_bridge_locale_matches_the_hand_built_base_resume():
    base = (WORKSPACE / "Candidate_Name_CV.yaml").read_text(encoding="utf-8")
    assert f'present: "{bp.LOCALE["present"]}"' in base


# ── soundness is a mechanism, not a metric ──────────────────────────
@pytest.mark.parametrize("bullet", [
    # A privacy project proving itself in privacy vocabulary must pass. When the
    # TECH list was backend-only, these were flagged "no concrete technical
    # signal" and the repair loop pushed queues and indexes into a project that
    # had no honest reason to mention either.
    "Applied Laplace **differential privacy** noise to aggregate counts so coarse "
    "KPI direction survived while single-record influence stayed bounded.",
    "Implemented secure aggregation with per-device random masking and server-side "
    "unmasking, so no individual client update was recoverable.",
    # A product/frontend project, likewise.
    "Refactored onboarding into **TypeScript** state components with discriminated "
    "unions, field-level validation, and retry-safe autosave.",
])
def test_domain_vocabulary_counts_as_technical_signal(bullet):
    assert validators._tech_re().search(bullet), (
        "a real technical concept was not recognised, so the repair loop would "
        "demand borrowed infrastructure vocabulary instead"
    )


def test_the_weak_signal_message_does_not_prescribe_a_vocabulary():
    """Listing example mechanisms taught the model to borrow them wholesale."""
    from . import fixtures as fx

    vague = "Improved the reporting experience for the wider team across the product."
    issues = " ".join(
        validators.validate_content(
            fx.mutate(lambda c: c["projects"][2]["highlights"].__setitem__(1, vague)),
            fx.JOB,
        )
    )
    assert "no concrete technical signal" in issues
    for prescribed in ("percentiles", "index/cache", "queue, CI gate"):
        assert prescribed not in issues


# ── numbers are a per-project floor, never a per-bullet tax ─────────
def test_a_project_with_too_few_measured_bullets_is_flagged():
    from . import fixtures as fx

    def strip_numbers(c):
        c["projects"][2]["highlights"] = [
            "**TritonKernels** implements fused **GEMM** and **attention** **kernels** "
            "in **Triton** with **PyTorch** custom-operator bindings.",
            "Wrote block-tiled **Triton** **kernels** with configurable tile size and "
            "**shared memory** staging to avoid bank conflicts.",
            "Implemented **quantized** **GEMM** **kernels** with per-channel scaling "
            "so accuracy held without a separate calibration pass.",
            "Profiled **kernels** with **Nsight** **occupancy** counters, tuning "
            "coalesced access patterns.",
            "Added **pytest** numerical-correctness tests against **PyTorch** "
            "reference ops so unsafe **kernel** variants failed **CI**.",
            "Mapped compute-bound versus memory-bound **kernel** regimes on the **GPU**.",
        ]
    issues = " ".join(validators.validate_content(fx.mutate(strip_numbers), fx.JOB))
    assert "carrying a measurement" in issues


def test_bullets_without_numbers_are_not_individually_flagged():
    """The floor must never become "every bullet needs a number"."""
    from . import fixtures as fx

    issues = " ".join(validators.validate_content(fx.content(), fx.JOB))
    assert "carrying a measurement" not in issues


def test_a_mechanism_number_does_not_satisfy_the_measurement_floor():
    """"p95 latency" and "RSA-2048" name mechanisms; they measure nothing."""
    assert not validators._has_measurement("Tracked p95 latency across the RSA-2048 path.")
    assert validators._has_measurement("Cut p95 latency from 210ms to 170ms.")


# ── Claude Code is a fact about the toolset, not a keyword ──────────
def test_the_ai_tooling_row_must_name_claude_code():
    """Left optional, a build shipped "Cursor, Codex" and dropped it."""
    from . import fixtures as fx

    def drop_claude(c):
        row = next(r for r in c["skills"] if r["label"] == "AI Tooling")
        row["details"] = "**Cursor**, **Codex**"
    issues = " ".join(validators.validate_content(fx.mutate(drop_claude), fx.JOB))
    assert "must name Claude Code" in issues


def test_the_known_good_fixture_names_claude_code():
    from . import fixtures as fx

    issues = " ".join(validators.validate_content(fx.content(), fx.JOB))
    assert "must name Claude Code" not in issues


def test_the_rulebook_requires_claude_code():
    assert "Claude Code" in re.sub(r"\s+", " ", RULEBOOK)


# ── synthetic dates live in the M.S. window, spread evenly ──────────
def test_the_floor_is_the_masters_start():
    """The window opens when graduate school did, not at an arbitrary year.

    Stated as "spread across 2024-2025", Jan 2024 read as legal - seven months
    before the M.S. began and inside the full-time Employer B role in India.
    """
    penn = next(e for e in bp.EDUCATION if "Pennsylvania" in e["institution"])
    assert cfg.SYNTHETIC_DATE_FLOOR == penn["start_date"]


def test_the_date_window_is_a_real_window():
    assert cfg.SYNTHETIC_DATE_FLOOR < cfg.SYNTHETIC_DATE_CEILING


def test_no_locked_project_predates_the_floor():
    """If a real project were older than the floor, the rule would contradict itself."""
    locked = {**bp.CORE_PROJECT_DATES, **bp.LOCKED_REAL_PROJECT_DATES}
    for name, dates in locked.items():
        assert dates["start_date"] >= cfg.SYNTHETIC_DATE_FLOOR, (
            f"{name} starts before the synthetic floor; the pool disagrees with the rule"
        )


def test_a_synthetic_project_before_the_masters_is_flagged():
    from . import fixtures as fx

    def backdate(c):
        c["projects"][2]["start_date"] = "2024-01"
        c["projects"][2]["end_date"] = "2024-05"
    issues = " ".join(validators.validate_content(fx.mutate(backdate), fx.JOB))
    assert "before the" in issues and cfg.SYNTHETIC_DATE_FLOOR in issues


def test_a_real_project_keeps_its_own_dates_regardless_of_the_floor():
    """The floor bounds synthetics only, so a genuine older project stays addable."""
    from . import fixtures as fx

    def use_real(c):
        p = c["projects"][2]
        p["name"] = "Cloud Job Scheduler"
        p["start_date"] = bp.LOCKED_REAL_PROJECT_DATES["Cloud Job Scheduler"]["start_date"]
        p["end_date"] = bp.LOCKED_REAL_PROJECT_DATES["Cloud Job Scheduler"]["end_date"]
        p["location"] = (f"{bp.LOCKED_PROJECT_LABELS['Cloud Job Scheduler']} | "
                         "Python, Django, AWS, Docker, pytest")
    issues = " ".join(validators.validate_content(fx.mutate(use_real), fx.JOB))
    assert "floor" not in issues


def test_movable_projects_bunched_in_one_semester_are_flagged():
    """Distinct start months are not the same thing as an even spread.

    Sep/Oct/Nov/Dec 2024 passes "different months" while leaving the entire
    Employer A -> present span empty, which reads as one burst of invented work.
    """
    from . import fixtures as fx

    def bunch(c):
        for project, start in zip(c["projects"][2:6],
                                  ("2024-09", "2024-10", "2024-11", "2024-12")):
            project["start_date"] = start
            project["end_date"] = f"2025-{int(start[-2:]):02d}"
    issues = " ".join(validators.validate_content(fx.mutate(bunch), fx.JOB))
    assert "not spread evenly" in issues


def test_the_known_good_fixture_is_spread_evenly():
    from . import fixtures as fx

    issues = " ".join(validators.validate_content(fx.content(), fx.JOB))
    assert "not spread evenly" not in issues
    assert "floor" not in issues


def test_the_rulebook_states_the_window_and_the_spread():
    # Collapsed, because the rulebook is wrapped prose and a phrase may straddle
    # a line break.
    flat = re.sub(r"\s+", " ", RULEBOOK)
    assert cfg.SYNTHETIC_DATE_FLOOR in flat
    assert "EVENLY" in flat
    assert "exempt from the spread rule" in flat


# ── the optional third core ─────────────────────────────────────────
def test_third_core_candidates_are_all_real_pool_projects():
    """Promoting a synthetic project would mean inventing a foundational one."""
    real = set(bp.LOCKED_REAL_PROJECT_DATES)
    assert set(cfg.THIRD_CORE_ELIGIBLE) == real


def test_the_standing_core_is_never_counted_as_promotable():
    assert not set(cfg.CORE_PROJECTS) & set(cfg.THIRD_CORE_ELIGIBLE)
    assert cfg.MAX_CORE_PROJECTS == len(cfg.CORE_PROJECTS) + 1


def test_a_synthetic_project_cannot_be_marked_core():
    from . import fixtures as fx

    def promote(c):
        c["projects"][2]["kind"] = "core"      # TritonKernels, synthetic
    issues = " ".join(validators.validate_content(fx.mutate(promote), fx.JOB))
    assert "may be promoted to a third core slot" in issues


def test_promoting_a_real_pool_project_is_allowed():
    from . import fixtures as fx

    def promote(c):
        p = c["projects"][2]
        p["name"] = "AuroraPay"
        p["kind"] = "core"
        p["start_date"] = bp.LOCKED_REAL_PROJECT_DATES["AuroraPay"]["start_date"]
        p["end_date"] = bp.LOCKED_REAL_PROJECT_DATES["AuroraPay"]["end_date"]
        p["location"] = f"{bp.LOCKED_PROJECT_LABELS['AuroraPay']} | Python, PyTorch, C++, pytest, benchmarking"
        p["highlights"][0] = (
            "**AuroraPay** is an event-driven payment service whose billing, "
            "invoicing and notification paths run as separate **queue** consumers."
        )
    issues = " ".join(validators.validate_content(fx.mutate(promote), fx.JOB))
    assert "third core slot" not in issues
    assert "kind='core'" not in issues


# ── tech lists feed the keyword scan and the skills-coverage rule ───
def test_a_thin_tech_list_is_flagged():
    from . import fixtures as fx

    def thin(c):
        c["projects"][2]["location"] = "Graduate systems project | Triton, CUDA"
    issues = " ".join(validators.validate_content(fx.mutate(thin), fx.JOB))
    assert "name at least" in issues


# ── every aligned slot must actually align ──────────────────────────
def test_an_aligned_project_off_the_jd_stack_is_flagged():
    """The exact Netic defect: a Java/Spring payments project on a React JD.

    The build kept AuroraPay and Cloud Job Scheduler on a
    React/TypeScript/LLM product posting, spending two of four aligned slots
    on work the role never asked about.
    """
    from . import fixtures as fx

    job = {**fx.JOB, "description":
           "Build full-stack product features in React, TypeScript and Python. "
           "Experience with databases and cloud infrastructure. Hands-on with "
           "LLM APIs, embeddings or RAG patterns."}

    def netic_shaped(c):
        good, bad = c["projects"][2], c["projects"][3]
        good["name"] = "SpecLoop"
        good["location"] = ("Graduate project | React, TypeScript, Python, "
                            "FastAPI, PostgreSQL, Docker")
        good["highlights"][0] = (
            "**SpecLoop** is a **React**/**TypeScript** product spec tool where "
            "teams draft, review and version feature specs against typed "
            "**schema**-validated **FastAPI** endpoints."
        )
        # Deliberately NOT a locked pool name - this is a synthetic project on
        # the wrong stack, which is the defect under test.
        bad["name"] = "LedgerLoom"
        bad["location"] = ("Graduate systems project | Java, Spring Boot, MySQL, "
                           "Message Queues, Docker")
        bad["highlights"][0] = (
            "**LedgerLoom** is an event-driven billing service whose invoicing "
            "and notification paths run as separate **queue** consumers over "
            "**MySQL** status-**transition** guards."
        )

    issues = " ".join(validators.validate_content(fx.mutate(netic_shaped), job))
    assert "Aligned project 'LedgerLoom'" in issues
    assert "An aligned slot must align" in issues
    assert "Aligned project 'SpecLoop'" not in issues


def test_core_projects_are_exempt_from_the_jd_alignment_test():
    """Healthonyx and Causica ship on every resume; they cannot be replaced."""
    from . import fixtures as fx

    job = {**fx.JOB, "description":
           "React, TypeScript, Python, FastAPI, PostgreSQL, Docker product work."}
    issues = " ".join(validators.validate_content(fx.content(), job))
    for core in cfg.CORE_PROJECTS:
        assert f"Aligned project '{core}'" not in issues


def test_a_prose_only_jd_does_not_trigger_alignment_noise():
    """When a JD names no technologies, the test cannot judge and must not fire."""
    from . import fixtures as fx

    job = {**fx.JOB, "description":
           "We are looking for a thoughtful engineer who cares about users, "
           "communicates well, and enjoys ambiguous problems."}
    issues = " ".join(validators.validate_content(fx.content(), job))
    assert "An aligned slot must align" not in issues


def test_the_rulebook_states_the_alignment_test():
    assert f"at least {cfg.ALIGNED_JD_TECH_MIN} technologies" in RULEBOOK
    assert "EVERY ALIGNED SLOT MUST ALIGN" in RULEBOOK


def test_the_rulebook_states_the_tech_and_measurement_floors():
    assert f"at least {cfg.PROJECT_TECH_MIN} technologies" in RULEBOOK
    assert str(cfg.PROJECT_NUMERIC_BULLETS_MIN) in RULEBOOK
    assert "numbers bolted on" in RULEBOOK
    assert "not a weak bullet" in RULEBOOK
