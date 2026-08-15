"""Four resumes are finished and must never be rebuilt.

Each was refined over many manual iterations, so a fresh build is a regression:
Microsoft (all roles), Apple SWE, Apple AI/ML, and Amazon SDE. Google is
explicitly NOT locked - it was, briefly, and was unlocked again on request.

The guard used to live in ONE build script. run_pipeline.py has its own build
stage which had no lock at all, and it ran against the full ranked list
concurrently with that script - nothing but the absence of a matching posting
kept it off these four. So the check now sits at the choke point every caller
passes through, and these tests pin it there.
"""
from __future__ import annotations

import pytest

from lumen_bridge import generate


class TestRecognisingALockedEmployer:
    @pytest.mark.parametrize("company", [
        "Microsoft", "microsoft", "  Microsoft  ", "Microsoft Corporation",
        "Apple", "Apple Inc.", "APPLE",
        "Amazon", "Amazon Web Services (AWS)", "Amazon Lab126",
    ])
    def test_locked_employers_are_recognised(self, company):
        assert generate.is_locked_employer(company)

    @pytest.mark.parametrize("company", [
        "Google", "Google DeepMind", "Meta", "Netflix", "Stripe", "NVIDIA",
        "", None, "   ",
    ])
    def test_everyone_else_is_buildable(self, company):
        assert not generate.is_locked_employer(company)

    def test_all_four_locked_brands_are_covered(self):
        """A regression here silently costs a finished resume, so the list is
        asserted directly rather than inferred from behaviour."""
        assert set(generate.LOCKED_EMPLOYERS) == {"microsoft", "apple", "amazon"}


class TestSingleBuild:
    def test_building_one_locked_job_refuses_loudly(self):
        """It raises rather than returning empty: a caller must not be able to
        mistake a refusal for a build that merely produced nothing."""
        with pytest.raises(generate.LockedEmployerError) as excinfo:
            generate.generate_resume({
                "title": "Software Engineer II", "company": "Microsoft",
                "description": "Build things. " * 40, "url": "https://x/1",
            })
        assert "never be regenerated" in str(excinfo.value)

    def test_the_refusal_happens_before_any_work_starts(self, monkeypatch):
        """No slug, no model call, no file touched - so a locked resume cannot
        be half-overwritten before the guard notices."""
        def explode(*a, **kw):
            raise AssertionError("slugify ran on a locked employer")

        monkeypatch.setattr(generate.pipeline, "slugify", explode)
        with pytest.raises(generate.LockedEmployerError):
            generate.generate_resume({"title": "SDE", "company": "Amazon",
                                      "description": "x" * 400})


class TestBatchBuild:
    def test_a_locked_posting_is_dropped_from_a_batch(self, monkeypatch):
        """One locked posting in a 700-job list must not take the batch down."""
        seen: list[str] = []

        def fake_build(job, **kw):
            seen.append(job.get("company"))
            return {"slug": job.get("company"), "match_score": 90.0}

        monkeypatch.setattr(generate, "generate_resume", fake_build)
        jobs = [
            {"company": "Stripe", "description": "x" * 400},
            {"company": "Apple", "description": "x" * 400},
            {"company": "Databricks", "description": "x" * 400},
        ]
        generate.generate_batch(jobs, log=lambda *a: None, workers=1)
        assert "Apple" not in seen
        assert set(seen) == {"Stripe", "Databricks"}

    def test_the_skip_is_reported_never_silent(self, monkeypatch):
        monkeypatch.setattr(generate, "generate_resume",
                            lambda job, **kw: {"slug": "s", "match_score": 90.0})
        lines: list[str] = []
        generate.generate_batch(
            [{"company": "Amazon", "description": "x" * 400},
             {"company": "Stripe", "description": "x" * 400}],
            log=lines.append, workers=1)
        assert any("Amazon" in l and "never be regenerated" in l for l in lines)

    def test_a_batch_of_nothing_but_locked_jobs_returns_empty(self, monkeypatch):
        def explode(*a, **kw):
            raise AssertionError("a locked employer reached the builder")

        monkeypatch.setattr(generate, "generate_resume", explode)
        out = generate.generate_batch(
            [{"company": "Microsoft", "description": "x" * 400},
             {"company": "Apple", "description": "x" * 400}],
            log=lambda *a: None, workers=1)
        assert out == []
