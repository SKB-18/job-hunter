"""End-to-end generate and revise, with the model stubbed.

Covers what only breaks when the pieces run together: the workspace gates on a
real rendered file, the assessment loop, revision history, and the guarantee
that a build never disturbs the hand-built resumes around it.

A full build renders dozens of PDFs, so the shared builds are module-scoped:
generate once, revise once, then assert against those. Tests that need their own
build say so and stay few.
"""
from __future__ import annotations

import copy
import sqlite3

import pytest

from lumen_bridge import config as cfg
from lumen_bridge import generate, llm, pipeline, revise, store, validators
from lumen_bridge.tests import fixtures as fx

pytestmark = pytest.mark.slow

JOB = {**fx.JOB, "company": "PyTestCorp", "title": "Platform Engineer"}
SLUG = pipeline.slugify(JOB)

ASSESSMENT = """- Summary undersells the distributed-systems angle the JD leads with.
- Kubernetes appears in Skills with no backing bullet.
- Drop the achievements section, it wastes space."""

REVISED_SUMMARY = (
    "Engineer focused on **distributed systems** and **ML infrastructure**, with "
    "**PyTorch** and **Triton** kernel work, **LLM** serving, and measured latency "
    "and throughput tuning in **Go**, **Python** and **C++**."
)


# ── stub model ──────────────────────────────────────────────────────
class Model:
    """Routes on prompt shape, the way the real deployment would answer."""

    # The scorer no longer reports a percentage - match_score computes it from
    # the verdicts - so a round is described by the verdicts it returns.
    # "gap" leaves Kubernetes unevidenced, "clean" has it closed.
    def __init__(self, rounds=("gap", "clean")):
        self.rounds = list(rounds)
        self.calls: list[str] = []

    def __call__(self, system, user, retries=3):
        if "SENIOR RECRUITER ASSESSMENT" in user:
            self.calls.append("revise")
            # The reviser returns EDIT OPERATIONS, not a replacement resume.
            return {
                "edits": [{"op": "replace_summary", "value": REVISED_SUMMARY}],
                "applied": ["Led the summary with distributed systems."],
                "rejected": [{"suggestion": "Drop the achievements section",
                              "reason": "Achievements are mandatory on every role resume."}],
            }
        if "EXISTING RESUME TO RETARGET" in user:
            self.calls.append("retarget")
            return {"edits": [], "applied": [], "rejected": []}
        if "CANDIDATE RESUME (RenderCV YAML" in user:
            self.calls.append("score")
            has_gap = (self.rounds.pop(0) if self.rounds else "clean") == "gap"
            return {
                "required": [{"item": "Python, Go, or C++", "verdict": "met",
                              "evidence": "Skills row and TritonKernels bullets"}],
                "preferred": [
                    {"item": "Kubernetes",
                     "verdict": "missing" if has_gap else "met",
                     "evidence": "none" if has_gap else "ClusterWatch orchestration"},
                    {"item": "Distributed training", "verdict": "partial",
                     "evidence": "Multi-GPU benchmarking only"},
                ],
                "strengths": ["GPU kernel work maps to model serving"],
                "gaps": ([{"gap": "No Kubernetes evidence", "fixable": True,
                           "fix": "Add orchestration to ClusterWatch"}] if has_gap else []),
                "unsubstantiated_claims": [], "hedge_phrases": [],
            }
        if "RULE VIOLATIONS TO FIX" in user:
            self.calls.append("repair")
            return copy.deepcopy(fx.VALID_CONTENT)
        self.calls.append("tailor")
        return copy.deepcopy(fx.VALID_CONTENT)


def quiet(*_):
    pass


def _wipe():
    yaml_path, pdf_path = pipeline.paths_for(SLUG)
    yaml_path.unlink(missing_ok=True)
    pdf_path.unlink(missing_ok=True)
    conn = sqlite3.connect(str(cfg.DB_PATH))
    conn.execute("DELETE FROM resumes WHERE slug = ?", (SLUG,))
    conn.execute("DELETE FROM revisions WHERE slug = ?", (SLUG,))
    conn.commit()
    conn.close()


@pytest.fixture(scope="module", autouse=True)
def isolate_from_the_workspace():
    """Retargeting reads 395 workspace resumes; reference has its own suite."""
    original = (cfg.BASE_RESUME_MODE, cfg.USE_REFERENCE_RESUMES)
    cfg.BASE_RESUME_MODE, cfg.USE_REFERENCE_RESUMES = "off", False
    _wipe()
    yield
    cfg.BASE_RESUME_MODE, cfg.USE_REFERENCE_RESUMES = original
    _wipe()


@pytest.fixture(scope="module")
def built(isolate_from_the_workspace):
    """One real build, shared by every assertion about generation."""
    model = Model()
    original = llm.ask_json
    llm.ask_json = model
    try:
        # A decoy this test owns, rather than a snapshot of the whole folder.
        # Watching every *.yaml also caught resumes a batch running in another
        # terminal legitimately rewrote mid-test, failing this for something
        # generate_resume never touched. The decoy carries a name no build will
        # ever produce, so if its bytes change, generate_resume really did stray
        # outside its own slug - which is the only thing this test asserts.
        decoy = cfg.RESUMES_DIR / "Candidate_Name_ZZTestDecoy_DoNotBuild_CV.yaml"
        decoy.write_bytes(b"# hand-built decoy; generate() must not touch this\n")
        others = {decoy: decoy.read_bytes()}
        base_pdf = cfg.PDF_DIR / "Candidate_Name_CV.pdf"
        base_mtime = base_pdf.stat().st_mtime if base_pdf.exists() else None

        result = generate.generate_resume(JOB, log=quiet)
        return {"result": result, "model": model, "others": others,
                "base_mtime": base_mtime, "base_pdf": base_pdf}
    finally:
        llm.ask_json = original


@pytest.fixture(scope="module")
def revised(built):
    """One real revision on top of that build."""
    model = Model(rounds=("clean",))
    original = llm.ask_json
    llm.ask_json = model
    try:
        before = copy.deepcopy(built["result"]["content"])
        result = revise.revise_resume(SLUG, ASSESSMENT, log=quiet)
        return {"result": result, "before": before, "model": model}
    finally:
        llm.ask_json = original


# ── generation ──────────────────────────────────────────────────────
def test_generate_writes_both_deliverables(built):
    result = built["result"]
    yaml_path, pdf_path = pipeline.paths_for(SLUG)

    assert yaml_path.exists() and pdf_path.exists()
    assert result["yaml_path"] == str(yaml_path)
    assert result["pdf_path"] == str(pdf_path)
    assert yaml_path.parent.name == "resumes"
    assert "rendercv_output" in str(pdf_path)


def test_generate_passes_every_workspace_gate(built):
    gates = built["result"]["gates"]
    assert gates["soundness_ok"], gates["soundness_output"]
    assert gates["page_count_ok"] and gates["page_fill_ok"]
    # A first build is judged against the build floor, not the shipping floor:
    # the recruiter assessment is what carries it past 90%.
    assert gates["spacing_ok"] and gates["rules_ok"] and gates["build_match_ok"]
    assert built["result"]["outstanding"] == []


def test_generated_yaml_passes_the_workspace_soundness_checker(built):
    yaml_path, _ = pipeline.paths_for(SLUG)
    ok, output = validators.run_soundness_checker(yaml_path)
    assert ok, output


def test_generated_resume_is_within_the_page_cap(built):
    layout = built["result"]["layout"]
    assert layout["pages"] <= cfg.MAX_PAGES
    assert cfg.PAGE1_FILL_MIN < layout["page1_fill"] <= cfg.PAGE1_FILL_MAX


def test_generate_closes_gaps_and_lifts_the_score(built):
    # Round 1 leaves Kubernetes missing (78), round 2 closes it (93). Both are
    # computed from the verdicts, not reported by the model.
    assert built["result"]["match_score"] == 93
    assert built["model"].calls.count("score") == 2


def test_generate_persists_the_record(built):
    record = store.get_resume(SLUG)
    assert record["revision"] == 0
    assert record["match_score"] == 93
    assert record["company"] == "PyTestCorp"


def test_generate_does_not_disturb_hand_built_resumes(built):
    for path, content in built["others"].items():
        try:
            assert path.exists(), f"{path.name} was deleted"
            assert path.read_bytes() == content, f"{path.name} was modified"
        finally:
            path.unlink(missing_ok=True)


def test_generate_does_not_overwrite_the_shared_base_pdf(built):
    pdf = built["base_pdf"]
    now = pdf.stat().st_mtime if pdf.exists() else None
    assert now == built["base_mtime"]


# ── revision edits in place ─────────────────────────────────────────
def test_revise_applies_feedback_and_records_what_changed(revised):
    result = revised["result"]
    assert result["revision"] == 1
    assert result["applied"] == ["Led the summary with distributed systems."]
    assert result["match_before"] == 93
    assert result["edits_applied"] == ["Summary rewritten"]


def test_revise_edits_in_place_and_leaves_the_rest_alone(revised):
    """The whole point: a revision fixes this resume, it does not rewrite it."""
    before, after = revised["before"], revised["result"]["content"]
    assert after["summary"] == REVISED_SUMMARY
    assert after["summary"] != before["summary"]
    assert after["experience"] == before["experience"]
    assert after["projects"] == before["projects"]
    assert after["achievements"] == before["achievements"]
    assert after["skills"] == before["skills"]


def test_revise_reports_a_real_diff(revised):
    diff = revised["result"]["diff"]
    assert diff["changed"] == ["summary"]
    assert diff["bullets_untouched"] > 40


def test_revise_overwrites_the_same_files_not_a_new_version(revised):
    yaml_path, pdf_path = pipeline.paths_for(SLUG)
    assert revised["result"]["yaml_path"] == str(yaml_path)
    assert revised["result"]["pdf_path"] == str(pdf_path)
    assert len(list(cfg.RESUMES_DIR.glob("*PyTestCorp*"))) == 1


def test_revise_refuses_suggestions_that_break_the_rulebook(revised):
    refused = " ".join(r["suggestion"] + r["reason"] for r in revised["result"]["rejected"])
    assert "achievements" in refused.lower()


def test_revise_keeps_the_resume_compliant(revised):
    result = revised["result"]
    assert result["outstanding"] == []
    assert result["gates"]["soundness_ok"] and result["gates"]["page_fill_ok"]
    assert len(result["content"]["projects"]) == cfg.PROJECT_COUNT


def test_revise_never_drops_the_core_projects(revised):
    names = " ".join(p["name"] for p in revised["result"]["content"]["projects"]).lower()
    for core in cfg.CORE_PROJECTS:
        assert core.lower() in names


def test_revise_logs_history(revised):
    history = store.revision_history(SLUG)
    assert history[0]["revision"] == 1
    assert history[0]["assessment"] == ASSESSMENT
    assert store.get_resume(SLUG)["revision"] >= 1


def test_revise_reuses_the_original_job_description(revised):
    yaml_path, _ = pipeline.paths_for(SLUG)
    assert JOB["description"].splitlines()[0] in yaml_path.read_text(encoding="utf-8")


# ── error paths (no rendering needed) ───────────────────────────────
def test_revise_rejects_an_empty_assessment(built):
    with pytest.raises(ValueError, match="empty"):
        revise.revise_resume(SLUG, "   ", log=quiet)


def test_revise_rejects_an_unknown_slug():
    with pytest.raises(revise.UnknownResume, match="Generate it first"):
        revise.revise_resume("PyTest_NeverBuilt", ASSESSMENT, log=quiet)


def test_revise_fails_loudly_when_the_model_returns_no_edits(built, monkeypatch):
    """Silently returning the resume unchanged would look like a successful fix."""
    monkeypatch.setattr(llm, "ask_json",
                        lambda system, user, retries=3: {"edits": [], "applied": [],
                                                         "rejected": []})
    with pytest.raises(RuntimeError, match="no edit operations"):
        revise.revise_resume(SLUG, ASSESSMENT, log=quiet)


def test_batch_skips_jobs_without_a_description(monkeypatch):
    monkeypatch.setattr(llm, "ask_json", Model())
    results = generate.generate_batch(
        [{**JOB, "description": ""}, {**JOB, "description": "   "}], log=quiet)
    assert results == []


def test_batch_survives_a_failing_job(monkeypatch):
    """One bad job must not abort the rest of the batch."""
    def boom(system, user, retries=3):
        raise RuntimeError("model exploded")

    monkeypatch.setattr(llm, "ask_json", boom)
    assert generate.generate_batch([JOB], log=quiet) == []


def test_batch_builds_a_slug_once_however_many_postings_share_it(monkeypatch):
    """Two postings that slugify the same share one YAML and one PDF.

    Boards list the same role separately per location, so a batch routinely
    contains several jobs with one company and one title. Building them
    concurrently had them writing the same two files at the same time, which
    surfaced as PermissionError (the file is held open) and EmptyFileError (it
    is read back half-written). The second build could never have produced a
    distinct artefact anyway - it only overwrites the first.
    """
    built: list[str] = []

    def record(job, log=None, base=None):
        built.append(pipeline.slugify(job))
        return {"slug": pipeline.slugify(job), "match_score": 90.0}

    monkeypatch.setattr(generate, "generate_resume", record)

    same_role = [
        {**JOB, "url": "https://example.com/a", "location": "New York, NY"},
        {**JOB, "url": "https://example.com/b", "location": "Austin, TX"},
        {**JOB, "url": "https://example.com/c", "location": "Remote"},
    ]
    # rebuild=True because this test is about SLUG COLLAPSING, not about the
    # skip-if-already-built guard. Earlier tests in this module persist the same
    # slug, so without it the batch would skip all three and the assertion would
    # pass for the wrong reason - proving the guard works rather than the
    # collapsing.
    results = generate.generate_batch(same_role, log=quiet, rebuild=True)

    assert len(built) == 1, f"built the same slug {len(built)} times: {built}"
    assert len(results) == 1


def test_batch_still_builds_genuinely_different_postings(monkeypatch):
    """Collapsing must key on the slug, not on the company."""
    built: list[str] = []

    def record(job, log=None, base=None):
        built.append(pipeline.slugify(job))
        return {"slug": pipeline.slugify(job), "match_score": 90.0}

    monkeypatch.setattr(generate, "generate_resume", record)

    results = generate.generate_batch(
        [{**JOB, "title": "Backend Engineer"},
         {**JOB, "title": "Data Engineer"}], log=quiet)

    assert len(built) == 2 and len(set(built)) == 2
    assert len(results) == 2
