"""Two pages is a hard cap, but content is the last thing sacrificed to it.

The order is fixed: spacing compression (loses nothing), then MERGE points so
two bullets become one carrying both facts, and only then REMOVE the single
weakest point. These tests pin that order, and pin the speed fix that stops
every build re-searching compression rungs it already knows are too loose.
"""
from __future__ import annotations

import pytest

from lumen_bridge import config as cfg
from lumen_bridge import layout, pipeline, prompts, validators
from . import fixtures as fx


# ── the ladder runs in order and stops as soon as it fits ───────────
class _Layout:
    """Fails ContentTooLongError until `fits_after` condense passes have run."""

    def __init__(self, fits_after: int):
        self.fits_after = fits_after
        self.calls = 0

    def __call__(self, content, job, out_pdf, seed=None, seed_compression=None):
        used = self.calls
        self.calls += 1
        if used < self.fits_after:
            raise layout.ContentTooLongError("does not fit")
        return {
            "yaml": "cv: {}", "measurement": {"pages": 2, "page1_fill": 97.0,
                                              "fills": [97.0, 60.0], "usable_height_pt": 700.0},
            "spacing": {}, "font_pt": 7.8, "entry_ratio": 1.4,
            "compression": 0, "compression_label": "x",
            "compliant": True, "attempts": 1, "trace": [], "note": None,
        }


def _run(monkeypatch, fits_after):
    """Drive _fit_or_condense with a scripted layout and a recording model."""
    modes: list[str] = []
    fake_layout = _Layout(fits_after)
    monkeypatch.setattr(layout, "autofit", fake_layout)

    def fake_condense(job, content, mode):
        modes.append(mode)
        return f"CONDENSE:{mode}"

    monkeypatch.setattr(prompts, "condense_prompt", fake_condense)
    from lumen_bridge import llm
    monkeypatch.setattr(llm, "ask_json", lambda system, user: fx.mutate(lambda c: None))
    monkeypatch.setattr(pipeline, "layout_seed", lambda slug: None)

    content, fit, notes = pipeline._fit_or_condense(
        fx.mutate(lambda c: None), fx.JOB, object(), "Slug", None, lambda *a: None
    )
    return modes, notes, fake_layout


def test_content_that_already_fits_is_never_condensed(monkeypatch):
    modes, notes, _ = _run(monkeypatch, fits_after=0)
    assert modes == [] and notes == []


def test_merging_is_tried_before_any_removal(monkeypatch):
    """One pass of overflow must merge, never jump straight to removing."""
    modes, notes, _ = _run(monkeypatch, fits_after=1)
    assert modes == ["merge"]
    assert "trim" not in notes


def test_removal_only_happens_after_every_merge_pass(monkeypatch):
    modes, _, _ = _run(monkeypatch, fits_after=cfg.OVERFLOW_MERGE_ROUNDS + 1)
    assert modes[:cfg.OVERFLOW_MERGE_ROUNDS] == ["merge"] * cfg.OVERFLOW_MERGE_ROUNDS
    assert modes[cfg.OVERFLOW_MERGE_ROUNDS] == "trim"


def test_the_ladder_gives_up_rather_than_shipping_three_pages(monkeypatch):
    with pytest.raises(layout.ContentTooLongError):
        _run(monkeypatch, fits_after=99)


def test_the_merge_budget_is_not_paid_on_every_build(monkeypatch):
    """Merge rounds went 2 -> 4 -> 6 chasing failures, and 6 was treating the
    symptom. Each round is a model call PLUS a full layout search, so the ladder
    was the dominant cost of a build and it ran on most of them.

    The fix is upstream: weighting project depth by relevance removes ~6 lines
    before layout runs at all, which is most of what the merges were clawing
    back. With less to recover, 3 is enough - and prune now covers the tail
    case that 6 existed for.
    """
    assert cfg.OVERFLOW_MERGE_ROUNDS == 3
    modes, _, _ = _run(monkeypatch, fits_after=3)
    assert modes == ["merge"] * 3, "three merges must not reach trim"


def test_project_depth_is_weighted_so_overflow_is_rarer():
    """The sixth bullet on the project this employer does not care about is the
    one that pushes the page - it costs a merge round and earns nothing."""
    assert cfg.DEEP_PROJECT_COUNT == 2
    assert cfg.DEEP_PROJECT_FALLBACK == 5
    assert cfg.DEEP_PROJECT_FALLBACK < cfg.PROJECT_BULLET_TARGET
    # Still inside the validator's accepted band, so the new target creates no
    # repair churn of its own.
    assert cfg.CORE_BULLETS[0] <= cfg.DEEP_PROJECT_FALLBACK <= cfg.CORE_BULLETS[1]


def test_the_generator_asks_for_the_weighted_split():
    text = prompts._rulebook()
    assert "WEIGHTED BY RELEVANCE" in text
    assert f"CLOSEST to this job description carry {cfg.PROJECT_BULLET_TARGET}" in text
    assert f"Every other project carries {cfg.DEEP_PROJECT_FALLBACK}" in text


# ── prune: the final rung before a build produces nothing ────────────
def test_prune_runs_only_after_merging_and_trimming(monkeypatch):
    """It is the only step that can remove more than one point, so it is last."""
    after = cfg.OVERFLOW_MERGE_ROUNDS + cfg.OVERFLOW_TRIM_ROUNDS
    modes, _, _ = _run(monkeypatch, fits_after=after + 1)
    assert modes[:cfg.OVERFLOW_MERGE_ROUNDS] == ["merge"] * cfg.OVERFLOW_MERGE_ROUNDS
    assert modes[cfg.OVERFLOW_MERGE_ROUNDS:after] == ["trim"] * cfg.OVERFLOW_TRIM_ROUNDS
    assert modes[after] == "prune"


def test_prune_targets_the_least_relevant_projects_not_the_whole_document():
    """Both build_v12 failures walked the entire merge+trim ladder and were
    still over. Removing one bullet from anywhere is too small an instrument at
    that point; concentrating the loss on what this employer is least likely to
    read is the cheapest remaining option."""
    text = prompts.condense_prompt(fx.JOB, fx.mutate(lambda c: None), "prune")
    assert "RANK THE PROJECTS" in text
    assert "least relevant" in text


def test_prune_thins_projects_and_never_guts_or_drops_one():
    """The instruction is one or two POINTS from the least relevant projects -
    not shrinking a project down, and never removing a project."""
    text = prompts.condense_prompt(fx.JOB, fx.mutate(lambda c: None), "prune")
    assert "at most two points in total" in text
    assert "do NOT remove a project" in text
    assert str(cfg.ABSOLUTE_BULLET_FLOOR) in text


def test_prune_still_obeys_keyword_survival():
    """The rule that makes any removal safe: a point naming the only occurrence
    of a term the posting asks for is never removable, however irrelevant its
    project."""
    text = prompts.condense_prompt(fx.JOB, fx.mutate(lambda c: None), "prune")
    assert "KEYWORD SURVIVAL STILL APPLIES" in text
    assert "ONLY occurrence" in text


def test_prune_shares_the_trim_floor_rather_than_getting_a_lower_one():
    """A pruned project is still a project."""
    short = fx.mutate(lambda c: None)
    while len(short["projects"][3]["highlights"]) > cfg.ABSOLUTE_BULLET_FLOOR:
        short["projects"][3]["highlights"].pop()
    assert not [i for i in validators.validate_content(
        short, fx.JOB, overflow_trimmed=True) if "bullets" in i]


def test_a_pruned_build_says_so(monkeypatch):
    out = " ".join(pipeline.gate_summary(_result(["merge", "trim", "prune"]), stage="build"))
    assert "FINAL RESORT" in out
    assert "FURTHEST from this job description" in out


def test_removal_stays_scarce_even_though_merging_got_cheaper():
    """Trim is the only step that loses a point, so widening the merge budget
    must not quietly widen this one too."""
    assert cfg.OVERFLOW_TRIM_ROUNDS == 2


def test_the_tail_is_covered_by_prune_rather_than_by_more_merging():
    """A build in 23 exhausted 3 merges, 2 trims and 2 prunes and still failed,
    so the ladder needed one more rung. The extra round went to prune, not to
    merging - cheaper in time and tokens, and paid for in content rather than
    in a lost build.

    The ordering guarantee is what makes that safe: every lossless pass still
    runs first, so prune is only ever reached by a build that merging could not
    rescue anyway.
    """
    assert cfg.OVERFLOW_PRUNE_ROUNDS == 3
    assert cfg.OVERFLOW_MERGE_ROUNDS == 3
    ladder = ((["merge"] * cfg.OVERFLOW_MERGE_ROUNDS)
              + (["trim"] * cfg.OVERFLOW_TRIM_ROUNDS)
              + (["prune"] * cfg.OVERFLOW_PRUNE_ROUNDS))
    assert ladder.index("prune") > ladder.index("trim") > ladder.index("merge")


def test_a_build_needing_the_whole_ladder_still_reaches_the_last_prune(monkeypatch):
    total = (cfg.OVERFLOW_MERGE_ROUNDS + cfg.OVERFLOW_TRIM_ROUNDS
             + cfg.OVERFLOW_PRUNE_ROUNDS)
    modes, _, _ = _run(monkeypatch, fits_after=total)
    assert modes.count("prune") == cfg.OVERFLOW_PRUNE_ROUNDS
    assert len(modes) == total


# ── the prompts say the right thing in each mode ────────────────────
def test_merge_mode_forbids_losing_a_fact():
    text = prompts.condense_prompt(fx.JOB, fx.mutate(lambda c: None), "merge")
    assert "do not delete any fact" in text.lower()
    assert f"Never go below {cfg.CORE_BULLETS[0]}" in text


def test_trim_mode_is_labelled_last_resort_and_removes_one_bullet():
    text = prompts.condense_prompt(fx.JOB, fx.mutate(lambda c: None), "trim")
    assert "last resort" in text.lower()
    assert "Remove ONE bullet per pass" in text
    assert str(cfg.ABSOLUTE_BULLET_FLOOR) in text


def test_trim_removes_only_a_point_whose_keywords_survive_elsewhere():
    """Removal is allowed, losing a keyword is not. Every term the bullet names
    has to appear somewhere else in the resume before it can go - so the trim
    costs a line, never the coverage that line was providing."""
    text = prompts.condense_prompt(fx.JOB, fx.mutate(lambda c: None), "trim")
    assert "KEYWORD SURVIVAL FIRST" in text
    assert "still appears somewhere else in this resume" in text
    assert "ONLY occurrence" in text


# ── a removed point is always reported, never silent ────────────────
def _result(condensed):
    return {
        "match_score": 96.0,
        "layout": {"pages": 2, "page1_fill": 97.0, "compression": 0,
                   "compression_label": "house default", "condensed": condensed},
        "gates": {"page_fill_ok": True, "page_count_ok": True, "spacing_ok": True,
                  "soundness_ok": True, "match_ok": True, "build_match_ok": True,
                  "rules_ok": True, "spacing_problems": [], "soundness_issues": [],
                  "content_violations": []},
    }


def test_a_merge_is_reported_as_lossless():
    out = " ".join(pipeline.gate_summary(_result(["merge"]), stage="build"))
    assert "merge pass" in out and "No fact was dropped" in out


def test_a_removed_point_is_flagged_as_last_resort():
    out = " ".join(pipeline.gate_summary(_result(["merge", "trim"]), stage="build"))
    assert "LAST RESORT" in out
    assert "loses content" in out


def test_no_condensing_reports_nothing_about_it():
    out = " ".join(pipeline.gate_summary(_result([]), stage="build"))
    assert "merge" not in out and "LAST RESORT" not in out


# ── the trimmed floor is only reachable through the ladder ──────────
def test_a_four_bullet_project_is_rejected_by_default():
    short = fx.mutate(lambda c: c["projects"][3]["highlights"].pop())
    short = fx.mutate(lambda c: None) if False else short
    while len(short["projects"][3]["highlights"]) > cfg.ABSOLUTE_BULLET_FLOOR:
        short["projects"][3]["highlights"].pop()
    issues = " ".join(validators.validate_content(short, fx.JOB))
    assert "needs 5-6 bullets" in issues


def test_the_overflow_trim_flag_lowers_the_floor_to_the_absolute_minimum():
    short = fx.mutate(lambda c: None)
    while len(short["projects"][3]["highlights"]) > cfg.ABSOLUTE_BULLET_FLOOR:
        short["projects"][3]["highlights"].pop()
    issues = validators.validate_content(short, fx.JOB, overflow_trimmed=True)
    assert not [i for i in issues if "bullets" in i]


def test_even_the_trim_flag_will_not_accept_going_below_the_absolute_floor():
    short = fx.mutate(lambda c: None)
    while len(short["projects"][3]["highlights"]) > cfg.ABSOLUTE_BULLET_FLOOR - 1:
        short["projects"][3]["highlights"].pop()
    issues = " ".join(validators.validate_content(short, fx.JOB, overflow_trimmed=True))
    assert "bullets" in issues


# ── how many rounds a build earns ────────────────────────────────────
@pytest.mark.parametrize("score", [None, 19.0, 55.0, 69.9, 74.0, 88.0, 100.0])
def test_every_build_gets_the_same_number_of_rounds(score):
    """Extra rounds for low scorers were a fix aimed at the wrong cause.

    Those builds scored low because their gaps never reached the generator -
    every "3 years of experience with <technology>" line was classed unclosable
    and dropped - so the extra passes re-ran a full layout search with nothing
    new to act on, costing minutes per resume and moving the score nowhere.
    """
    from lumen_bridge import generate
    assert generate._round_budget({"match_score": score}) == cfg.MATCH_ROUNDS
    assert generate._round_budget({}) == cfg.MATCH_ROUNDS


# ── speed: a hopeless rung costs one render, not a full grid sweep ────
def test_autofit_always_starts_at_house_style(monkeypatch):
    """The ladder is walked from level 0 on every build, whatever the history.

    Starting at the rung a previous build settled on was tried as a speed-up and
    silently over-compressed anything whose content had since shrunk: a resume
    that fitted at house style shipped with margins and header reclaimed,
    because the looser rungs were never attempted. The corner probe made the
    shortcut unnecessary - skipping past levels 0 and 1 costs two renders now,
    not the ~160 that motivated it.
    """
    seen: list[int] = []

    def fake_search(content, job, out_pdf, compression, seed, attempts,
                    seed_compression=None):
        seen.append(compression)
        return None, None

    monkeypatch.setattr(layout, "_search_one_level", fake_search)
    with pytest.raises(layout.ContentTooLongError):
        layout.autofit({}, fx.JOB, __import__("pathlib").Path("x.pdf"))
    assert seen == list(range(len(cfg.COMPRESSION_LEVELS)))
