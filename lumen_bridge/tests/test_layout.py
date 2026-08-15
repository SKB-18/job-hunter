"""Rendering, page-fill measurement and the layout search.

These tests shell out to rendercv, so they are slower than the rest. Run just
the fast suite with `-m "not slow"`.
"""
from __future__ import annotations

import os
import re

import pytest

from lumen_bridge import config as cfg
from lumen_bridge import emitter, layout
from lumen_bridge.tests import fixtures as fx


# ── pure math ───────────────────────────────────────────────────────
def test_usable_height_excludes_both_margins():
    top = float(cfg.DESIGN_FIXED["page"]["top_margin"].rstrip("cm"))
    bottom = float(cfg.DESIGN_FIXED["page"]["bottom_margin"].rstrip("cm"))
    assert layout.usable_height_pt() == pytest.approx(
        792 - (top + bottom) * cfg.PT_PER_CM)


def test_usable_height_is_less_than_the_page():
    assert 700 < layout.usable_height_pt() < 792


@pytest.mark.parametrize("font,ratio", [(7.80, 1.30), (8.20, 1.55), (8.40, 2.10)])
def test_spacing_rules_pass_across_the_grid(font, ratio):
    assert layout.check_spacing_rules(font, ratio) == []


def test_spacing_check_catches_a_bullet_gap_below_the_window(monkeypatch):
    monkeypatch.setattr(cfg, "BULLET_RATIO", 1.05)     # only +5%
    assert any("15-25%" in p for p in layout.check_spacing_rules(8.20, 1.40))


def test_spacing_check_catches_an_entry_gap_at_or_below_the_bullet_gap():
    assert any("must exceed bullet gap" in p for p in layout.check_spacing_rules(8.20, 0.9))


@pytest.mark.parametrize("fill,want", [
    (89.9, False), (90.0, False), (90.1, True), (97.8, True),
    (98.0, True), (99.0, True), (99.1, False),
])
def test_fill_window_boundaries(fill, want):
    """Min is exclusive, max is inclusive."""
    from lumen_bridge import pipeline
    assert pipeline.fill_in_window(fill) is want


# ── candidate ordering ──────────────────────────────────────────────
def test_search_starts_at_the_reference_layout():
    assert layout._candidate_layouts()[0] == (
        layout.REFERENCE_FONT_PT, layout.REFERENCE_ENTRY_RATIO)


def test_search_is_bounded():
    candidates = layout._candidate_layouts()
    assert len(candidates) <= layout.MAX_LAYOUT_ATTEMPTS
    assert len(set(candidates)) == len(candidates), "no duplicate renders"


def test_search_exhausts_every_entry_ratio_before_changing_font():
    """Entry spacing moves the page break; font size barely does.

    A sweep of all 13 fonts at ratio 1.40 found no layout in the fill window for
    dense content, while widening the ratio found one at once - so the ratio
    dimension has to be covered first.
    """
    candidates = layout._candidate_layouts()
    first_font = candidates[0][0]
    head = [r for f, r in candidates if f == first_font][: len(cfg.ENTRY_RATIO_GRID)]
    assert sorted(head) == sorted(cfg.ENTRY_RATIO_GRID)
    assert {f for f, _ in candidates[: len(cfg.ENTRY_RATIO_GRID)]} == {first_font}


def test_entry_ratio_stays_near_house_style():
    """Shipped resumes sit at an entry:bullet ratio of about 1.44-1.47."""
    assert max(cfg.ENTRY_RATIO_GRID) <= 1.80
    assert min(cfg.ENTRY_RATIO_GRID) >= 1.30


def test_search_only_uses_grid_values():
    for font, ratio in layout._candidate_layouts():
        assert font in cfg.FONT_GRID and ratio in cfg.ENTRY_RATIO_GRID


def test_a_seed_moves_the_starting_point():
    seed = (7.95, 1.80)
    assert layout._candidate_layouts(seed)[0] == seed


def test_seeded_search_is_still_bounded_and_valid():
    candidates = layout._candidate_layouts((8.40, 2.10))     # a grid corner
    assert len(candidates) <= layout.MAX_LAYOUT_ATTEMPTS
    assert len(set(candidates)) == len(candidates)
    for font, ratio in candidates:
        assert font in cfg.FONT_GRID and ratio in cfg.ENTRY_RATIO_GRID


def test_layout_seed_prefers_this_resumes_own_previous_build(monkeypatch):
    from lumen_bridge import pipeline, store
    monkeypatch.setattr(store, "get_resume",
                        lambda slug: {"layout": {"font_pt": 8.05, "entry_ratio": 1.65}})
    monkeypatch.setattr(store, "get_last_good_layout", lambda: (7.80, 1.30))
    assert pipeline.layout_seed("Anything") == (8.05, 1.65)


def test_layout_seed_falls_back_to_the_last_good_layout_for_a_new_resume(monkeypatch):
    from lumen_bridge import pipeline, store
    monkeypatch.setattr(store, "get_resume", lambda slug: None)
    monkeypatch.setattr(store, "get_last_good_layout", lambda: (7.95, 1.75))
    assert pipeline.layout_seed("BrandNew") == (7.95, 1.75)


@pytest.mark.parametrize("prior", [
    None,                                        # never built
    {"layout": {}},                              # built before the field existed
    {"layout": {"font_pt": 6.0, "entry_ratio": 1.4}},    # off-grid font
    {"layout": {"font_pt": 8.2, "entry_ratio": 9.9}},    # off-grid ratio
])
def test_layout_seed_falls_back_when_the_prior_is_unusable(monkeypatch, prior):
    from lumen_bridge import pipeline, store
    monkeypatch.setattr(store, "get_resume", lambda slug: prior)
    monkeypatch.setattr(store, "get_last_good_layout", lambda: None)
    assert pipeline.layout_seed("Anything") is None


@pytest.mark.parametrize("stored", [(6.0, 1.4), (8.2, 9.9), ("x", "y"), ()])
def test_off_grid_global_seed_is_ignored(monkeypatch, stored):
    from lumen_bridge import pipeline, store
    monkeypatch.setattr(store, "get_resume", lambda slug: None)
    monkeypatch.setattr(store, "get_last_good_layout", lambda: stored)
    assert pipeline.layout_seed("Anything") is None


def test_last_good_layout_round_trips():
    from lumen_bridge import store
    before = store.get_last_good_layout()
    try:
        store.set_last_good_layout(8.05, 1.65)
        assert store.get_last_good_layout() == (8.05, 1.65)
        store.set_last_good_layout(7.90, 1.45)          # overwrite, not append
        assert store.get_last_good_layout() == (7.90, 1.45)
    finally:
        if before:
            store.set_last_good_layout(*before)


# ── render isolation ────────────────────────────────────────────────
def test_subprocess_render_times_out_instead_of_hanging(tmp_path, monkeypatch):
    """A wedged rendercv must not hang the build or the API task polling it."""
    import subprocess

    def hang(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="rendercv", timeout=kwargs.get("timeout", 1))

    monkeypatch.setattr(layout.subprocess, "run", hang)
    text = emitter.build_yaml(fx.VALID_CONTENT, fx.JOB, 8.2, 1.4)
    with pytest.raises(layout.RenderError, match="did not finish within"):
        layout._render_subprocess(text, tmp_path / "out.pdf")


def test_warm_worker_render_times_out_instead_of_hanging(tmp_path, monkeypatch):
    """The default path pays startup once per worker but stays killable.

    Renders moved into long-lived worker processes because spawning a fresh
    interpreter per render cost 1.08s of the 1.77s each one took. That saving is
    only acceptable while a wedged render can still be abandoned, so the timeout
    is asserted on the path that actually runs.
    """
    class _WedgedWorker:
        """Accepts a request and never answers."""
        def __init__(self):
            self.stdin = _Sink()
            self.stdout = _NeverReady()
            self.killed = False

        def poll(self):
            return None

        def kill(self):
            self.killed = True

    class _Sink:
        def write(self, _data): pass
        def flush(self): pass

    class _NeverReady:
        def readline(self):
            import time
            time.sleep(30)          # outlives the timeout under test
            return ""

    wedged = _WedgedWorker()
    monkeypatch.setattr(layout, "_acquire_worker", lambda: wedged)
    monkeypatch.setattr(layout, "RENDER_TIMEOUT_S", 0.05)

    text = emitter.build_yaml(fx.VALID_CONTENT, fx.JOB, 8.2, 1.4)
    with pytest.raises(layout.RenderError, match="did not finish within"):
        layout.render(text, tmp_path / "out.pdf")
    assert wedged.killed, "a wedged worker must be killed, not returned to the pool"


def test_a_content_error_keeps_the_worker_alive(tmp_path, monkeypatch):
    """A bad resume is not a broken worker - throwing it away would refill the
    pool from scratch on every validation error."""
    class _Rejects:
        def __init__(self):
            self.stdin = _Sink2()
            self.stdout = _Says('{"ok": false, "err": "ValidationError: bad"}\n')
            self.killed = False

        def poll(self):
            return None

        def kill(self):
            self.killed = True

    class _Sink2:
        def write(self, _data): pass
        def flush(self): pass

    class _Says:
        def __init__(self, line): self.line = line
        def readline(self): return self.line

    worker = _Rejects()
    released: list = []
    monkeypatch.setattr(layout, "_acquire_worker", lambda: worker)
    monkeypatch.setattr(layout, "_release_worker", released.append)

    text = emitter.build_yaml(fx.VALID_CONTENT, fx.JOB, 8.2, 1.4)
    with pytest.raises(layout.RenderError, match="rendercv failed"):
        layout.render(text, tmp_path / "out.pdf")
    assert not worker.killed
    assert released == [worker]


def test_render_refuses_yaml_without_an_output_folder_line(tmp_path):
    text = emitter.build_yaml(fx.VALID_CONTENT, fx.JOB, 8.2, 1.4)
    stripped = re.sub(rf"^\s*{emitter.OUTPUT_FOLDER_KEY}:.*$", "", text, flags=re.MULTILINE)
    with pytest.raises(layout.RenderError, match="refusing to render"):
        layout.render(stripped, tmp_path / "out.pdf")


@pytest.mark.slow
def test_render_never_touches_the_shared_base_pdf(tmp_path):
    """Every variant shares cv.name, so an in-place render would clobber the base."""
    base = cfg.PDF_DIR / "Candidate_Name_CV.pdf"
    before = base.stat().st_mtime if base.exists() else None

    text = emitter.build_yaml(fx.VALID_CONTENT, fx.JOB, 8.2, 1.4)
    layout.render(text, tmp_path / "variant.pdf")

    after = base.stat().st_mtime if base.exists() else None
    assert before == after


@pytest.mark.slow
def test_render_produces_a_measurable_pdf(tmp_path):
    text = emitter.build_yaml(fx.VALID_CONTENT, fx.JOB, 8.2, 1.4)
    out = tmp_path / "variant.pdf"
    m = layout.render(text, out)

    assert out.exists() and out.stat().st_size > 10_000
    assert m["pages"] >= 1
    assert len(m["fills"]) == m["pages"]
    assert 0 < m["page1_fill"] <= 120


@pytest.mark.slow
def test_render_cleans_up_its_scratch_directory(tmp_path, monkeypatch):
    """render() removes the temp folder it created.

    Against the shared cfg.WORK_DIR this compared a global directory, so any
    concurrent build - a batch running in another terminal - created and removed
    scratch folders mid-test and failed it for reasons that had nothing to do
    with render(). Pointing WORK_DIR at the test's own tmp_path makes the
    assertion exact: whatever is left behind here was left by this call.
    """
    scratch = tmp_path / "work"
    scratch.mkdir()
    monkeypatch.setattr(cfg, "WORK_DIR", scratch)

    layout.render(emitter.build_yaml(fx.VALID_CONTENT, fx.JOB, 8.2, 1.4), tmp_path / "v.pdf")
    assert list(scratch.iterdir()) == []


@pytest.mark.slow
def test_render_surfaces_rendercv_errors(tmp_path):
    broken = emitter.build_yaml(fx.VALID_CONTENT, fx.JOB, 8.2, 1.4).replace(
        "theme: engineeringclassic", "theme: no_such_theme")
    with pytest.raises(layout.RenderError):
        layout.render(broken, tmp_path / "v.pdf")


# ── the search itself ───────────────────────────────────────────────
@pytest.mark.slow
def test_autofit_lands_inside_the_fill_window(tmp_path):
    fit = layout.autofit(fx.VALID_CONTENT, fx.JOB, tmp_path / "fit.pdf")

    assert fit["compliant"], f"no compliant layout found; trace={fit['trace']}"
    assert cfg.PAGE1_FILL_MIN < fit["measurement"]["page1_fill"] <= cfg.PAGE1_FILL_MAX
    assert fit["measurement"]["pages"] <= cfg.MAX_PAGES
    assert layout.check_spacing_rules(fit["font_pt"], fit["entry_ratio"]) == []


@pytest.mark.slow
def test_autofit_returns_the_yaml_matching_the_pdf_it_left_behind(tmp_path):
    out = tmp_path / "fit.pdf"
    fit = layout.autofit(fx.VALID_CONTENT, fx.JOB, out)
    assert f"font_size: {fit['font_pt']:.2f}pt" in fit["yaml"]
    # Fill is measured against the usable height for that compression level,
    # so the re-measure has to use the same level or it compares two scales.
    assert layout.measure(out, fit["compression"])["page1_fill"] == (
        fit["measurement"]["page1_fill"])


# ── parallel candidate search ───────────────────────────────────────
def test_batched_search_returns_the_same_winner_as_a_serial_scan(monkeypatch):
    """Renders run in parallel batches; priority order must still decide.

    A fake render makes only the 4th candidate compliant, so the batch that
    contains it has to return that one and not merely the first that fit.
    """
    from lumen_bridge import layout as L

    order = L._candidate_layouts(None, 0)
    winner = order[3]

    def fake_render(yaml_text, out_pdf, compression=0):
        import re
        font = float(re.search(r"font_size:\s*([\d.]+)pt", yaml_text).group(1))
        ratio_m = re.search(r"vertical_space_between_entries:\s*([\d.]+)em", yaml_text)
        ratio = round(float(ratio_m.group(1)) * font / (cfg.BULLET_RATIO * 0.530 * font), 2)
        out_pdf.parent.mkdir(parents=True, exist_ok=True)
        out_pdf.write_bytes(b"%PDF-1.4 fake")
        fill = 97.0 if (font, ratio) == (winner[0], round(winner[1], 2)) else 80.0
        return {"pages": 2, "page1_fill": fill, "fills": [fill, 40.0]}

    monkeypatch.setattr(L, "render", fake_render)
    attempts = []
    compliant, best = L._search_one_level(
        fx.VALID_CONTENT, fx.JOB, cfg.WORK_DIR / "probe.pdf", 0, None, attempts)

    assert compliant is not None, "the compliant candidate was missed"
    assert (compliant["font_pt"], compliant["entry_ratio"]) == winner
    assert best is not None, "near-misses should still be tracked"


def test_search_leaves_no_probe_files_behind(monkeypatch, tmp_path):
    """Each parallel worker renders to its own path; none may survive."""
    from lumen_bridge import layout as L

    def fake_render(yaml_text, out_pdf, compression=0):
        out_pdf.parent.mkdir(parents=True, exist_ok=True)
        out_pdf.write_bytes(b"%PDF-1.4 fake")
        return {"pages": 3, "page1_fill": 99.9, "fills": [99.9, 99.9, 10.0]}

    monkeypatch.setattr(L, "render", fake_render)
    out = tmp_path / "fit.pdf"
    L._search_one_level(fx.VALID_CONTENT, fx.JOB, out, 0, None, [])

    assert list(tmp_path.glob("*probe*")) == []


def test_worker_count_is_sane():
    # Upper bound tracks the config ceiling, not a fixed number: renders are
    # isolated subprocesses, so the useful limit is how many cores exist.
    assert 1 <= cfg.LAYOUT_WORKERS <= 12
    assert cfg.LAYOUT_WORKERS <= max(2, (os.cpu_count() or 4) // 2)


# ── render failures must be readable ────────────────────────────────
RENDERCV_BANNER = """A new version of RenderCV is available! You are using v2.3, and the latest
version is v2.8.

Welcome to RenderCV! Some useful links:
┌───────────────────┬───────────────────────────────────────────────────┐
│ Title             │                                              Link │
├───────────────────┼───────────────────────────────────────────────────┤
│ RenderCV App      │                              https://rendercv.com │
│ Documentation     │                         https://docs.rendercv.com │
└───────────────────┴───────────────────────────────────────────────────┘
│ 16 ms  Validating the input file has finished.                        │
│ 266 ms Rendering the Typst file to a PDF has started.                 │
360 ms -------------                     (2 out of 6 steps finished)
An error occurred:
cannot multiply dictionary with integer"""


def test_render_error_keeps_the_actual_error_not_the_banner():
    """The banner filled a head-truncated excerpt, hiding every real message."""
    detail = layout._render_error_detail(RENDERCV_BANNER)
    assert "cannot multiply dictionary with integer" in detail
    assert "A new version of RenderCV is available" not in detail
    assert "https://rendercv.com" not in detail


def test_render_error_detail_keeps_the_tail_when_long():
    noise = "\n".join(f"line {i}" for i in range(500))
    detail = layout._render_error_detail(noise + "\nAn error occurred:\nboom")
    assert detail.endswith("boom")
    assert len(detail) <= 1200


def test_render_error_detail_survives_empty_output():
    assert layout._render_error_detail("") == ""


# ── not tightening further than the content needs ───────────────────


def _fake_render_with_ceiling(ceiling: float):
    """A render where anything above `ceiling` pt spills onto a third page.

    Page-1 fill stays inside the window throughout, which is the whole point:
    page 1 cannot distinguish an over-tightened layout from a right-sized one,
    so only the page count and the last page's fill can.
    """
    import re

    def fake_render(yaml_text, out_pdf, compression=0):
        font = float(re.search(r"font_size:\s*([\d.]+)pt", yaml_text).group(1))
        out_pdf.parent.mkdir(parents=True, exist_ok=True)
        out_pdf.write_bytes(b"%PDF-1.4 fake")
        if font > ceiling:
            return {"pages": 3, "page1_fill": 98.0, "last_page_fill": 20.0,
                    "fills": [98.0, 98.0, 20.0]}
        last = 60.0 + (font - cfg.COMPRESSION_LEVELS[-1]["font_floor"]) * 120.0
        return {"pages": 2, "page1_fill": 98.0, "last_page_fill": last,
                "fills": [98.0, last]}

    return fake_render


def test_measure_reports_the_last_pages_fill(tmp_path):
    text = emitter.build_yaml(fx.VALID_CONTENT, fx.JOB, 8.2, 1.4)
    m = layout.render(text, tmp_path / "m.pdf")
    assert m["last_page_fill"] == m["fills"][-1]


def test_a_compressed_rung_does_not_ship_its_font_floor_when_a_larger_one_fits(
        monkeypatch, tmp_path):
    """The regression: the LinkedIn resume shipped at the 7.20pt floor with a
    tenth of page 2 blank while 7.45pt fit the same two pages."""
    from lumen_bridge import layout as L

    level = len(cfg.COMPRESSION_LEVELS) - 1
    ceiling = cfg.font_grid_for(level)[4]
    monkeypatch.setattr(L, "render", _fake_render_with_ceiling(ceiling))

    fit = L.autofit(fx.VALID_CONTENT, fx.JOB, tmp_path / "fit.pdf")

    assert fit["font_pt"] == ceiling, (
        f"shipped {fit['font_pt']}pt when {ceiling}pt also fit two pages")


def test_relaxing_never_breaks_the_page_cap(monkeypatch, tmp_path):
    from lumen_bridge import layout as L

    level = len(cfg.COMPRESSION_LEVELS) - 1
    ceiling = cfg.font_grid_for(level)[3]
    monkeypatch.setattr(L, "render", _fake_render_with_ceiling(ceiling))

    fit = L.autofit(fx.VALID_CONTENT, fx.JOB, tmp_path / "fit.pdf")

    assert fit["measurement"]["pages"] <= cfg.MAX_PAGES
    assert fit["font_pt"] <= ceiling


def test_relaxing_fills_the_last_page_further(monkeypatch, tmp_path):
    from lumen_bridge import layout as L

    level = len(cfg.COMPRESSION_LEVELS) - 1
    floor = cfg.COMPRESSION_LEVELS[level]["font_floor"]
    ceiling = cfg.font_grid_for(level)[4]
    monkeypatch.setattr(L, "render", _fake_render_with_ceiling(ceiling))

    fit = L.autofit(fx.VALID_CONTENT, fx.JOB, tmp_path / "fit.pdf")

    assert fit["font_pt"] > floor, "the search never left the font floor"
    assert fit["measurement"]["last_page_fill"] > 60.0


def _relax_probe_from_table(table):
    """A _probe stand-in driven by a font -> (pages, page1_fill, last_fill) table."""
    def probe(content, job, out_pdf, compression, font_pt, ratio, tag, attempts):
        key = min(table, key=lambda f: abs(f - font_pt))
        pages, page1, last = table[key]
        m = {"pages": pages, "page1_fill": page1, "fills": [page1, last],
             "last_page_fill": last, "usable_height_pt": 700.0}
        attempts.append({"font_pt": font_pt, "ratio": ratio, "tag": tag})
        return (f"yaml@{font_pt}", m)
    return probe


def test_a_full_page_one_is_not_mistaken_for_the_font_ceiling(monkeypatch, tmp_path):
    """Overshooting the page-1 window must not end the walk early.

    Page-1 fill rises with font size and never comes back down, so a step
    rejected for exceeding PAGE1_FILL_MAX was being read as "nothing larger
    fits" - the same signal a genuine page-count overflow gives. Measured
    effect: the walk stopped at 7.60pt leaving page 2 at 90%, when 7.65pt held
    the same two pages and filled it to 92.5%. Only the page COUNT is a ceiling.
    """
    from lumen_bridge import layout as L

    table = {
        7.50: (2, 98.0, 86.0),      # start: page 2 has real slack
        7.55: (2, 98.4, 88.0),
        7.60: (2, 98.8, 90.0),      # still under the page-1 cap
        7.65: (2, 99.2, 92.5),      # over the cap, but page 2 is now healthy
        7.70: (2, 99.6, 95.0),
        7.80: (3, 99.9, 20.0),      # the real ceiling: a third page
    }
    monkeypatch.setattr(L, "_probe", _relax_probe_from_table(table))

    winner = {"yaml": "yaml@7.5", "font_pt": 7.50, "entry_ratio": 1.4,
              "compression": 2, "distance": 0.0,
              "measurement": {"pages": 2, "page1_fill": 98.0,
                              "fills": [98.0, 86.0], "last_page_fill": 86.0,
                              "usable_height_pt": 700.0}}

    out = L._relax({}, {}, tmp_path / "x.pdf", winner, [])

    assert out["font_pt"] > 7.60, (
        f"stopped at {out['font_pt']}pt with page 2 at "
        f"{out['measurement']['fills'][1]}% - a brim-full page 1 is not the ceiling")
    assert out["measurement"]["pages"] <= cfg.MAX_PAGES
    assert out["measurement"]["last_page_fill"] >= cfg.LAST_PAGE_FILL_MIN


def test_a_full_last_page_does_not_license_overshooting_page_one(monkeypatch, tmp_path):
    """The page-1 window still binds when there is no slack to reclaim.

    Relaxing keeps growing the font while the layout stays inside the window -
    that is its contract. Stepping *past* the window is a concession made only
    to fill a slack last page, so a resume whose last page is already full must
    stop at the largest in-window font rather than cram page 1 further.
    """
    from lumen_bridge import layout as L

    table = {
        7.50: (2, 96.0, 93.0),      # last page already above the minimum
        7.55: (2, 97.0, 95.0),
        7.60: (2, 98.5, 97.0),      # largest font still inside the window
        7.65: (2, 99.4, 98.0),      # over the window - must NOT be taken
    }
    monkeypatch.setattr(L, "_probe", _relax_probe_from_table(table))
    winner = {"yaml": "y", "font_pt": 7.50, "entry_ratio": 1.4, "compression": 2,
              "distance": 0.0,
              "measurement": {"pages": 2, "page1_fill": 96.0,
                              "fills": [96.0, 93.0], "last_page_fill": 93.0,
                              "usable_height_pt": 700.0}}

    out = L._relax({}, {}, tmp_path / "x.pdf", winner, [])
    assert out["font_pt"] == 7.60, "should grow to the largest in-window font"
    assert out["measurement"]["page1_fill"] <= cfg.PAGE1_FILL_MAX


def test_house_style_is_not_relaxed(monkeypatch, tmp_path):
    """Level 0 searches outward from house style, so it has no tightening bias
    to undo - widening it would restyle every resume already shipping there."""
    from lumen_bridge import layout as L

    calls = []

    def fake_render(yaml_text, out_pdf, compression=0):
        calls.append(compression)
        out_pdf.parent.mkdir(parents=True, exist_ok=True)
        out_pdf.write_bytes(b"%PDF-1.4 fake")
        return {"pages": 2, "page1_fill": 95.0, "last_page_fill": 30.0,
                "fills": [95.0, 30.0]}

    monkeypatch.setattr(L, "render", fake_render)
    fit = L.autofit(fx.VALID_CONTENT, fx.JOB, tmp_path / "fit.pdf")

    assert fit["compression"] == 0
    assert (fit["font_pt"], fit["entry_ratio"]) == L._candidate_layouts(None, 0)[0]


def test_relaxing_stops_at_the_first_font_that_cannot_fit(monkeypatch, tmp_path):
    """Page count rises with font size, so the search must not sweep the whole
    grid past the ceiling - that would cost a full render per wasted step."""
    from lumen_bridge import layout as L

    level = len(cfg.COMPRESSION_LEVELS) - 1
    grid = cfg.font_grid_for(level)
    ceiling = grid[2]
    seen = []
    base = _fake_render_with_ceiling(ceiling)

    def fake_render(yaml_text, out_pdf, compression=0):
        import re
        font = float(re.search(r"font_size:\s*([\d.]+)pt", yaml_text).group(1))
        seen.append((compression, font))
        return base(yaml_text, out_pdf, compression)

    monkeypatch.setattr(L, "render", fake_render)
    L.autofit(fx.VALID_CONTENT, fx.JOB, tmp_path / "fit.pdf")

    # Only the rung being relaxed is in question. autofit walks the ladder from
    # house style, so the looser rungs contribute one corner probe each, at
    # their own (larger) fonts - those are not _relax overshooting.
    on_rung = [font for compression, font in seen if compression == level]
    # One font above the ceiling is probed to discover the ceiling; nothing above that.
    assert max(on_rung) <= grid[3], f"kept probing past the ceiling: {sorted(set(on_rung))}"


def test_an_underfilled_last_page_is_reported():
    note = layout.underfilled_last_page(
        {"pages": 2, "last_page_fill": cfg.LAST_PAGE_FILL_MIN - 10, "fills": []})
    assert note and "only" in note


def test_a_well_filled_last_page_is_not_reported():
    assert layout.underfilled_last_page(
        {"pages": 2, "last_page_fill": cfg.LAST_PAGE_FILL_MIN + 1, "fills": []}) is None


def test_a_single_page_resume_is_never_flagged():
    """Page 1 has its own window; the last-page check must not double-judge it."""
    assert layout.underfilled_last_page(
        {"pages": 1, "last_page_fill": 40.0, "fills": [40.0]}) is None


def test_the_last_page_note_reaches_the_caller(monkeypatch, tmp_path):
    from lumen_bridge import layout as L

    def fake_render(yaml_text, out_pdf, compression=0):
        out_pdf.parent.mkdir(parents=True, exist_ok=True)
        out_pdf.write_bytes(b"%PDF-1.4 fake")
        return {"pages": 2, "page1_fill": 95.0, "last_page_fill": 30.0,
                "fills": [95.0, 30.0]}

    monkeypatch.setattr(L, "render", fake_render)
    fit = L.autofit(fx.VALID_CONTENT, fx.JOB, tmp_path / "fit.pdf")

    assert fit["note"] and "30%" in fit["note"]


def test_relaxing_leaves_no_probe_files_behind(monkeypatch, tmp_path):
    from lumen_bridge import layout as L

    level = len(cfg.COMPRESSION_LEVELS) - 1
    monkeypatch.setattr(L, "render",
                        _fake_render_with_ceiling(cfg.font_grid_for(level)[5]))
    out = tmp_path / "fit.pdf"
    L.autofit(fx.VALID_CONTENT, fx.JOB, out)

    assert [p.name for p in tmp_path.glob("*relax*")] == []
