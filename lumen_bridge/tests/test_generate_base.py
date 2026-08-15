"""Choosing a starting point: fresh, auto-retarget, or a specific resume."""
from __future__ import annotations

import copy

import pytest

from lumen_bridge import config as cfg
from lumen_bridge import generate, llm
from lumen_bridge.tests import fixtures as fx


class Recorder:
    """Records which prompt kind was asked for and answers plausibly."""

    def __init__(self, retarget_edits=None):
        self.kinds: list[str] = []
        self.retarget_edits = retarget_edits

    def __call__(self, system, user, retries=3):
        if "EXISTING RESUME TO RETARGET" in user:
            self.kinds.append("retarget")
            edits = self.retarget_edits
            if edits is None:
                edits = [{
                    "op": "replace_summary",
                    "value": "Engineer focused on **distributed systems** and **ML "
                             "infrastructure**, with measured latency and throughput work "
                             "in **Go**, **Python** and **C++**.",
                }]
            return {"edits": edits, "applied": ["retargeted the summary"], "rejected": []}
        self.kinds.append("tailor")
        return copy.deepcopy(fx.VALID_CONTENT)


def _initial(job, base, recorder, monkeypatch):
    monkeypatch.setattr(llm, "ask_json", recorder)
    return generate._initial_content(job, base, lambda *_: None)


def test_off_writes_fresh_and_never_reads_the_workspace(monkeypatch):
    rec = Recorder()
    content, base_slug = _initial(fx.JOB, "off", rec, monkeypatch)
    assert rec.kinds == ["tailor"]
    assert base_slug is None
    assert content["projects"]


def test_config_default_is_used_when_no_base_is_passed(monkeypatch):
    monkeypatch.setattr(cfg, "BASE_RESUME_MODE", "off")
    rec = Recorder()
    _, base_slug = _initial(fx.JOB, None, rec, monkeypatch)
    assert rec.kinds == ["tailor"] and base_slug is None


def test_auto_retargets_the_closest_workspace_resume(monkeypatch):
    rec = Recorder()
    job = {**fx.JOB,
           "description": "GPU model serving, PyTorch, Triton kernels, LLM inference, "
                          "distributed systems in Go and C++, Kubernetes and AWS."}
    content, base_slug = _initial(job, "auto", rec, monkeypatch)

    assert rec.kinds == ["retarget"]
    assert base_slug, "the base resume used should be reported"
    assert content["summary"].startswith("Engineer focused on **distributed systems**")
    # Content came from a real shipped resume, not the fixture.
    assert len(content["projects"]) >= 4


def test_a_specific_base_can_be_pinned(monkeypatch):
    rec = Recorder()
    content, base_slug = _initial(fx.JOB, "Quora", rec, monkeypatch)
    assert rec.kinds == ["retarget"]
    assert "quora" in base_slug.lower()


def test_an_unknown_base_falls_back_to_fresh(monkeypatch):
    rec = Recorder()
    content, base_slug = _initial(fx.JOB, "no-such-resume-anywhere", rec, monkeypatch)
    assert rec.kinds == ["tailor"]
    assert base_slug is None


def test_a_high_similarity_floor_falls_back_to_fresh(monkeypatch):
    monkeypatch.setattr(cfg, "BASE_SIMILARITY_FLOOR", 9999.0)
    rec = Recorder()
    _, base_slug = _initial(fx.JOB, "auto", rec, monkeypatch)
    assert rec.kinds == ["tailor"] and base_slug is None


def test_retarget_with_no_edits_falls_back_to_fresh(monkeypatch):
    rec = Recorder(retarget_edits=[])
    _, base_slug = _initial(fx.JOB, "auto", rec, monkeypatch)
    assert rec.kinds == ["retarget", "tailor"]
    assert base_slug is None


def test_retarget_whose_edits_are_all_refused_falls_back_to_fresh(monkeypatch):
    """Otherwise we would ship another role's resume verbatim."""
    rec = Recorder(retarget_edits=[{"op": "not_a_real_operation"}])
    content, base_slug = _initial(fx.JOB, "auto", rec, monkeypatch)

    assert rec.kinds == ["retarget", "tailor"]
    assert base_slug is None
    assert content["summary"] == fx.VALID_CONTENT["summary"]


def test_reference_material_is_optional(monkeypatch):
    """Reference retrieval is an aid; a failure must not break generation."""
    from lumen_bridge import prompts, reference

    def boom(*a, **k):
        raise RuntimeError("index unavailable")

    monkeypatch.setattr(cfg, "USE_REFERENCE_RESUMES", True)
    monkeypatch.setattr(reference, "reference_block", boom)
    assert prompts._references(fx.JOB) == ""
    assert "THE RULEBOOK" in prompts.tailor_prompt(fx.JOB)


def test_reference_material_is_skipped_when_disabled(monkeypatch):
    from lumen_bridge import prompts
    monkeypatch.setattr(cfg, "USE_REFERENCE_RESUMES", False)
    assert prompts._references(fx.JOB) == ""


def test_reference_material_is_included_when_enabled(monkeypatch):
    from lumen_bridge import prompts
    monkeypatch.setattr(cfg, "USE_REFERENCE_RESUMES", True)
    job = {**fx.JOB, "description": "PyTorch, Triton, GPU serving, distributed systems."}
    assert "PAST RESUMES FOR ADJACENT ROLES" in prompts.tailor_prompt(job)
