"""The rulebook must actually reach the model, and JSON parsing must be robust."""
from __future__ import annotations

import json

import pytest

from lumen_bridge import config as cfg
from lumen_bridge import llm, prompts
from lumen_bridge.tests import fixtures as fx


# ── prompt content ──────────────────────────────────────────────────
@pytest.fixture(scope="module")
def tailor() -> str:
    return prompts.tailor_prompt(fx.JOB)


@pytest.mark.parametrize("rule", [
    "Engineer focused on",              # summary opener
    "2 core + 4 JD-aligned",            # project mix
    "Healthonyx",
    "Causica",
    "AI Tooling",                       # mandatory skills row
    "HARD BAN",                         # soft-bullet ban
    "provenance label",
    "2026-01",                          # synthetic date ceiling
    "Research Assistant",               # Penn State title lock
    "Intern",                           # Perspect title lock
    "7M+ users",                        # DISH scope anchor
    "OWNERSHIP LOCK",                   # DISH ownership
])
def test_rulebook_reaches_the_model(tailor, rule):
    assert rule in tailor


def test_all_four_experiences_are_described(tailor):
    for company in ("Example University", "Pennsylvania State University",
                    "DISH Network Technologies", "Perspect AI"):
        assert company in tailor


def test_banned_words_are_listed(tailor):
    for word in ("leveraged", "spearheaded", "cutting-edge", "utilized"):
        assert word in tailor


def test_project_pool_is_included(tailor):
    assert "FedPrivacyLab" in tailor and "Private Pulse" in tailor


def test_job_description_is_included(tailor):
    assert fx.JOB["description"].strip() in tailor
    assert fx.JOB["title"] in tailor


def test_match_target_is_stated(tailor):
    assert f"{cfg.MATCH_TARGET:.0f}%" in tailor and f"{cfg.MATCH_FLOOR:.0f}%" in tailor


def test_schema_is_requested(tailor):
    assert '"summary"' in tailor and '"projects"' in tailor and '"achievements"' in tailor


# ── repair prompt ───────────────────────────────────────────────────
def test_repair_prompt_lists_the_violations_and_forbids_deletion():
    p = prompts.repair_prompt(fx.JOB, fx.content(), ["Core project 'Causica' is missing."])
    assert "Causica" in p
    assert "RULE VIOLATIONS TO FIX" in p
    assert "Never fix a violation by deleting content" in p


def test_repair_prompt_carries_the_previous_content():
    p = prompts.repair_prompt(fx.JOB, fx.content(), ["x"])
    assert "TritonKernels" in p


# ── revise prompt ───────────────────────────────────────────────────
@pytest.fixture(scope="module")
def revise() -> str:
    return prompts.revise_prompt(
        fx.JOB, fx.VALID_CONTENT,
        "Summary undersells distributed systems. Kubernetes is unsupported.",
        {"overall_match": 88},
    )


def test_revise_prompt_carries_the_assessment(revise):
    assert "SENIOR RECRUITER ASSESSMENT" in revise
    assert "Kubernetes is unsupported" in revise


def test_revise_prompt_asks_for_edits_not_a_rewrite(revise):
    flat = " ".join(revise.split())
    assert "EDIT OPERATIONS" in revise
    assert "You are not writing a new one" in flat
    assert "Do NOT return a full resume" in flat


def test_revise_prompt_forbids_cutting_content(revise):
    flat = " ".join(revise.split())
    assert "NEVER remove content to satisfy feedback" in flat
    assert "There is no delete operation for bullets or projects" in flat


def test_revise_prompt_requires_refusing_rule_breaking_suggestions(revise):
    flat = " ".join(revise.split())
    assert "do NOT emit an edit for it" in flat
    assert '"rejected"' in revise


def test_revise_prompt_lists_only_the_supported_operations(revise):
    from lumen_bridge import edits
    for op in edits.OPS:
        assert op in revise, f"{op} missing from the prompt's operation list"


def test_revise_prompt_bans_fabrication_as_a_gap_fix(revise):
    assert "Never fabricate" in revise
    assert "hedge phrase" in revise


def test_revise_prompt_includes_the_current_score(revise):
    assert "88" in revise


def test_revise_prompt_is_distinguishable_from_the_score_prompt(revise):
    """The two prompts must not be confusable - the router depends on it."""
    score = prompts.score_prompt(fx.JOB, "cv: {}")
    assert "SENIOR RECRUITER ASSESSMENT" not in score
    assert "CANDIDATE RESUME (RenderCV YAML" not in revise


# ── score prompt ────────────────────────────────────────────────────
def test_score_prompt_demands_per_line_item_walkthrough():
    # collapse wrapping so the assertion is about wording, not line breaks
    p = " ".join(prompts.score_prompt(fx.JOB, "cv: {}").split())
    assert "Walk EVERY line item" in p
    assert "Required" in p and "Preferred" in p
    assert "skills checklist" in p
    assert "unsupported" in p


def test_score_prompt_forbids_inventing_line_items():
    """With the reported-number bug fixed, the remaining drift came from the
    denominator: a JD with no Preferred section had 11/11/8/8/13 preferred items
    manufactured from its responsibilities blob across five runs, each invented
    list carrying 25% of the score."""
    p = " ".join(prompts.score_prompt(fx.JOB, "cv: {}").split())
    assert "TAKE THE LINE ITEMS FROM THE POSTING, DO NOT INVENT THEM" in p
    assert "If this posting has none, return an empty list" in p
    assert "Do not manufacture preferred items" in p
    assert "Copy each `item` verbatim" in p


def test_score_prompt_explains_why_empty_sections_are_safe():
    """The model must know an empty list is not self-harm, or it will pad."""
    p = " ".join(prompts.score_prompt(fx.JOB, "cv: {}").split())
    assert "weighted out entirely" in p
    assert "an empty list costs the candidate nothing" in p


def test_score_prompt_separates_dispositions_from_capability():
    """Redfin's JD had 4 real requirements (all met) and 4 attitude lines; the
    attitude lines alone dragged a fully-qualified resume from 100 to 90."""
    p = " ".join(prompts.score_prompt(fx.JOB, "cv: {}").split())
    assert "DISPOSITIONS ARE REPORTED BUT NOT SCORED" in p
    assert "A resume cannot evidence a feeling" in p
    assert "These go here INSTEAD OF `required`, never in both" in p
    assert '"dispositions": [' in p


def test_score_prompt_stays_strict_on_capability_items():
    """Removing the disposition drag must not become blanket score inflation."""
    p = " ".join(prompts.score_prompt(fx.JOB, "cv: {}").split())
    assert "Be correspondingly strict on the capability items" in p
    assert 'that is "partial", not "met"' in p


def test_score_prompt_does_not_ask_for_an_overall_percentage():
    """Asked for a percentage, the model reported a plausible-looking number
    instead of running the arithmetic - five runs of one unchanged resume, with
    byte-identical verdicts, returned 90/93/95/93/95. The percentage is now
    computed in match_score.compute_match, so the prompt must not request it."""
    p = " ".join(prompts.score_prompt(fx.JOB, "cv: {}").split())
    assert "DO NOT RETURN AN OVERALL PERCENTAGE" in p
    assert "computed in code" in p
    assert '"overall_match"' not in p


def test_score_prompt_directs_effort_at_the_verdicts():
    """The verdicts are what the model is reliably good at and what now drives
    the number, so the prompt points its effort there."""
    p = " ".join(prompts.score_prompt(fx.JOB, "cv: {}").split())
    assert "Your job is the judging, not the arithmetic" in p
    assert "each one directly moves the final score" in p


def test_score_prompt_prices_narrative_gaps_only_once():
    """Depth concerns belong in the adjustment, not double-counted in the gaps."""
    p = " ".join(prompts.score_prompt(fx.JOB, "cv: {}").split())
    assert "those are counted already" in p
    assert "docking them twice is double-scoring" in p


def test_depth_adjustment_uses_fixed_bands():
    """A free range let three runs of one resume land 92/94/96."""
    p = " ".join(prompts.score_prompt(fx.JOB, "cv: {}").split())
    assert "never interpolate, never a positive number" in p
    assert '"depth_adjustment": 0 | -4 | -8 | -12' in p
    for band in ("0 evidence matches", "-4 mostly right", "-8 a real level mismatch",
                 "-12 the candidate would not pass a screen"):
        assert band in p


def test_entry_level_postings_do_not_penalise_academic_evidence():
    """An entry-level JD asks for exactly the profile it was docking points for."""
    p = " ".join(prompts.score_prompt(fx.JOB, "cv: {}").split())
    assert "entry-level or new-grad posting expects academic and project evidence" in p
    assert "that is the target profile, not a stretch, so it takes 0" in p


def test_hedge_phrases_must_be_quoted_from_the_resume():
    """The scorer was returning the JD's own 'familiarity with X' wording, which
    turned into instructions to rewrite the employer's text."""
    p = " ".join(prompts.score_prompt(fx.JOB, "cv: {}").split())
    assert "QUOTED FROM THE RESUME" in p
    assert "It must appear verbatim in the resume body" in p
    assert "Never" in p and "quote the job description here" in p


def test_score_prompt_never_flags_credentials_as_unsubstantiated():
    """Certifications and AI-tooling rows are locked content; flagging them as
    unsubstantiated generated repair instructions that would delete them."""
    p = " ".join(prompts.score_prompt(fx.JOB, "cv: {}").split())
    assert "NEVER list a certification, a licence, an" in p
    assert "AI-tooling entry, an award, an academic honour, or an interest" in p
    assert "vouched for by its issuer and day-to-day tooling is a fact" in p
    assert "neither needs a project bullet to be true" in p


def test_score_prompt_scores_capability_not_keywords():
    """The scorer reads the whole document; exact-token absence is not a gap."""
    p = " ".join(prompts.score_prompt(fx.JOB, "cv: {}").split())
    assert "READ THE WHOLE DOCUMENT, NOT KEYWORDS" in p
    assert "Never mark an item missing merely because the JD's exact token is absent" in p
    assert "never credit an item merely because the token is present" in p


def test_score_prompt_reserves_unsupported_for_unbacked_claims():
    """A tool named in a tech-stack line is backing evidence, not a bare keyword."""
    p = " ".join(prompts.score_prompt(fx.JOB, "cv: {}").split())
    assert '"unsupported" only when NOTHING anywhere in the resume demonstrates' in p
    assert "do not demand a bullet whose sentence repeats the tool's name" in p
    assert "Hedging is still not evidence" in p


def test_score_prompt_ignores_portal_displayed_match():
    p = " ".join(prompts.score_prompt(fx.JOB, "cv: {}").split())
    assert "do not anchor on, defer to, or reproduce any match percentage" in p


# ── llm JSON handling ───────────────────────────────────────────────
class FakeResponses:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def create(self, model, input):
        self.calls.append(input)
        return type("R", (), {"output_text": self.replies.pop(0)})()


class FakeClient:
    def __init__(self, replies):
        self.responses = FakeResponses(replies)


def _patch(monkeypatch, replies):
    fake = FakeClient(replies)
    monkeypatch.setattr(llm, "client", lambda: (fake, "test-deployment"))
    return fake


def test_plain_json_parses(monkeypatch):
    _patch(monkeypatch, ['{"ok": true}'])
    assert llm.ask_json("sys", "user") == {"ok": True}


@pytest.mark.parametrize("wrapped", [
    '```json\n{"ok": true}\n```',
    '```\n{"ok": true}\n```',
    '```JSON\n{"ok": true}\n```',
])
def test_code_fences_are_stripped(monkeypatch, wrapped):
    _patch(monkeypatch, [wrapped])
    assert llm.ask_json("sys", "user") == {"ok": True}


def test_prose_around_the_object_is_salvaged(monkeypatch):
    _patch(monkeypatch, ['Sure, here you go:\n{"ok": true}\nHope that helps!'])
    assert llm.ask_json("sys", "user") == {"ok": True}


def test_invalid_json_triggers_a_retry_with_the_parser_error(monkeypatch):
    fake = _patch(monkeypatch, ["{not json", '{"ok": true}'])
    monkeypatch.setattr(llm.time, "sleep", lambda *_: None)
    assert llm.ask_json("sys", "user") == {"ok": True}
    retry = fake.responses.calls[1][1]["content"]
    assert "not parseable JSON" in retry


def test_gives_up_after_the_retry_budget(monkeypatch):
    _patch(monkeypatch, ["nope"] * 3)
    monkeypatch.setattr(llm.time, "sleep", lambda *_: None)
    with pytest.raises(RuntimeError, match="valid JSON"):
        llm.ask_json("sys", "user", retries=3)


def test_a_json_array_is_rejected_not_returned(monkeypatch):
    _patch(monkeypatch, ["[1, 2, 3]"] * 3)
    monkeypatch.setattr(llm.time, "sleep", lambda *_: None)
    with pytest.raises(RuntimeError):
        llm.ask_json("sys", "user", retries=3)


def test_missing_credentials_raise_a_clear_error(monkeypatch):
    monkeypatch.setattr(llm, "_client", None)
    monkeypatch.setattr(llm, "_deployment", None)
    monkeypatch.setattr(cfg, "azure_settings",
                        lambda: {"endpoint": None, "deployment": None,
                                 "api_key": None, "api_version": "x"})
    with pytest.raises(llm.LLMNotConfigured) as exc:
        llm.client()
    assert "endpoint" in str(exc.value) and "AZURE_OPENAI_API_KEY" in str(exc.value)


def test_nested_braces_survive_salvage(monkeypatch):
    payload = {"content": {"projects": [{"name": "A"}]}, "applied": ["x"]}
    _patch(monkeypatch, [f"Here:\n{json.dumps(payload)}\ndone"])
    assert llm.ask_json("sys", "user") == payload
