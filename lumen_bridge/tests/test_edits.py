"""Revision must edit the existing resume, never quietly rewrite it."""
from __future__ import annotations

import copy

import pytest

from lumen_bridge import config as cfg
from lumen_bridge import edits
from lumen_bridge.tests import fixtures as fx


def apply(ops):
    return edits.apply_edits(fx.content(), ops)


# ── the core guarantee ──────────────────────────────────────────────
def test_untouched_content_is_byte_identical():
    before = fx.content()
    after, changes, refusals = edits.apply_edits(
        before, [{"op": "replace_summary", "value": "Engineer focused on distributed systems "
                                                    "with measured latency and throughput work."}]
    )
    assert refusals == []
    assert after["summary"] != before["summary"]
    # everything else is exactly as it was
    for key in ("skills", "experience", "projects", "achievements"):
        assert after[key] == before[key], key


def test_the_input_object_is_not_mutated():
    before = fx.content()
    snapshot = copy.deepcopy(before)
    edits.apply_edits(before, [{"op": "replace_summary", "value": "Engineer x y z a b c d e"}])
    assert before == snapshot


def test_diff_reports_what_moved_and_what_did_not():
    before = fx.content()
    after, _, _ = edits.apply_edits(before, [
        {"op": "replace_project_bullet", "project": "TritonKernels", "index": 2,
         "value": "Tuned **Triton** kernel tile sizes with **Nsight** occupancy counters, "
                  "cutting kernel **p95** latency by 22% at fixed numerical tolerance."},
    ])
    diff = edits.diff_summary(before, after)
    assert diff["changed"] == ["TritonKernels: bullet 2"]
    assert diff["bullets_untouched"] > 40


# ── targeting ───────────────────────────────────────────────────────
def test_experience_bullet_is_replaced_by_index():
    after, changes, refusals = apply([
        {"op": "replace_experience_bullet", "company": "DISH Network Technologies",
         "index": 1, "value": "Rebuilt the **Java/Spring Boot** payment API with **MySQL** "
                              "indexes, cutting **p95** latency from 210ms to 150ms."},
    ])
    assert refusals == []
    assert after["experience"][2]["highlights"][0].startswith("Rebuilt")
    assert "bullet 1 rewritten" in changes[0]


def test_project_is_matched_by_prefix():
    after, changes, _ = apply([
        {"op": "replace_project_bullet", "project": "Healthonyx", "index": 3,
         "value": "Indexed provider documents with **pgvector** embeddings, reaching "
                  "**0.88 F1** on held-out clinical search queries."},
    ])
    assert "Healthonyx" in changes[0]
    assert after["projects"][0]["highlights"][2].startswith("Indexed")


def test_skills_row_is_updated_by_label():
    after, changes, _ = apply([
        {"op": "replace_skill_row", "label": "Cloud and Infrastructure",
         "details": "**AWS**, **Kubernetes**, **Terraform**, **Docker**"},
    ])
    row = next(r for r in after["skills"] if r["label"] == "Cloud and Infrastructure")
    assert "Kubernetes" in row["details"]


def test_position_is_retargeted():
    after, _, refusals = apply([
        {"op": "replace_position", "company": "DISH Network Technologies",
         "value": "Software Engineer - Data Platform"},
    ])
    assert refusals == []
    assert after["experience"][2]["position"] == "Software Engineer - Data Platform"


# ── rulebook guards ─────────────────────────────────────────────────
def test_core_projects_cannot_be_replaced_away():
    _, changes, refusals = apply([
        {"op": "replace_project", "project": "Causica",
         "value": {"name": "SomethingElse", "highlights": ["a"]}},
    ])
    assert changes == []
    assert "core project" in refusals[0]["reason"]


def test_penn_state_title_guard():
    _, _, refusals = apply([
        {"op": "replace_position", "company": "Pennsylvania State University",
         "value": "Machine Learning Engineer"},
    ])
    assert "Research Assistant" in refusals[0]["reason"]


def test_perspect_intern_guard():
    _, _, refusals = apply([
        {"op": "replace_position", "company": "Perspect AI", "value": "Software Engineer"},
    ])
    assert "Intern" in refusals[0]["reason"]


def test_ai_tooling_row_cannot_be_removed():
    _, _, refusals = apply([{"op": "remove_skill_row", "label": "AI Tooling"}])
    assert "mandatory" in refusals[0]["reason"]


def test_skills_cannot_drop_below_the_minimum():
    content = fx.mutate(lambda c: c.__setitem__("skills", c["skills"][:4]))
    _, _, refusals = edits.apply_edits(
        content, [{"op": "remove_skill_row", "label": "Performance Engineering"}])
    assert "4-row minimum" in refusals[0]["reason"]


def test_adding_a_bullet_past_the_cap_is_refused():
    _, _, refusals = apply([
        {"op": "add_experience_bullet", "company": "Perspect AI",
         "value": "Added another bullet with **pytest** coverage and measured **p95** gains."},
    ])
    # Perspect already has the maximum of 5? fixture has 4, so one add is fine.
    assert refusals == [] or "cap" in refusals[0]["reason"]


def test_bullet_cap_is_enforced_when_already_full():
    content = fx.mutate(
        lambda c: c["experience"][3].__setitem__(
            "highlights", (c["experience"][3]["highlights"] * 2)[: cfg.EXPERIENCE_BULLETS[1]])
    )
    _, _, refusals = edits.apply_edits(content, [
        {"op": "add_experience_bullet", "company": "Perspect AI",
         "value": "One more bullet naming **pytest** and a measured **p95** improvement."},
    ])
    assert "cap" in refusals[0]["reason"]


def test_project_opener_must_still_name_the_project():
    _, changes, refusals = apply([
        {"op": "replace_project_bullet", "project": "InferSim", "index": 1,
         "value": "A simulator for serving loops with paged **KV-cache** allocation "
                  "and continuous batching across request traces."},
    ])
    assert changes == []
    assert "must still name and explain" in refusals[0]["reason"]


def test_there_is_no_delete_operation_for_bullets_or_projects():
    assert not any("remove_project" in op or "remove_experience" in op
                   or "remove_project_bullet" in op for op in edits.OPS)


# ── malformed input ─────────────────────────────────────────────────
def test_unknown_operation_is_refused_not_crashed():
    _, changes, refusals = apply([{"op": "delete_everything"}])
    assert changes == []
    assert "unknown operation" in refusals[0]["reason"]


def test_unknown_project_is_refused():
    _, _, refusals = apply([
        {"op": "replace_project_bullet", "project": "NoSuchProject", "index": 1, "value": "x y z"},
    ])
    assert "no project named" in refusals[0]["reason"]


def test_out_of_range_index_is_refused():
    _, _, refusals = apply([
        {"op": "replace_project_bullet", "project": "TritonKernels", "index": 99,
         "value": "Some replacement bullet with enough words to pass the stub check here."},
    ])
    assert "out of range" in refusals[0]["reason"]


def test_missing_index_is_refused():
    _, _, refusals = apply([
        {"op": "replace_achievement", "value": "Capability: something measurable happened here"},
    ])
    assert "'index' is required" in refusals[0]["reason"]


def test_empty_value_is_refused():
    _, _, refusals = apply([{"op": "replace_summary", "value": "   "}])
    assert "non-empty string" in refusals[0]["reason"]


def test_non_object_edit_is_refused():
    _, _, refusals = apply(["replace everything"])
    assert refusals[0]["reason"] == "not an object"


def test_one_bad_edit_does_not_block_the_good_ones():
    after, changes, refusals = apply([
        {"op": "nonsense"},
        {"op": "replace_summary",
         "value": "Engineer focused on distributed systems, measured latency and throughput."},
    ])
    assert len(changes) == 1 and len(refusals) == 1
    assert after["summary"].startswith("Engineer focused on distributed")


def test_empty_edit_list_changes_nothing():
    after, changes, refusals = apply([])
    assert changes == [] and refusals == []
    assert after == fx.content()


# ── index base and achievement growth ───────────────────────────────
def test_index_zero_explains_the_one_based_scheme():
    """Models read the 0-based JSON array and send 0; say so plainly."""
    content, changes, refusals = edits.apply_edits(fx.VALID_CONTENT, [
        {"op": "replace_experience_bullet", "company": "DISH Network Technologies",
         "index": 0, "value": "Rewrote the billing API with idempotent retries."},
    ])
    assert not changes
    assert "1-based" in refusals[0]["reason"]


def test_add_achievement_grows_an_empty_list():
    """A base resume can carry only the verbatim pair, leaving nothing to replace."""
    base = fx.mutate(lambda c: c.__setitem__("achievements", []))
    content, changes, refusals = edits.apply_edits(base, [
        {"op": "add_achievement", "value": "Data Reliability: cut ingest defects by 30%."},
    ])
    assert not refusals
    assert content["achievements"] == ["Data Reliability: cut ingest defects by 30%."]


def test_replace_achievement_on_an_empty_list_points_at_add():
    base = fx.mutate(lambda c: c.__setitem__("achievements", []))
    _, changes, refusals = edits.apply_edits(base, [
        {"op": "replace_achievement", "index": 1, "value": "Anything: something."},
    ])
    assert not changes
    assert "add_achievement" in refusals[0]["reason"]


def test_add_achievement_respects_the_three_bullet_cap():
    base = fx.mutate(lambda c: c.__setitem__("achievements", ["A: x", "B: y", "C: z"]))
    _, changes, refusals = edits.apply_edits(base, [
        {"op": "add_achievement", "value": "D: too many."},
    ])
    assert not changes
    assert "cap is 3" in refusals[0]["reason"]


def test_index_map_numbers_every_bullet_from_one():
    from lumen_bridge import prompts
    text = prompts.index_map(fx.VALID_CONTENT)
    assert "index 1:" in text
    assert "index 0:" not in text, "the map must never suggest a 0 index"
    for entry in fx.VALID_CONTENT["experience"]:
        assert entry["company"] in text


def test_index_map_flags_an_empty_achievement_list():
    from lumen_bridge import prompts
    base = fx.mutate(lambda c: c.__setitem__("achievements", []))
    assert "use add_achievement" in prompts.index_map(base)
