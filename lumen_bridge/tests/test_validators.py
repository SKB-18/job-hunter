"""Every rule in the rulebook should be caught by the validator.

Each test breaks exactly one rule and asserts the validator names it, so a
regression that silently stops enforcing a rule fails here rather than shipping
a non-compliant resume.
"""
from __future__ import annotations

import pytest

from lumen_bridge import config as cfg
from lumen_bridge import validators
from lumen_bridge.tests import fixtures as fx


def flags(content, job=None) -> str:
    """All violations joined, lowercased, for substring assertions."""
    return " || ".join(validators.validate_content(content, job or fx.JOB)).lower()


# ── baseline ────────────────────────────────────────────────────────
def test_valid_content_has_no_violations():
    assert validators.validate_content(fx.VALID_CONTENT, fx.JOB) == []


# ── summary ─────────────────────────────────────────────────────────
def test_summary_must_open_with_engineer():
    c = fx.mutate(lambda c: c.update(
        summary="Senior ML Platform Engineer with deep experience in GPU serving "
                "and distributed systems across production inference workloads."))
    assert "must open with the plain word 'engineer'" in flags(c)


def test_summary_opening_with_engineer_passes_through_bold_markers():
    c = fx.mutate(lambda c: c.update(
        summary="**Engineer** focused on distributed systems, GPU serving, and "
                "inference infrastructure with measured latency and throughput work."))
    assert "must open with the plain word" not in flags(c)


def test_summary_bans_expertise():
    c = fx.mutate(lambda c: c.update(
        summary="Engineer with expertise in ML infrastructure, GPU serving, kernel "
                "profiling, and distributed systems across production workloads."))
    assert "'expertise'" in flags(c)


def test_summary_bans_company_fit_recap():
    c = fx.mutate(lambda c: c.update(
        summary="Engineer focused on ML infrastructure and GPU serving. Company fit: "
                "directly matches the platform team's charter and stated priorities."))
    assert "company/platform-fit recap" in flags(c)


def test_summary_bans_ai_filler_words():
    c = fx.mutate(lambda c: c.update(
        summary="Engineer who leveraged cutting-edge ML infrastructure and GPU serving "
                "systems to deliver robust end-to-end inference platforms at scale."))
    out = flags(c)
    assert "'leveraged'" in out and "'cutting-edge'" in out


def test_summary_rejects_a_stub():
    c = fx.mutate(lambda c: c.update(summary="Engineer focused on ML."))
    assert "too thin" in flags(c)


# ── skills ──────────────────────────────────────────────────────────
def test_ai_tooling_row_is_mandatory():
    c = fx.mutate(lambda c: c.__setitem__(
        "skills", [s for s in c["skills"] if s["label"] != "AI Tooling"]))
    assert "ai tooling row" in flags(c)


def test_skills_row_needs_details():
    c = fx.mutate(lambda c: c["skills"][0].update(details=""))
    assert "has no details" in flags(c)


def test_banned_words_are_caught_in_skills_not_only_bullets():
    c = fx.mutate(lambda c: c["skills"][0].update(
        details="Utilized PyTorch, Triton and CUDA for innovative solutions"))
    out = flags(c)
    assert "'utilized'" in out and "skills row" in out


@pytest.mark.parametrize("count", [3, 9])
def test_skills_row_count_is_bounded(count):
    c = fx.mutate(lambda c: c.__setitem__("skills", c["skills"][:1] * count))
    assert "skills must have 4-8 rows" in flags(c)


# ── experience ──────────────────────────────────────────────────────
def test_all_four_experiences_required_in_order():
    c = fx.mutate(lambda c: c["experience"].pop(0))          # drop the current role
    assert "exactly these four companies" in flags(c)


def test_experience_order_is_enforced():
    c = fx.mutate(lambda c: c["experience"].reverse())
    assert "exactly these four companies" in flags(c)


@pytest.mark.parametrize("n", [3, 6])
def test_experience_bullet_count_bounds(n):
    def cut(c):
        c["experience"][2]["highlights"] = (c["experience"][2]["highlights"] * 2)[:n]
    assert "needs 4-5 bullets" in flags(fx.mutate(cut))


def test_penn_state_must_stay_research_assistant():
    c = fx.mutate(lambda c: c["experience"][1].update(position="Machine Learning Engineer"))
    assert "must keep 'research assistant'" in flags(c)


def test_perspect_must_retain_intern():
    c = fx.mutate(lambda c: c["experience"][3].update(position="Software Engineer"))
    assert "must retain 'intern'" in flags(c)


def test_empty_position_is_caught():
    c = fx.mutate(lambda c: c["experience"][0].update(position="   "))
    assert "position title is empty" in flags(c)


# ── project mix ─────────────────────────────────────────────────────
def test_exactly_six_projects():
    c = fx.mutate(lambda c: c["projects"].pop())
    assert "must be exactly 6" in flags(c)


@pytest.mark.parametrize("core", ["Healthonyx", "Causica"])
def test_core_projects_can_never_be_dropped(core):
    def drop(c):
        c["projects"] = [p for p in c["projects"] if core.lower() not in p["name"].lower()]
        c["projects"].append({
            "name": "FillerLab", "start_date": "2025-02", "end_date": "2025-05",
            "location": "Graduate systems project | Python, Docker",
            "highlights": [
                "**FillerLab** is a Python service that replays recorded request traces "
                "against a staged API to compare **p95** latency between builds.",
            ] * 5,
        })
    assert f"core project '{core}' is missing".lower() in flags(fx.mutate(drop))


def test_core_project_bullet_bounds():
    lo, hi = cfg.CORE_BULLETS
    c = fx.mutate(lambda c: c["projects"][0].__setitem__(
        "highlights", c["projects"][0]["highlights"][:2]))
    assert f"(core) needs {lo}-{hi} bullets" in flags(c)


def test_aligned_project_bullet_bounds():
    lo, hi = cfg.ALIGNED_BULLETS
    c = fx.mutate(lambda c: c["projects"][2].__setitem__(
        "highlights", c["projects"][2]["highlights"][:3]))
    assert f"(aligned) needs {lo}-{hi} bullets" in flags(c)


def test_a_thin_project_is_told_to_add_not_cut():
    """A bullet is never removed merely to save space, so the repair
    instruction says so - and now states the weighted target it should reach:
    the two projects closest to the posting carry 6, the rest carry 5."""
    c = fx.mutate(lambda c: c["projects"][2].__setitem__(
        "highlights", c["projects"][2]["highlights"][:3]))
    out = flags(c)
    assert f"closest to this job description carry {cfg.PROJECT_BULLET_TARGET}" in out
    assert f"the rest carry {cfg.DEEP_PROJECT_FALLBACK}" in out
    assert "never remove one merely to save space" in out


def test_first_bullet_must_name_and_explain_the_project():
    c = fx.mutate(lambda c: c["projects"][2]["highlights"].__setitem__(
        0, "Wrote block-tiled **Triton** GPU kernels with configurable tile size and "
           "warp count, sweeping 240 configurations for a 34% latency reduction."))
    assert "first bullet must explain" in flags(c)


def test_duplicate_project_names_are_caught():
    c = fx.mutate(lambda c: c["projects"][3].update(name=c["projects"][2]["name"]))
    assert "appears more than once" in flags(c)


def test_project_name_must_not_mirror_the_employer():
    c = fx.mutate(lambda c: c["projects"][2].update(name="TestcorpKernels"))
    assert "carries the target company's name" in flags(c)


# ── provenance labels ───────────────────────────────────────────────
@pytest.mark.parametrize("label", [
    "ML infrastructure project", "Data pipeline prototype",
    "Developer tooling project", "Platform security project",
])
def test_role_shaped_provenance_labels_are_rejected(label):
    c = fx.mutate(lambda c: c["projects"][2].update(location=f"{label} | Triton, CUDA"))
    assert "must start with a provenance label" in flags(c)


@pytest.mark.parametrize("label", [
    "Graduate project", "Graduate research project", "Graduate systems project",
    "Graduate capstone", "Research project", "Personal project",
])
def test_approved_provenance_labels_are_accepted(label):
    c = fx.mutate(lambda c: c["projects"][2].update(location=f"{label} | Triton, CUDA"))
    assert "must start with a provenance label" not in flags(c)


def test_at_most_one_personal_project():
    def relabel(c):
        for i in (2, 3, 4):
            c["projects"][i]["location"] = "Personal project | Python, Docker"
    assert "at most one" in flags(fx.mutate(relabel))


def test_location_must_carry_a_tech_list():
    c = fx.mutate(lambda c: c["projects"][2].update(location="Graduate systems project"))
    assert "label | tech1" in flags(c)


# ── project dates ───────────────────────────────────────────────────
def test_synthetic_dates_cannot_exceed_the_ceiling():
    c = fx.mutate(lambda c: c["projects"][2].update(start_date="2026-03", end_date="2026-06"))
    assert "after the 2026-01 ceiling" in flags(c)


@pytest.mark.parametrize("name,field,bad", [
    ("Healthonyx", "start_date", "2025-05"),
    ("Causica", "end_date", "2026-02"),
])
def test_real_project_dates_are_locked(name, field, bad):
    def bend(c):
        for p in c["projects"]:
            if name.lower() in p["name"].lower():
                p[field] = bad
    assert "is locked to" in flags(fx.mutate(bend))


def test_malformed_date_is_caught():
    c = fx.mutate(lambda c: c["projects"][2].update(start_date="Nov 2025"))
    assert "must be yyyy-mm" in flags(c)


def test_all_synthetics_in_one_month_is_flagged():
    def cluster(c):
        for p in c["projects"]:
            if not any(k in p["name"] for k in ("Healthonyx", "Causica")):
                p["start_date"], p["end_date"] = "2025-06", "2025-09"
    assert "must start in different months" in flags(fx.mutate(cluster))


def test_two_projects_sharing_an_end_month_are_flagged():
    """Distinct starts are not enough - a shared finish month reads as one burst."""
    def same_end(c):
        movable = [p for p in c["projects"]
                   if not any(k in p["name"] for k in ("Healthonyx", "Causica"))]
        movable[0]["end_date"] = movable[1]["end_date"]
    assert "must end in different months" in flags(fx.mutate(same_end))


def test_projects_all_in_one_quarter_are_flagged():
    """Different months inside a single quarter is still a cluster.

    The narrow "same quarter" test this replaced only fired when every movable
    project sat in ONE quarter. The spread rule is stronger: the movable
    projects have to reach across the whole M.S. window, so a cluster anywhere
    in it leaves empty windows and is reported with them named.
    """
    def one_quarter(c):
        months = iter(("2025-04", "2025-05", "2025-06", "2025-04"))
        for p in c["projects"]:
            if not any(k in p["name"] for k in ("Healthonyx", "Causica")):
                p["start_date"] = next(months)
    assert "not spread evenly" in flags(fx.mutate(one_quarter))


# ── real projects keep their identity ───────────────────────────────
def test_relabelling_a_real_personal_project_is_refused():
    """Private Pulse really was a personal project; the cap must not rewrite it.

    Two real pool projects (FedPrivacyLab, Private Pulse) are both locked to
    'Personal project'. The 'at most one Personal project' cap exists to stop
    *synthetic* projects claiming personal provenance, but it was pushing the
    model into relabelling a real one instead.
    """
    def relabel(c):
        c["projects"][2].update(
            name="Private Pulse", start_date="2024-09", end_date="2024-12",
            location="Research project | Java, Python, differential privacy",
        )
        c["projects"][2]["highlights"][0] = (
            "**Private Pulse** is a client-side **telemetry** helper in Java and "
            "**Python** that batches concurrent event streams with **schema**-checked "
            "digests under a bounded-memory **queue**."
        )
    assert "locked to 'personal project'" in flags(fx.mutate(relabel))


def test_a_project_name_with_a_tagline_is_flagged():
    """'Causica - Causal Inference Platform' makes the first bullet read twice."""
    def tagline(c):
        c["projects"][1]["name"] = "Causica - Causal Inference Platform"
    assert "has a tagline appended" in flags(fx.mutate(tagline))


# ── skills must cover what the projects demonstrate ─────────────────
def test_project_tech_missing_from_skills_is_flagged():
    def add_tech(c):
        c["projects"][3]["location"] += ", Kafka"
    assert "no skills row mentions it" in flags(fx.mutate(add_tech))


def test_missing_project_tech_is_covered_in_code_without_a_model_round():
    """The token is already in the resume; copying it needs no model call."""
    content = fx.mutate(lambda c: None)
    content["projects"][3]["location"] += ", Kafka"
    assert "no skills row mentions it" in flags(content)

    assert validators.cover_project_tech_in_skills(content) is True
    assert "no skills row mentions it" not in flags(content)
    assert "Kafka" in " ".join(str(r["details"]) for r in content["skills"])


def test_covering_project_tech_never_writes_into_the_certifications_row():
    """'Certifications: ...; Kafka' would claim a certification that isn't held."""
    content = fx.mutate(lambda c: None)
    content["projects"][3]["location"] += ", Kafka"
    validators.cover_project_tech_in_skills(content)
    certs = next(r for r in content["skills"] if "certification" in r["label"].lower())
    assert "Kafka" not in str(certs["details"])


def test_covering_project_tech_is_a_no_op_when_skills_already_cover_it():
    """It must not append duplicates every time the repair loop comes round."""
    content = fx.mutate(lambda c: None)
    assert validators.cover_project_tech_in_skills(content) is False


def test_every_certification_must_survive_jd_tailoring():
    def drop(c):
        for row in c["skills"]:
            if "certification" in row["label"].lower():
                row["details"] = "AWS Certified Cloud Practitioner"
    out = flags(fx.mutate(drop))
    assert "azure fundamentals" in out
    assert "anthropic claude" in out


def test_a_missing_certifications_row_is_flagged():
    def drop_row(c):
        c["skills"] = [r for r in c["skills"]
                       if "certification" not in r["label"].lower()]
    assert "missing the mandatory 'certifications' row" in flags(fx.mutate(drop_row))


# ── bullet quality ──────────────────────────────────────────────────
@pytest.mark.parametrize("bullet", [
    "Documented the retrieval pipeline and kept notes on GitHub for teammates to read later on.",
    "Collaborated with cross-functional partners on the ingestion schema throughout the whole project.",
    "Wrote runbooks and a checklist covering the deployment steps for the whole ingestion service.",
])
def test_soft_documentation_bullets_are_rejected(bullet):
    c = fx.mutate(lambda c: c["projects"][2]["highlights"].__setitem__(1, bullet))
    assert "soft/documentation/collab filler" in flags(c)


@pytest.mark.parametrize("bullet", [
    "Improved the onboarding experience for new users across the whole product surface area.",
    "Worked on the reporting feature and made it considerably better for the wider team overall.",
])
def test_bullets_without_technical_signal_are_rejected(bullet):
    """The same bar check_technically_sound.py applies, enforced before rendering."""
    c = fx.mutate(lambda c: c["projects"][2]["highlights"].__setitem__(1, bullet))
    assert "no concrete technical signal" in flags(c)


def test_the_pre_render_check_uses_the_workspace_checkers_own_patterns():
    """Mirroring the regexes would let the two gates drift; we import them."""
    module = validators._soundness_module()
    assert validators._soft_re() is module.SOFT
    assert validators._tech_re() is module.TECH


def test_a_technically_sound_bullet_passes_both_gates():
    bullet = ("Tuned **PostgreSQL** index selection with EXPLAIN plans, cutting **p95** "
              "query latency from about 180ms to 95ms under a seeded load test.")
    assert validators._bullet_violations([bullet], "test") == []
    assert validators._tech_re().search(bullet)


def test_stub_bullets_are_rejected():
    c = fx.mutate(lambda c: c["projects"][2]["highlights"].__setitem__(1, "Improved GPU latency."))
    assert "is a stub" in flags(c)


def test_named_product_style_hedge_is_rejected():
    c = fx.mutate(lambda c: c["projects"][3]["highlights"].__setitem__(
        1, "Implemented paged **KV-cache** blocks matching a PagedAttention-style layout "
           "so concurrent requests shared prefix caches without fragmentation."))
    assert "pagedattention-style" in flags(c)


def test_lowercase_compound_is_not_treated_as_a_hedge():
    c = fx.mutate(lambda c: c["projects"][4]["highlights"].__setitem__(
        1, "Provisioned **AWS** **S3** buckets for transaction-style batch feeds with "
           "**Terraform** modules, versioning infrastructure alongside application code."))
    assert "hedge phrase" not in flags(c)


@pytest.mark.parametrize("phrase", ["exposure to", "familiarity with", "working knowledge of"])
def test_hedge_phrases_are_rejected(phrase):
    c = fx.mutate(lambda c: c["projects"][2]["highlights"].__setitem__(
        1, f"Gained {phrase} Kubernetes and Docker while deploying the kernel "
           "benchmarking harness across the simulated cluster nodes."))
    assert "hedge phrase" in flags(c)


# ── achievements ────────────────────────────────────────────────────
def test_exactly_three_role_achievements():
    c = fx.mutate(lambda c: c["achievements"].pop())
    assert "exactly 3 role-specific achievement" in flags(c)


@pytest.mark.parametrize("label", [
    "Company Product Fit", "Role Fit", "Trading Systems Fit", "Company Platform Fit",
])
def test_employer_fit_achievement_labels_are_banned(label):
    c = fx.mutate(lambda c: c["achievements"].__setitem__(
        0, f"{label}: Directly matches the platform team's stated charter and priorities today."))
    assert "employer/role-fit label" in flags(c)


def test_verbatim_achievements_must_not_be_written_by_the_model():
    c = fx.mutate(lambda c: c["achievements"].__setitem__(
        0, "Academic: Multiple academic scholarships and honors; medals in National Olympiads."))
    assert "appended verbatim" in flags(c)


def test_achievement_needs_a_capability_label():
    c = fx.mutate(lambda c: c["achievements"].__setitem__(
        0, "Wrote Triton and CUDA kernels for GEMM and attention reducing latency by 34 percent."))
    assert "capability label: sentence" in flags(c)


# ── tense follows the end date ──────────────────────────────────────
def _uf(bullet: str):
    """The current role is the one with end_date 'present'."""
    return fx.mutate(lambda c: c["experience"][0]["highlights"].__setitem__(0, bullet))


def test_ongoing_role_must_not_use_past_tense():
    out = flags(_uf(
        "Profiled healthcare quality datasets in **Python** with schema checks, "
        "cutting manual triage time by ~30% measured from weekly review logs."))
    assert "past tense" in out and "ongoing" in out


def test_ongoing_role_must_not_use_present_simple():
    """The work is in progress, not a standing duty - "Profile" understates it."""
    out = flags(_uf(
        "Profile healthcare quality datasets in **Python** with schema checks, "
        "cutting manual triage time by ~30% measured from weekly review logs."))
    assert "present simple" in out and "profiling" in out


def test_ongoing_role_accepts_present_continuous():
    assert "tense" not in flags(_uf(
        "Profiling healthcare quality datasets in **Python** with schema checks, "
        "cutting manual triage time by ~30% measured from weekly review logs."))


def test_finished_roles_keep_past_tense():
    """Employer A ended 2025-05 - past tense there must not be flagged, and the
    continuous rule must not leak onto a role that is over."""
    c = fx.mutate(lambda c: c["experience"][1]["highlights"].__setitem__(
        0, "Developed **Python** feature pipelines with typed schema checks, "
           "stabilizing offline training sets across reproducible reruns."))
    assert "tense" not in flags(c)


def test_banked_metric_inside_an_ongoing_bullet_is_allowed():
    """Only the opening verb is checked; a measured past result stays past."""
    assert "tense" not in flags(_uf(
        "Building governance dashboards from validator logs with week-over-week "
        "deltas, reducing alert-to-resolution p50 from 4.2 to 2.6 days."))


def test_bold_opening_verb_is_still_checked():
    """Bullets often open with markdown emphasis - the marker must be stripped."""
    assert "past tense" in flags(_uf(
        "**Implemented** cohort-level drift detection with rolling-window "
        "**PSI** thresholds, so shifted fields are flagged before eval cycles."))


def test_irregular_past_tense_is_caught_in_an_ongoing_role():
    """'Built' has no -ed, so the suffix heuristic alone missed it."""
    out = flags(_uf(
        "Built governance dashboards from validator and drift-alert logs with "
        "week-over-week deltas, cutting alert-to-resolution p50 to 2.6 days."))
    assert "past tense" in out and "building" in out


def test_tense_ambiguous_verbs_no_longer_need_guessing():
    """'Set' and 'cut' read the same in past and present simple, which used to
    make them unjudgeable. Requiring "-ing" removes the ambiguity: neither form
    is correct on an ongoing role, so both are flagged without deciding which."""
    for verb, want in (("Set", "setting"), ("Cut", "cutting")):
        out = flags(_uf(
            f"{verb} fail-closed schema thresholds across encounter extracts, so "
            "invalid records are held back from downstream analysis cycles."))
        assert "ongoing" in out and want in out, verb


@pytest.mark.parametrize("base,want", [
    ("profile", "profiling"), ("build", "building"), ("implement", "implementing"),
    ("run", "running"), ("set", "setting"), ("tie", "tying"), ("see", "seeing"),
    ("verify", "verifying"), ("add", "adding"), ("trim", "trimming"),
])
def test_participle_suggestions_are_spelled_correctly(base, want):
    assert validators._present_participle(base) == want


def test_every_ongoing_bullet_is_checked_not_just_the_first():
    c = fx.mutate(lambda c: c["experience"][0]["highlights"].__setitem__(
        2, "Delivered dataset-version comparison and drift detection against prior "
           "approved partitions, cutting repetitive manual EDA time by about 50%."))
    assert "bullet 3" in flags(c)
