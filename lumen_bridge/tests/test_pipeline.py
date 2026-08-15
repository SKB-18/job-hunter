"""Orchestration: slugs, sorting, gate reporting, repair loop, scoring."""
from __future__ import annotations

import pytest

from lumen_bridge import config as cfg
from lumen_bridge import match_score, pipeline
from lumen_bridge.tests import fixtures as fx


# ── naming ──────────────────────────────────────────────────────────
@pytest.mark.parametrize("company,title,want", [
    # Acronyms keep their case, matching the existing hand-built filenames
    # (Candidate_Name_Quora_MLPlatform_NewGrad_CV, ..._L3Harris_AssociateSWE_CV).
    ("Quora", "Software Engineer, ML Platform", "Quora_SoftwareEngineerMLPlatform"),
    ("L3Harris", "Associate SWE", "L3Harris_AssociateSWE"),
    ("Amperesand", "SWE / Test Automation", "Amperesand_SWETestAutomation"),
])
def test_slug_shape(company, title, want):
    assert pipeline.slugify({"company": company, "title": title}) == want


def test_slug_strips_accents_and_punctuation():
    slug = pipeline.slugify({"company": "Café & Co.", "title": "Ingénieur (H/F)"})
    assert slug.isascii() and " " not in slug and "&" not in slug


def test_slug_survives_missing_fields():
    assert pipeline.slugify({}) == "Company_Role"


def test_paths_land_in_the_workspace_folders():
    yaml_path, pdf_path = pipeline.paths_for("Acme_Engineer")
    assert yaml_path.parent == cfg.RESUMES_DIR
    assert pdf_path.parent == cfg.PDF_DIR
    assert yaml_path.name == "Candidate_Name_Acme_Engineer_CV.yaml"
    assert pdf_path.name == "Candidate_Name_Acme_Engineer_CV.pdf"


# ── project ordering ────────────────────────────────────────────────
def test_projects_sort_newest_first():
    shuffled = fx.mutate(lambda c: c["projects"].reverse())
    names = [p["name"] for p in pipeline.sort_projects_in_content(shuffled)["projects"]]
    assert names[0].startswith("Healthonyx")     # 2026-01
    assert names[-1] == "ClusterWatch"           # 2024-09


def test_core_projects_are_not_pinned_to_the_top():
    """Core projects sort by date like everything else, per AGENTS.md."""
    def bump(c):
        for p in c["projects"]:
            if p["name"] == "TritonKernels":
                p["start_date"], p["end_date"] = "2026-01", "2026-01"
            if p["name"].startswith("Healthonyx"):
                p["start_date"], p["end_date"] = "2024-01", "2024-04"
    names = [p["name"] for p in pipeline.sort_projects_in_content(fx.mutate(bump))["projects"]]
    assert names[-1].startswith("Healthonyx")


def test_sorting_is_stable_when_already_ordered():
    before = [p["name"] for p in fx.VALID_CONTENT["projects"]]
    after = [p["name"] for p in pipeline.sort_projects_in_content(fx.content())["projects"]]
    assert before == after


def test_sorting_tolerates_malformed_dates():
    broken = fx.mutate(lambda c: c["projects"][3].update(start_date="whenever"))
    assert len(pipeline.sort_projects_in_content(broken)["projects"]) == 6


# ── gate reporting ──────────────────────────────────────────────────
def _result(**gate_overrides):
    gates = {
        "page_fill_ok": True, "page_count_ok": True, "spacing_ok": True,
        "soundness_ok": True, "match_ok": True, "build_match_ok": True,
        "rules_ok": True,
        "spacing_problems": [], "soundness_issues": [], "content_violations": [],
    }
    gates.update(gate_overrides)
    return {
        "match_score": 96.0,
        "layout": {"pages": 2, "page1_fill": 97.0},
        "gates": gates,
    }


def test_all_gates_green_reports_nothing_outstanding():
    assert pipeline.gate_summary(_result()) == []


# ── matching is two-stage: build ~85%, then the assessment lifts it ──
def test_a_healthy_first_build_is_not_reported_as_failing():
    """86% on a first build is exactly where a build should land."""
    r = _result(match_ok=False)          # under the 90% shipping floor
    r["match_score"] = 86.0
    assert pipeline.gate_summary(r, stage="build") == []


def test_a_first_build_under_the_build_target_says_the_assessment_will_lift_it():
    r = _result(match_ok=False)
    r["match_score"] = 82.0
    out = " ".join(pipeline.gate_summary(r, stage="build"))
    assert "under the 85% build target" in out
    assert "past 90%" in out


def test_a_first_build_under_the_build_floor_asks_for_a_rebuild():
    r = _result(match_ok=False, build_match_ok=False)
    r["match_score"] = 74.0
    out = " ".join(pipeline.gate_summary(r, stage="build"))
    assert "below the 80% first-build floor" in out


def test_a_revised_resume_is_held_to_the_shipping_floor():
    """The same 86% that passes as a build fails once it has been revised."""
    r = _result(match_ok=False)
    r["match_score"] = 86.0
    out = " ".join(pipeline.gate_summary(r, stage="revised"))
    assert "below the 90% shipping floor" in out


def test_page_overflow_is_reported():
    r = _result(page_count_ok=False)
    r["layout"]["pages"] = 3
    assert "hard cap is 2" in " ".join(pipeline.gate_summary(r))


def test_fill_outside_the_window_is_reported():
    r = _result(page_fill_ok=False)
    r["layout"]["page1_fill"] = 99.4
    assert "99.4%, outside the required" in " ".join(pipeline.gate_summary(r))


def test_low_match_is_reported_against_the_floor():
    r = _result(match_ok=False)
    r["match_score"] = 81.0
    assert "below the 90% shipping floor" in " ".join(
        pipeline.gate_summary(r, stage="revised")
    )


def test_surviving_rule_violations_reach_the_user():
    """A violation the repair loop could not fix must not be silently swallowed."""
    r = _result(rules_ok=False, content_violations=["Core project 'Causica' is missing."])
    out = " ".join(pipeline.gate_summary(r))
    assert "survived the repair rounds" in out and "Causica" in out


def test_soundness_failure_is_reported():
    r = _result(soundness_ok=False, soundness_issues=["a", "b"])
    assert "reported 2 issue(s)" in " ".join(pipeline.gate_summary(r))


# ── repair loop ─────────────────────────────────────────────────────
def test_repair_loop_returns_immediately_when_content_is_clean(monkeypatch):
    from lumen_bridge import llm
    monkeypatch.setattr(llm, "ask_json", lambda *a, **k: pytest.fail("should not call the model"))
    content, leftover = pipeline.repair_loop(fx.JOB, fx.content(), lambda *_: None)
    assert leftover == []


def test_repair_loop_feeds_violations_back_and_stops_when_fixed(monkeypatch):
    from lumen_bridge import llm
    seen = []

    def fake(system, user, retries=3):
        seen.append(user)
        return fx.content()                       # model returns a clean object

    monkeypatch.setattr(llm, "ask_json", fake)
    broken = fx.mutate(lambda c: c["achievements"].pop())
    content, leftover = pipeline.repair_loop(fx.JOB, broken, lambda *_: None)

    assert len(seen) == 1
    assert "RULE VIOLATIONS TO FIX" in seen[0]
    assert leftover == []


def test_repair_loop_gives_up_after_the_configured_rounds(monkeypatch):
    from lumen_bridge import llm
    calls = []

    def stubborn(system, user, retries=3):
        calls.append(user)
        return fx.mutate(lambda c: c["achievements"].pop())   # never fixes it

    monkeypatch.setattr(llm, "ask_json", stubborn)
    _, leftover = pipeline.repair_loop(
        fx.JOB, fx.mutate(lambda c: c["achievements"].pop()), lambda *_: None)

    assert len(calls) == cfg.MAX_REPAIR_ROUNDS
    assert leftover, "unfixed violations must be returned, not swallowed"


# ── match scoring helpers ───────────────────────────────────────────
def test_gaps_become_actionable_repair_instructions():
    assessment = {
        "required": [{"item": "Kubernetes in production", "verdict": "missing", "evidence": ""}],
        "preferred": [],
        "gaps": [{"gap": "No on-call evidence", "fixable": True, "fix": "Add incident response"}],
        "unsubstantiated_claims": ["Kafka"],
        "hedge_phrases": ["exposure to Terraform"],
    }
    out = " ".join(match_score.gaps_as_instructions(assessment))
    assert "Kubernetes in production" in out
    assert "Kafka" in out and "no backing bullet" in out
    assert "exposure to Terraform" in out
    assert "on-call" in out.lower()


def test_met_requirements_do_not_generate_busywork():
    assessment = {"required": [{"item": "Python", "verdict": "met", "evidence": "Skills"}],
                  "preferred": [], "gaps": [], "unsubstantiated_claims": [], "hedge_phrases": []}
    assert match_score.gaps_as_instructions(assessment) == []


def test_a_model_supplied_percentage_is_ignored(monkeypatch):
    """The model reported a plausible number instead of running the arithmetic,
    so repeat scores of an unchanged resume drifted 90-95. The percentage is
    now computed from the verdicts and anything the model sends is discarded."""
    from lumen_bridge import llm
    monkeypatch.setattr(llm, "ask_json", lambda *a, **k: {
        "overall_match": 12,  # nonsense; must not survive
        "required": [{"item": "Python", "verdict": "met", "evidence": "x"}],
    })
    assert match_score.score(fx.JOB, "cv: {}")["overall_match"] == 100.0


def test_score_fills_in_missing_sections(monkeypatch):
    from lumen_bridge import llm
    monkeypatch.setattr(llm, "ask_json", lambda *a, **k: {"overall_match": 90})
    out = match_score.score(fx.JOB, "cv: {}")
    for key in ("required", "preferred", "skills_checklist", "strengths", "gaps",
                "unsubstantiated_claims", "hedge_phrases"):
        assert out[key] == []


def _assessment(required=(), preferred=(), checklist=(), **extra):
    a = {"required": list(required), "preferred": list(preferred),
         "skills_checklist": list(checklist)}
    a.update(extra)
    return a


def _items(*verdicts):
    return [{"item": f"item {i}", "verdict": v, "evidence": ""}
            for i, v in enumerate(verdicts)]


def test_identical_verdicts_always_produce_an_identical_score():
    """The drift the user hit: same resume, same verdicts, different number."""
    a = _assessment(_items("met", "met", "partial"), _items("met"), _items("partial"))
    assert len({match_score.compute_match(a) for _ in range(20)}) == 1


def test_all_met_is_a_hundred_and_all_missing_is_zero():
    assert match_score.compute_match(_assessment(_items("met"), _items("met"), _items("met"))) == 100.0
    assert match_score.compute_match(
        _assessment(_items("missing"), _items("missing"), _items("missing"))) == 0.0


def test_adding_evidence_never_lowers_the_score():
    """Monotonicity: upgrading any single verdict must not move the score down."""
    prev = -1.0
    for verdict in ("missing", "unsupported", "partial", "met"):
        now = match_score.compute_match(
            _assessment(_items(verdict, "missing"), _items("partial"), _items("missing")))
        assert now >= prev, f"score fell when a required item improved to {verdict}"
        prev = now


def test_required_outweighs_preferred_and_checklist():
    only_required = _assessment(_items("met"), _items("missing"), _items("missing"))
    only_extras = _assessment(_items("missing"), _items("met"), _items("met"))
    assert match_score.compute_match(only_required) > match_score.compute_match(only_extras)


def test_a_posting_with_no_preferred_section_is_not_penalised():
    """Weights renormalise over the sections a posting actually has, so a JD
    with no preferred block does not silently forfeit its 25 points."""
    assert match_score.compute_match(_assessment(_items("met"), (), _items("met"))) == 100.0
    assert match_score.compute_match(_assessment(_items("met"))) == 100.0


def test_an_empty_assessment_scores_zero_rather_than_crashing():
    assert match_score.compute_match(_assessment()) == 0.0
    assert match_score.compute_match({}) == 0.0


def test_depth_adjustment_snaps_to_a_legal_band():
    for raw, want in ((0, 0.0), (-4, -4.0), (-8, -8.0), (-12, -12.0),
                      (-3, -4.0), (-9, -8.0), (-30, -12.0), (-5, -4.0)):
        assert match_score.depth_adjustment({"depth_adjustment": raw}) == want


def test_a_positive_depth_adjustment_is_clamped_away():
    """The observed failure: an implied adjustment of +3.6 to +8.6, inflating
    the score above what the evidence supported. Depth can only ever penalise."""
    for raw in (1, 7.2, 8.6, 50):
        assert match_score.depth_adjustment({"depth_adjustment": raw}) == 0.0


def test_a_missing_or_junk_depth_adjustment_is_treated_as_zero():
    for raw in (None, "", "abc", {}, []):
        assert match_score.depth_adjustment({"depth_adjustment": raw}) == 0.0
    assert match_score.depth_adjustment({}) == 0.0


def test_depth_adjustment_lowers_the_final_score_by_its_band():
    full = _assessment(_items("met"), _items("met"), _items("met"))
    assert match_score.compute_match(full) == 100.0
    assert match_score.compute_match(dict(full, depth_adjustment=-8)) == 92.0


def test_the_score_never_leaves_the_zero_to_hundred_range():
    worst = _assessment(_items("missing"), _items("missing"), _items("missing"))
    assert match_score.compute_match(dict(worst, depth_adjustment=-12)) == 0.0


def test_unknown_verdict_strings_score_zero_rather_than_crashing():
    assert match_score.compute_match(_assessment([{"item": "x", "verdict": "maybe"}])) == 0.0
    assert match_score.compute_match(_assessment([{"item": "x"}])) == 0.0


def test_disposition_lines_carry_no_weight():
    """A JD's "passion for our mission" / "excitement to grow" lines cannot be
    evidenced by any resume. Scoring them cost a resume that met every single
    technical requirement 10 points for not asserting enthusiasm."""
    capability_only = _assessment(_items("met"), (), _items("met"))
    with_dispositions = dict(capability_only,
                             dispositions=_items("partial", "partial", "missing"))
    assert match_score.compute_match(with_dispositions) == \
        match_score.compute_match(capability_only) == 100.0


def test_dispositions_never_become_repair_instructions():
    """The only 'fix' for a missing passion statement is filler, which this
    workspace bans - so a disposition must not generate repair work."""
    out = match_score.gaps_as_instructions(_assessment(
        dispositions=[{"item": "A passion for our mission", "verdict": "missing",
                       "evidence": "nothing speaks to it"}],
        gaps=[], unsubstantiated_claims=[], hedge_phrases=[]))
    assert out == []


def test_dispositions_are_still_reported():
    """Unscored is not unreported - the walk-every-line-item rule still holds."""
    report = match_score.format_report(_assessment(
        _items("met"),
        dispositions=[{"item": "Curiosity and willingness to take risks",
                       "verdict": "met", "evidence": "Retry-policy experiment"}]))
    assert "Culture fit (reported, not scored)" in report
    assert "Curiosity and willingness to take risks" in report


def test_a_second_person_qualifications_list_still_scores():
    """A posting written as "You have X / Are fluent in Y" must not be discarded.

    The model reads that phrasing as a list of traits and files the whole
    qualifications section under `dispositions`, which is unscored - so the
    assessment carries no scoreable item, `is_scoreable` reports an empty reply,
    and a fully built resume is thrown away. Reproduced deterministically on
    three OpenAI postings; 27% of Ashby-sourced builds failed this way.
    """
    a = _assessment(
        [], (), (),
        dispositions=[
            {"item": "Have hands-on production experience with differential privacy",
             "verdict": "met", "evidence": "DP Audit Suite"},
            {"item": "Are fluent in modern deep-learning stacks (PyTorch/JAX)",
             "verdict": "met", "evidence": "skills row"},
            {"item": "Enjoy working alongside kind, curious people",
             "verdict": "met", "evidence": "nothing speaks to it"},
        ])
    assert not match_score.is_scoreable(a)

    reclaimed = match_score.reclaim_capability_dispositions(a)
    assert reclaimed == 2                      # the two capability lines
    assert match_score.is_scoreable(a)
    assert len(a["dispositions"]) == 1         # the genuine attitude line stays
    assert "kind, curious people" in a["dispositions"][0]["item"]
    assert match_score.compute_match(a) == 100.0


def test_reclaiming_leaves_a_normal_assessment_untouched():
    """It is a rescue, not a reclassification - while there is anything real to
    score, the model's own split is respected and fluff stays unscored."""
    a = _assessment(
        [{"item": "Experience with React", "verdict": "met", "evidence": "x"}],
        (), (),
        dispositions=[{"item": "Are fluent in PyTorch", "verdict": "met",
                       "evidence": "y"}])
    assert match_score.reclaim_capability_dispositions(a) == 0
    assert len(a["dispositions"]) == 1


def test_score_fills_in_the_dispositions_key(monkeypatch):
    from lumen_bridge import llm
    monkeypatch.setattr(llm, "ask_json", lambda *a, **k: {})
    assert match_score.score(fx.JOB, "cv: {}")["dispositions"] == []


def test_attitude_lines_left_in_required_are_moved_out():
    """The model intermittently files a disposition under BOTH required and
    dispositions, so it gets scored anyway - one Redfin run came out 74%
    instead of 89% exactly that way. Code enforces the split."""
    a = _assessment(
        [{"item": "Experience with React", "verdict": "met", "evidence": "x"},
         {"item": "A passion for our mission", "verdict": "missing", "evidence": ""},
         {"item": "Excitement to grow leadership skills", "verdict": "partial", "evidence": ""},
         {"item": "Curiosity and a willingness to take risks", "verdict": "partial", "evidence": ""}])
    match_score.split_dispositions(a)
    assert [i["item"] for i in a["required"]] == ["Experience with React"]
    assert len(a["dispositions"]) == 3
    assert match_score.compute_match(a) == 100.0


def test_a_capability_line_using_motivational_words_keeps_its_weight():
    """"Passion for ML plus 3 years of PyTorch" is a real requirement wearing
    motivational clothes - moving it would be score inflation."""
    for item in ("Passion for ML with 3+ years of experience in PyTorch",
                 "Enthusiasm for distributed systems and knowledge of Kafka",
                 "Familiarity with Java, Spring, Hibernate, and Postgres"):
        assert not match_score._is_disposition(item), item


def test_plain_capability_lines_are_never_treated_as_dispositions():
    for item in ("Experience with React", "5 years building REST APIs",
                 "Postgres", "Full-stack development", "Kubernetes"):
        assert not match_score._is_disposition(item), item


def test_disposition_detection_catches_the_common_phrasings():
    for item in ("A passion for our mission", "You are excited to grow",
                 "You're curious and a life-long learner",
                 "You love beautiful, simple user interfaces",
                 "When you disagree, you disagree constructively",
                 "You live and breathe a culture of service"):
        assert match_score._is_disposition(item), item


def test_moving_a_disposition_does_not_duplicate_one_already_listed():
    a = _assessment([{"item": "A passion for our mission", "verdict": "missing"}],
                    dispositions=[{"item": "A passion for our mission", "verdict": "missing"}])
    match_score.split_dispositions(a)
    assert len(a["dispositions"]) == 1


def test_the_split_covers_preferred_and_checklist_too():
    a = _assessment((), [{"item": "A passion for real estate", "verdict": "missing"}],
                    [{"item": "Constructive disagreement", "verdict": "partial"}])
    match_score.split_dispositions(a)
    assert a["preferred"] == [] and a["skills_checklist"] == []
    assert len(a["dispositions"]) == 2


def test_verdicts_are_matched_case_insensitively():
    assert match_score.compute_match(_assessment([{"item": "x", "verdict": "MET"}])) == 100.0


def test_free_tier_closure_offered_for_preferred_and_checklist_gaps():
    """A cloud/infra gap gets the free-tier build path wherever it appears, not
    just under Required - GCP surfaced as a checklist item and was refused."""
    assessment = {
        "required": [],
        "preferred": [{"item": "Exposure to GCP", "verdict": "missing", "evidence": ""}],
        "skills_checklist": [{"item": "GCP", "verdict": "missing", "evidence": ""}],
        "gaps": [], "unsubstantiated_claims": [], "hedge_phrases": [],
    }
    out = match_score.gaps_as_instructions(assessment)
    assert len(out) == 2
    for line in out:
        assert "free tier" in line
        assert "Never fabricate." in line


def test_unsupported_preferred_items_are_not_silently_dropped():
    """'unsupported' used to fall through for preferred items - only 'missing'
    was handled - so a half-evidenced preferred skill produced no repair."""
    assessment = {
        "required": [],
        "preferred": [{"item": "Spark", "verdict": "unsupported", "evidence": ""}],
        "skills_checklist": [],
        "gaps": [], "unsubstantiated_claims": [], "hedge_phrases": [],
    }
    out = match_score.gaps_as_instructions(assessment)
    assert len(out) == 1 and "Spark" in out[0]


def test_breadth_partials_generate_no_repair_work():
    """A partial on a preferred or checklist item is honest breadth, not a defect.

    Instructing the model to upgrade every one of these is how a mention gets
    inflated into a claim, and half weight for real half-knowledge is the honest
    score. Required partials are handled separately - see the test below.
    """
    assessment = {
        "required": [{"item": "Python", "verdict": "met", "evidence": "Skills"}],
        "preferred": [{"item": "Docker", "verdict": "partial", "evidence": "Skills"}],
        "skills_checklist": [{"item": "C++", "verdict": "partial", "evidence": "Coursework"}],
        "gaps": [], "unsubstantiated_claims": [], "hedge_phrases": [],
    }
    assert match_score.gaps_as_instructions(assessment) == []


def test_required_partials_are_repairable():
    """A required line at half weight is where the missing points actually are.

    Withholding these left one 75% build with three instructions, none of which
    touched its real gap, so it could only drift upward over many rounds. The
    instruction asks for the backing work to be named, not invented.
    """
    assessment = {
        "required": [
            {"item": "Experience resolving production incidents across services",
             "verdict": "partial", "evidence": "Research Lab bullet"},
            {"item": "Go", "verdict": "met", "evidence": "Skills"},
        ],
        "preferred": [], "skills_checklist": [],
        "gaps": [], "unsubstantiated_claims": [], "hedge_phrases": [],
    }
    out = match_score.gaps_as_instructions(assessment)
    assert len(out) == 1
    assert "production incidents" in out[0]
    assert "Research Lab bullet" in out[0]          # tells the model what already counts
    assert "Never fabricate" in out[0]


def test_structural_requirements_are_scored_but_never_sent_to_the_model():
    """Credentials and tenure count against the score and stay out of repair.

    A rewrite cannot produce publications, a PhD or a fourth year of industry
    experience. Handing them over as gaps to "close honestly" leaves only two
    routes - fabricate, or restate existing work in inflated terms - so they are
    reported as an honest ceiling instead. One 60% build spent every round it
    had being told to demonstrate conference papers and a CTF track record.
    """
    assessment = {
        "required": [
            {"item": "2+ years of industry ML experience", "verdict": "partial",
             "evidence": "internship"},
            {"item": "Publications at top ML conferences", "verdict": "missing",
             "evidence": "none"},
            {"item": "Python", "verdict": "partial", "evidence": "Skills"},
        ],
        "preferred": [], "skills_checklist": [],
        "gaps": [{"gap": "No demonstrated CTF/bug bounty track record",
                  "fixable": True, "fix": "compete in CTFs"}],
        "unsubstantiated_claims": [], "hedge_phrases": [],
    }
    out = match_score.gaps_as_instructions(assessment)
    # Python, plus the ML line - "2+ years of industry ML experience" names a
    # real capability, so it is handed over FOR THE ML and explicitly not for
    # the years. Publications and the CTF record stay out: nothing honest closes
    # them. Blocking every line that mentions years is what left Manulife with
    # one instruction for nine unmet requirements.
    assert len(out) == 2, out
    assert any("Python" in o for o in out)
    ml = [o for o in out if "ML experience" in o]
    assert ml and "never the duration" in ml[0]
    assert not any("Publications" in o or "CTF" in o for o in out)

    blockers = match_score.structural_gaps(assessment)
    assert any("Publications" in b for b in blockers)
    # The ML line is NOT reported as a blocker: it is closable, and it was
    # handed to the generator above. Only what nothing honest can close is a
    # ceiling worth showing the reader.
    assert not any("ML experience" in b for b in blockers)

    # "2+ years of industry ML experience" names a real capability, so it keeps
    # its weight. A BARE tenure bar is reported but marked as costing nothing,
    # because the scraper only admits postings whose minimum is within reach.
    bare = match_score.structural_gaps({"required": [
        {"item": "5+ years of professional experience", "verdict": "missing"}]})
    assert bare and all("[not scored]" in b for b in bare)
    assert not any("Publications" in b and "[not scored]" in b for b in blockers)

    # Publications still cost the resume its points: no filter removes them.
    assert match_score.compute_match(assessment) < 60


# ── the score measures content, not bars the scraper already cleared ──
def test_a_tenure_requirement_does_not_cost_the_resume_points():
    """The scraper only admits postings whose minimum years are within reach, so
    scoring "5+ years: missing" docks the resume for the very criterion the job
    was selected for passing."""
    content_only = _assessment([{"item": "Python", "verdict": "met"}])
    with_tenure = _assessment([
        {"item": "Python", "verdict": "met"},
        {"item": "5+ years of backend experience", "verdict": "missing"},
    ])
    assert match_score.compute_match(with_tenure) == match_score.compute_match(content_only) == 100.0


def test_unmeetable_bars_are_excluded_from_the_score():
    """Only bars that CANNOT be met are excluded.

    A doctorate, a security clearance and US citizenship are unreachable for
    this candidate no matter how the resume is written, so scoring them would
    cap every defence-sector posting below its true content fit.
    """
    for line in ("PhD in Computer Science", "Active TS/SCI security clearance",
                 "Must be a US citizen"):
        a = _assessment([{"item": "Python", "verdict": "met"},
                         {"item": line, "verdict": "missing"}])
        assert match_score.compute_match(a) == 100.0, line


def test_degree_requirements_are_scored_because_they_are_met():
    """A degree line is NOT an unmeetable bar and must stay in the score.

    This test previously asserted the opposite, grouping degrees with clearance
    and citizenship. That was wrong: the candidate holds a completed bachelor's
    AND a master's, so "Bachelor's degree required" is a requirement genuinely
    MET - the master's satisfies it, being strictly higher. Excluding it hid a
    line that should have counted in the candidate's favour, and a `missing`
    verdict on one is a real signal worth seeing rather than something to
    silently drop.
    """
    for line in ("Bachelor's degree in Engineering",
                 "Master's degree in Computer Science"):
        met = _assessment([{"item": "Python", "verdict": "met"},
                           {"item": line, "verdict": "met"}])
        assert match_score.compute_match(met) == 100.0, line

        missing = _assessment([{"item": "Python", "verdict": "met"},
                               {"item": line, "verdict": "missing"}])
        assert match_score.compute_match(missing) == 50.0, line


def test_publications_and_staff_seniority_are_still_scored():
    """No filter removes these, so hiding them would inflate the percentage into
    a number that no longer describes the fit."""
    for line in ("Publications at top ML conferences",
                 "Track record in competitive CTF",
                 "Experience as a staff engineer"):
        a = _assessment([{"item": "Python", "verdict": "met"},
                         {"item": line, "verdict": "missing"}])
        assert match_score.compute_match(a) == 50.0, line


def test_a_section_of_nothing_but_gating_lines_does_not_read_as_zero():
    """Every line excluded must leave the section empty, not scored 0/0 - the
    difference between "nothing to judge" and "matched nothing"."""
    a = _assessment(
        [{"item": "8+ years of experience", "verdict": "missing"},
         {"item": "PhD required", "verdict": "missing"}],
        [{"item": "Go", "verdict": "met"}],
    )
    assert match_score.compute_match(a) == 100.0


def test_a_tenure_bar_that_also_names_a_technology_is_still_scored():
    """The Stripe failure: every requirement was phrased "2 years of experience
    developing X using Python, Java". Treating the years phrase as decisive
    discarded six genuinely MET content requirements and scored the resume 0."""
    stripe = _assessment([
        {"item": "2 years of experience developing software solutions using "
                 "Python, Java or Go", "verdict": "met"},
        {"item": "2 years of experience designing and maintaining scalable "
                 "distributed systems", "verdict": "met"},
    ])
    assert match_score.compute_match(stripe) == 100.0

    gap = _assessment([{"item": "Python", "verdict": "met"},
                       {"item": "3+ years of Kubernetes", "verdict": "missing"}])
    assert match_score.compute_match(gap) == 50.0, "a named technology is closable"


def test_only_a_bare_tenure_bar_is_waived():
    bare = ("5+ years of professional software engineering experience",
            "Minimum 8 years of relevant industry experience",
            "At least 3 years of hands-on development experience")
    for line in bare:
        assert match_score.is_gating(line), line
    for line in ("4+ years with Kafka and Spark", "2 years of experience in Rust"):
        assert not match_score.is_gating(line), line


def test_gating_lines_are_not_handed_back_as_repair_instructions():
    a = _assessment([{"item": "8+ years of experience", "verdict": "missing"}],
                    gaps=[], unsubstantiated_claims=[], hedge_phrases=[])
    assert match_score.gaps_as_instructions(a) == []


def test_report_survives_a_model_reply_missing_the_checklist():
    """Older cached assessments have no skills_checklist key at all."""
    legacy = {"overall_match": 92.0,
              "required": [{"item": "Python", "verdict": "met", "evidence": "Skills"}]}
    assert match_score.gaps_as_instructions(legacy) == []
    assert "Match: 92%" in match_score.format_report(legacy)


def test_score_strips_the_jd_header_before_scoring(monkeypatch):
    """The scorer must never see the verbatim JD twice.

    Every shipped YAML carries the full posting as comments above `cv:`
    (emitter.jd_header). Sending that whole file as "the candidate's resume"
    let the model mistake JD-only terms (AliCloud, PyTorch - named in the
    posting, never claimed by the candidate) for content it needed to back
    with evidence, producing bogus "unsubstantiated claim" findings.
    """
    from lumen_bridge import llm
    seen: dict = {}

    def fake(system, prompt):
        seen["prompt"] = prompt
        return {"overall_match": 90}

    monkeypatch.setattr(llm, "ask_json", fake)
    yaml_with_header = (
        "# Role: Software Engineer\n"
        "#\n"
        "# ── Job description (verbatim) ──\n"
        "# Familiar with AliCloud, PyTorch, MXNet\n"
        "\n"
        "cv:\n"
        "  sections:\n"
        "    skills: []\n"
    )
    match_score.score(fx.JOB, yaml_with_header)
    assert "AliCloud" not in seen["prompt"]
    assert "cv:" in seen["prompt"]


def test_strip_jd_header_is_a_no_op_when_there_is_no_header():
    assert match_score._strip_jd_header("cv:\n  sections: {}\n").startswith("cv:")


def test_report_walks_every_line_item():
    report = match_score.format_report({
        "overall_match": 92,
        "required": [{"item": "Go or C++", "verdict": "met", "evidence": "Skills row"},
                     {"item": "Kubernetes", "verdict": "missing", "evidence": "nothing"}],
        "preferred": [{"item": "PyTorch", "verdict": "met", "evidence": "TritonKernels"}],
        "strengths": [], "gaps": [], "unsubstantiated_claims": [], "hedge_phrases": [],
    })
    assert "Match: 92%" in report
    assert "Go or C++" in report and "Kubernetes" in report and "PyTorch" in report
    assert "[missing]" in report and "[met]" in report
