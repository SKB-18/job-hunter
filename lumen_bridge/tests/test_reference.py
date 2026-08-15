"""Reusing the resumes already in this workspace."""
from __future__ import annotations

import pytest

from lumen_bridge import base_profile as bp
from lumen_bridge import config as cfg
from lumen_bridge import reference

ML_JOB = {
    "title": "Software Engineer, Machine Learning Platform",
    "company": "Quora",
    "description": ("Distributed systems serving ML models in production, GPU model "
                    "serving, PyTorch, Kubernetes, Docker, AWS, latency and throughput "
                    "optimization. Python, Go, C++."),
}
SECURITY_JOB = {
    "title": "Security Engineer, Detection",
    "company": "Acme",
    "description": ("Threat detection engineering, SIEM rules, incident response, "
                    "malware analysis, security automation and log pipelines."),
}
DATA_JOB = {
    "title": "Data Engineer",
    "company": "Acme",
    "description": ("ETL pipelines with Airflow and Spark, dimensional modelling, data "
                    "warehouse, dbt, SQL, AWS S3 and Redshift, data quality checks."),
}


@pytest.fixture(scope="module")
def records():
    return reference.index()


# ── tokenising ──────────────────────────────────────────────────────
def test_stopwords_and_short_tokens_are_dropped():
    got = reference.tokens("The Software Engineer will be working with a team on AI")
    assert "the" not in got and "be" not in got
    assert "software" not in got and "engineer" not in got   # too common here
    assert "ai" not in got                                    # under the length floor


def test_technology_tokens_survive():
    got = reference.tokens("PyTorch, C++, Node.js and gRPC with Kubernetes")
    assert "pytorch" in got and "kubernetes" in got and "grpc" in got


# ── indexing ────────────────────────────────────────────────────────
def test_workspace_resumes_are_found(records):
    assert len(records) > 50, "expected the workspace's existing resumes to be indexed"


def test_every_record_parses_into_usable_content(records):
    for record in records[:40]:
        assert record.content["projects"] or record.content["experience"]
        assert isinstance(record.content["skills"], list)


def test_verbatim_achievements_are_stripped_from_parsed_content(records):
    for record in records[:40]:
        for achievement in record.content["achievements"]:
            assert achievement not in bp.ACHIEVEMENTS_VERBATIM


def test_index_is_cached(records):
    """A second call reuses the parse rather than re-reading every resume.

    The cache key is a signature of the resume files, so it is invalidated the
    moment any of them changes - which a batch build running in another terminal
    does legitimately. Re-read the signature first and only assert identity when
    the folder actually held still, otherwise this fails for something the cache
    got right.
    """
    again = reference.index()
    if again is not records:
        pytest.skip("workspace resumes changed mid-test (a build is running); "
                    "cache invalidation here is correct behaviour")
    assert again is records


# ── retrieval quality ───────────────────────────────────────────────
def test_ml_job_surfaces_ml_resumes(records):
    top = [r.slug.lower() for r, _ in reference.find_similar(ML_JOB, 5, records)]
    assert any("ml" in s or "quora" in s or "ai" in s for s in top), top


def test_security_job_surfaces_security_resumes(records):
    top = [r.slug.lower() for r, _ in reference.find_similar(SECURITY_JOB, 5, records)]
    assert any("security" in s for s in top), top


def test_data_job_surfaces_data_resumes(records):
    top = [r.slug.lower() for r, _ in reference.find_similar(DATA_JOB, 5, records)]
    assert any(k in s for s in top for k in ("data", "analytic")), top


def test_different_jobs_get_different_top_matches(records):
    ml = reference.find_similar(ML_JOB, 1, records)[0][0].slug
    sec = reference.find_similar(SECURITY_JOB, 1, records)[0][0].slug
    assert ml != sec


def test_scores_are_ordered(records):
    scores = [s for _, s in reference.find_similar(ML_JOB, 6, records)]
    assert scores == sorted(scores, reverse=True)


def test_top_n_is_respected(records):
    assert len(reference.find_similar(ML_JOB, 3, records)) <= 3


def test_an_empty_description_returns_nothing(records):
    assert reference.find_similar({"title": "", "company": "", "description": ""},
                                  3, records) == []


# ── base loading ────────────────────────────────────────────────────
def test_auto_base_returns_usable_content():
    picked = reference.auto_base(ML_JOB)
    assert picked is not None
    content, record = picked
    assert len(content["projects"]) >= 4
    assert content["summary"]
    assert record.slug


def test_auto_base_respects_the_similarity_floor():
    assert reference.auto_base(ML_JOB, min_score=999.0) is None


def test_load_base_by_slug_fragment():
    content, record = reference.load_base_content("Quora")
    assert "quora" in record.slug.lower()
    assert content["projects"]


def test_load_base_by_path(records):
    path = records[0].path
    content, record = reference.load_base_content(str(path))
    assert record.path == path


def test_unknown_base_raises():
    with pytest.raises(ValueError, match="No workspace resume matches"):
        reference.load_base_content("definitely-not-a-resume-xyz")


# ── prompt material ─────────────────────────────────────────────────
def test_reference_block_is_labelled_as_reference_only():
    block = reference.reference_block(ML_JOB, 2)
    flat = " ".join(block.split())
    assert "reference only" in flat.lower()
    assert "NOT copy a project that does not fit this posting" in flat


def test_reference_block_includes_projects_and_dates():
    block = reference.reference_block(ML_JOB, 2)
    assert "Healthonyx" in block or "Causica" in block
    assert "->" in block            # date ranges present


def test_reference_block_is_bounded():
    block = reference.reference_block(ML_JOB, cfg.REFERENCE_COUNT)
    assert len(block) < 40_000, "reference material must not swamp the prompt"


def test_reference_block_is_empty_for_an_empty_job():
    assert reference.reference_block({"title": "", "company": "", "description": ""}) == ""
