"""The overflow ladder: two pages is a hard cap, so spacing gives way first."""
from __future__ import annotations

import pytest
import yaml

from lumen_bridge import config as cfg
from lumen_bridge import emitter, layout
from lumen_bridge.tests import fixtures as fx

LEVELS = range(len(cfg.COMPRESSION_LEVELS))


# ── the ladder is monotonic and ordered per AGENTS.md ────────────────
def test_level_zero_is_the_house_default():
    level = cfg.COMPRESSION_LEVELS[0]
    assert level["top_margin"] == cfg.DESIGN_FIXED["page"]["top_margin"]
    assert level["leading_em"] == cfg.LEADING_EM


def test_each_rung_reclaims_more_space():
    usable = [layout.usable_height_pt(i) for i in LEVELS]
    assert usable == sorted(usable), "each level must free up at least as much room"
    assert usable[-1] > usable[0]


def test_margins_are_reclaimed_before_font_size():
    """AGENTS.md order: margins, then header spacing, then font size."""
    l0, l1 = cfg.COMPRESSION_LEVELS[0], cfg.COMPRESSION_LEVELS[1]
    assert float(l1["top_margin"].rstrip("cm")) < float(l0["top_margin"].rstrip("cm"))
    assert l1["font_floor"] == l0["font_floor"], "font must not shrink at the first rung"


def test_font_floor_only_drops_at_deeper_rungs():
    floors = [cfg.COMPRESSION_LEVELS[i]["font_floor"] for i in LEVELS]
    assert floors == sorted(floors, reverse=True)
    assert floors[-1] < floors[0]


def test_margins_never_become_absurd():
    for i in LEVELS:
        for key in ("top_margin", "bottom_margin", "left_margin", "right_margin"):
            assert float(cfg.COMPRESSION_LEVELS[i][key].rstrip("cm")) >= 0.60


def test_font_never_becomes_unreadable():
    assert min(cfg.font_grid_for(len(cfg.COMPRESSION_LEVELS) - 1)) >= 7.0


# ── the spacing hierarchy survives compression ───────────────────────
def test_hierarchy_holds_at_every_level_font_and_ratio():
    checked = 0
    for level in LEVELS:
        for font in cfg.font_grid_for(level):
            for ratio in cfg.ENTRY_RATIO_GRID:
                assert layout.check_spacing_rules(font, ratio, level) == [], (level, font, ratio)
                checked += 1
    assert checked > 500


@pytest.mark.parametrize("level", list(LEVELS))
def test_spacing_report_tracks_the_level(level):
    report = emitter.spacing_report(8.0, 1.4, level)
    assert report["compression"] == level
    assert report["compression_label"] == cfg.COMPRESSION_LEVELS[level]["label"]
    assert 15.0 <= report["bullet_vs_wrapped_pct"] <= 25.0


# ── the emitter honours the level ────────────────────────────────────
@pytest.mark.parametrize("level", list(LEVELS))
def test_emitted_design_matches_the_level(level):
    text = emitter.build_yaml(fx.VALID_CONTENT, fx.JOB, 8.0, 1.4, compression=level)
    doc = yaml.safe_load(text)
    want = cfg.COMPRESSION_LEVELS[level]

    assert doc["design"]["page"]["top_margin"] == want["top_margin"]
    assert doc["design"]["page"]["left_margin"] == want["left_margin"]
    assert doc["design"]["text"]["leading"] == f"{want['leading_em']:.3f}em"
    assert doc["design"]["section_titles"]["vertical_space_above"] == want["section_space_above"]


def test_compression_never_changes_the_locked_identity():
    """Tightening layout must not touch content, colours or section order."""
    base = yaml.safe_load(emitter.build_yaml(fx.VALID_CONTENT, fx.JOB, 8.0, 1.4, compression=0))
    tight = yaml.safe_load(emitter.build_yaml(fx.VALID_CONTENT, fx.JOB, 8.0, 1.4, compression=3))

    assert base["cv"]["sections"] == tight["cv"]["sections"]
    assert base["design"]["colors"] == tight["design"]["colors"]
    assert list(base["cv"]["sections"]) == list(tight["cv"]["sections"])


def test_usable_height_matches_the_emitted_margins():
    for level in LEVELS:
        doc = yaml.safe_load(emitter.build_yaml(fx.VALID_CONTENT, fx.JOB, 8.0, 1.4,
                                                compression=level))
        top = float(doc["design"]["page"]["top_margin"].rstrip("cm"))
        bottom = float(doc["design"]["page"]["bottom_margin"].rstrip("cm"))
        expected = cfg.PAGE_HEIGHT_PT - (top + bottom) * cfg.PT_PER_CM
        assert layout.usable_height_pt(level) == pytest.approx(expected)


# ── the search escalates correctly ───────────────────────────────────
def test_compressed_rungs_start_from_their_tightest_layout():
    """A rung exists to claw back space, so it should not start from a big font."""
    for level in list(LEVELS)[1:]:
        first_font, first_ratio = layout._candidate_layouts(None, level)[0]
        assert first_font == min(cfg.font_grid_for(level))
        assert first_ratio == min(cfg.ENTRY_RATIO_GRID)


def test_level_zero_still_starts_at_the_reference_layout():
    assert layout._candidate_layouts(None, 0)[0] == (
        layout.REFERENCE_FONT_PT, layout.REFERENCE_ENTRY_RATIO)


def test_deeper_rungs_offer_smaller_fonts():
    assert min(cfg.font_grid_for(3)) < min(cfg.font_grid_for(0))


# ── reporting ────────────────────────────────────────────────────────
def test_compression_is_reported_as_outstanding():
    from lumen_bridge import pipeline
    result = {
        "match_score": 96.0,
        "layout": {"pages": 2, "page1_fill": 97.0, "compression": 2,
                   "compression_label": "margins + header reclaimed"},
        "gates": {"page_fill_ok": True, "page_count_ok": True, "spacing_ok": True,
                  "soundness_ok": True, "match_ok": True, "rules_ok": True,
                  "spacing_problems": [], "soundness_issues": [], "content_violations": []},
    }
    out = " ".join(pipeline.gate_summary(result))
    assert "compression level 2" in out
    assert "margins + header reclaimed" in out


def test_no_compression_is_not_reported():
    from lumen_bridge import pipeline
    result = {
        "match_score": 96.0,
        "layout": {"pages": 2, "page1_fill": 97.0, "compression": 0,
                   "compression_label": "house default"},
        "gates": {"page_fill_ok": True, "page_count_ok": True, "spacing_ok": True,
                  "soundness_ok": True, "match_ok": True, "rules_ok": True,
                  "spacing_problems": [], "soundness_issues": [], "content_violations": []},
    }
    assert pipeline.gate_summary(result) == []
