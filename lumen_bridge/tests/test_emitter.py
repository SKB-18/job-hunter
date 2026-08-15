"""The emitter owns everything the model is not allowed to control."""
from __future__ import annotations

import re

import pytest
import yaml

from lumen_bridge import base_profile as bp
from lumen_bridge import config as cfg
from lumen_bridge import emitter
from lumen_bridge.tests import fixtures as fx

FONT, RATIO = 8.20, 1.40


@pytest.fixture(scope="module")
def text() -> str:
    return emitter.build_yaml(fx.VALID_CONTENT, fx.JOB, FONT, RATIO)


@pytest.fixture(scope="module")
def doc(text) -> dict:
    return yaml.safe_load(text)


# ── structure ───────────────────────────────────────────────────────
def test_output_is_valid_yaml(doc):
    assert doc["cv"]["name"] == bp.CONTACT["name"]


def test_section_order_is_locked(doc):
    assert list(doc["cv"]["sections"].keys()) == emitter.SECTION_ORDER


def test_candidate_location_is_never_replaced_with_the_job_location(doc):
    assert doc["cv"]["location"] == "City, ST"
    assert "Remote" not in doc["cv"]["location"]


def test_education_comes_from_the_workspace_not_the_model(doc):
    got = [(e["institution"], e["start_date"], e["end_date"])
           for e in doc["cv"]["sections"]["education"]]
    want = [(e["institution"], e["start_date"], e["end_date"]) for e in bp.EDUCATION]
    assert got == want


def test_experience_companies_and_dates_come_from_the_workspace(doc):
    got = [(e["company"], str(e["start_date"]), str(e["end_date"]))
           for e in doc["cv"]["sections"]["professional experience"]]
    want = [(e["company"], e["start_date"], e["end_date"]) for e in bp.EXPERIENCE]
    assert got == want


def test_model_cannot_override_locked_dates():
    """Even if the model invents dates for an employer, the emitter ignores them."""
    c = fx.mutate(lambda c: c["experience"][2].update(
        start_date="2019-01", end_date="2030-01", company="DISH Network Technologies"))
    doc = yaml.safe_load(emitter.build_yaml(c, fx.JOB, FONT, RATIO))
    dish = next(e for e in doc["cv"]["sections"]["professional experience"]
                if e["company"] == "DISH Network Technologies")
    assert (str(dish["start_date"]), str(dish["end_date"])) == ("2023-07", "2024-08")


# ── achievements ────────────────────────────────────────────────────
def test_verbatim_achievements_are_always_appended_last(doc):
    bullets = [a["bullet"] for a in doc["cv"]["sections"]["achievements"]]
    assert bullets[-2:] == bp.ACHIEVEMENTS_VERBATIM


def test_verbatim_achievements_survive_an_empty_model_list():
    doc = yaml.safe_load(emitter.build_yaml(fx.content(achievements=[]), fx.JOB, FONT, RATIO))
    bullets = [a["bullet"] for a in doc["cv"]["sections"]["achievements"]]
    assert bullets == bp.ACHIEVEMENTS_VERBATIM


# ── design ──────────────────────────────────────────────────────────
def test_all_colors_render_black(doc):
    colors = doc["design"]["colors"]
    for key in ("text", "name", "connections", "section_titles", "links"):
        assert colors[key] == "rgb(0, 0, 0)", key


def test_link_decorations_are_off(doc):
    assert doc["design"]["links"] == {"underline": False, "use_external_link_icon": False}


def test_font_and_bullet_match_the_house_baseline(doc):
    assert doc["design"]["text"]["font_family"] == "New Computer Modern"
    assert doc["design"]["highlights"]["bullet"] == "\u2022"
    assert doc["design"]["entries"]["date_and_location_width"] == "4.15cm"


def test_output_folder_points_at_the_workspace(doc):
    assert doc["rendercv_settings"]["render_command"][emitter.OUTPUT_FOLDER_KEY] == (
        emitter.DEFAULT_OUTPUT_FOLDER
    )


# ── JD header ───────────────────────────────────────────────────────
def test_job_description_is_embedded_as_comments(text):
    header = text.split("\ncv:")[0]
    assert "# Company: Testcorp" in header
    assert "distributed systems" in header
    assert all(line.startswith("#") or not line.strip() for line in header.splitlines())


def test_jd_is_never_placed_inside_data_fields(doc):
    assert "Required:" not in yaml.dump(doc)


# ── spacing math (AGENTS.md) ────────────────────────────────────────
def test_spacing_hierarchy_holds_across_the_whole_search_grid():
    for font in cfg.FONT_GRID:
        for ratio in cfg.ENTRY_RATIO_GRID:
            r = emitter.spacing_report(font, ratio)
            assert 15.0 <= r["bullet_vs_wrapped_pct"] <= 25.0, (font, ratio)
            assert r["entry_gap_pt"] > r["bullet_gap_pt"], (font, ratio)


def test_emitted_design_values_match_the_spacing_report():
    doc = yaml.safe_load(emitter.build_yaml(fx.VALID_CONTENT, fx.JOB, 8.20, 1.55))
    report = emitter.spacing_report(8.20, 1.55)

    font = float(doc["design"]["text"]["font_size"].rstrip("pt"))
    leading = float(doc["design"]["text"]["leading"].rstrip("em"))
    bullet_cm = float(doc["design"]["highlights"]["vertical_space_between_highlights"].rstrip("cm"))
    entry_em = float(doc["design"]["entries"]["vertical_space_between_entries"].rstrip("em"))

    # Tolerance covers the rounding the emitter applies when formatting the
    # values (4dp on cm, 3dp on em) - far below a visible typographic step.
    assert font * leading == pytest.approx(report["wrapped_line_gap_pt"], abs=0.01)
    assert bullet_cm * cfg.PT_PER_CM == pytest.approx(report["bullet_gap_pt"], abs=0.01)
    assert entry_em * font == pytest.approx(report["entry_gap_pt"], abs=0.01)


def test_section_title_gap_is_a_single_value_for_every_section(doc):
    # One key drives every section, so equal title gaps are structural.
    assert doc["design"]["section_titles"]["vertical_space_above"] == "0.20cm"


# ── robustness ──────────────────────────────────────────────────────
@pytest.mark.parametrize("missing", ["summary", "skills", "experience", "projects", "achievements"])
def test_incomplete_content_still_renders_instead_of_crashing(missing):
    c = fx.content()
    del c[missing]
    out = emitter.build_yaml(c, fx.JOB, FONT, RATIO)
    assert yaml.safe_load(out) is not None


def test_colon_in_a_position_title_does_not_break_the_yaml():
    c = fx.mutate(lambda c: c["experience"][2].update(position="Engineer: Backend Systems"))
    doc = yaml.safe_load(emitter.build_yaml(c, fx.JOB, FONT, RATIO))
    dish = next(e for e in doc["cv"]["sections"]["professional experience"]
                if e["company"] == "DISH Network Technologies")
    assert dish["position"] == "Engineer: Backend Systems"


def test_colon_in_a_skills_label_does_not_break_the_yaml():
    c = fx.mutate(lambda c: c["skills"][0].update(label="Cloud: AWS and GCP"))
    doc = yaml.safe_load(emitter.build_yaml(c, fx.JOB, FONT, RATIO))
    assert doc["cv"]["sections"]["skills"][0]["label"] == "Cloud: AWS and GCP"


def test_experience_entry_without_a_company_key_is_ignored_not_fatal():
    c = fx.mutate(lambda c: c["experience"].append({"position": "Ghost", "highlights": []}))
    doc = yaml.safe_load(emitter.build_yaml(c, fx.JOB, FONT, RATIO))
    companies = [e["company"] for e in doc["cv"]["sections"]["professional experience"]]
    assert companies == [e["company"] for e in bp.EXPERIENCE]


def test_quotes_and_backslashes_in_bullets_do_not_break_the_yaml():
    c = fx.mutate(lambda c: c["projects"][2]["highlights"].__setitem__(
        1, 'Escaped a "quoted" path C:\\tmp\\run and a colon: value inside one '
           'bullet while measuring **p95** latency across 240 sweeps.'))
    doc = yaml.safe_load(emitter.build_yaml(c, fx.JOB, FONT, RATIO))
    bullet = doc["cv"]["sections"]["projects"][2]["highlights"][1]
    assert '"quoted"' in bullet and "C:\\tmp\\run" in bullet


# ── shape the workspace tooling parses with regexes ─────────────────
def test_layout_matches_what_check_technically_sound_scans_for(text):
    assert re.search(r"^    professional experience:$", text, re.MULTILINE)
    assert re.search(r"^    projects:$", text, re.MULTILINE)
    assert re.search(r'^          - ".+"$', text, re.MULTILINE)


def test_layout_matches_what_sort_projects_by_date_scans_for(text):
    assert re.search(r"^      - name: ", text, re.MULTILINE)
    # the sorter anchors the projects block on a following skills/achievements key
    assert re.search(r"    projects:\n[\s\S]*?\n    achievements:", text)
