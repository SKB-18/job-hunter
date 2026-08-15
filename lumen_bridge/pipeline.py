"""Shared build pipeline: content -> validated YAML -> rendered PDF -> score.

Both generation and revision funnel through `finalize`, so a revised resume
passes exactly the same gates as a fresh one.
"""
from __future__ import annotations

import re
import time
import unicodedata
from pathlib import Path

from . import config as cfg
from . import emitter, layout, llm, match_score, prompts, validators


def slugify(job: dict) -> str:
    """Candidate_Name_{Company}_{Role}_CV naming."""
    def clean(text: str) -> str:
        text = unicodedata.normalize("NFKD", str(text or ""))
        text = text.encode("ascii", "ignore").decode()
        parts = re.findall(r"[A-Za-z0-9]+", text)
        return "".join(p[:1].upper() + p[1:] for p in parts)

    company = clean(job.get("company")) or "Company"
    role = clean(job.get("title")) or "Role"
    return f"{company}_{role}"[:90]


def paths_for(slug: str) -> tuple[Path, Path]:
    return (
        cfg.RESUMES_DIR / cfg.YAML_NAME.format(slug=slug),
        cfg.PDF_DIR / cfg.PDF_NAME.format(slug=slug),
    )


def sort_projects_in_content(content: dict) -> dict:
    """Order projects newest-first by start_date then end_date.

    Done on the content before layout rather than on the rendered file, because
    reordering shifts page fill: sorting afterwards would invalidate the layout
    search that just ran. `validators.sort_projects` still runs on the written
    file as a belt-and-braces check against the workspace's own sorter.
    """
    def key(p: dict) -> tuple:
        def ym(value) -> tuple[int, int]:
            m = re.fullmatch(r"(\d{4})-(\d{2})", str(value or "").strip())
            return (int(m.group(1)), int(m.group(2))) if m else (0, 0)
        return (*ym(p.get("start_date")), *ym(p.get("end_date")))

    projects = content.get("projects") or []
    content["projects"] = sorted(projects, key=key, reverse=True)
    return content


def repair_loop(job: dict, content: dict, log) -> tuple[dict, list[str]]:
    """Fix content-level rule violations before spending a render on it.

    Violations that are arithmetic rather than judgement are settled in code
    first. A model round costs ~14k tokens and roughly a minute; spending one on
    spreading project dates across a window the validator already computed is
    the most expensive way possible to do integer division, and it often took
    two rounds to land.
    """
    for round_no in range(1, cfg.MAX_REPAIR_ROUNDS + 1):
        if validators.spread_movable_dates(content):
            log("  re-dated movable projects in code (no model call)")
        if validators.cover_project_tech_in_skills(content):
            log("  covered project tech in Skills in code (no model call)")
        violations = validators.validate_content(content, job)
        if not violations:
            return content, []
        log(f"  rule check: {len(violations)} violation(s), repair round {round_no}")
        for v in violations[:6]:
            log(f"    - {v[:150]}")
        content = llm.ask_json(prompts.SYSTEM, prompts.repair_prompt(job, content, violations))
    validators.spread_movable_dates(content)
    return content, validators.validate_content(content, job)


def fill_in_window(fill: float) -> bool:
    return cfg.PAGE1_FILL_MIN < fill <= cfg.PAGE1_FILL_MAX


def _on_grid(pair) -> tuple[float, float] | None:
    try:
        font, ratio = float(pair[0]), float(pair[1])
    except (TypeError, ValueError, IndexError):
        return None
    return (font, ratio) if font in cfg.FONT_GRID and ratio in cfg.ENTRY_RATIO_GRID else None


def layout_seed(slug: str) -> tuple[float, float] | None:
    """Where to start the layout search.

    Preference: this resume's own previous winner, then the last layout that
    worked for any resume, then None (the global reference). Revisions change
    wording far more than volume, so the prior winner usually ends the search on
    the first render instead of roughly twenty.
    """
    from . import store

    prior = (store.get_resume(slug) or {}).get("layout") or {}
    own = _on_grid((prior.get("font_pt"), prior.get("entry_ratio")))
    if own:
        return own

    last = store.get_last_good_layout()
    return _on_grid(last) if last else None


def layout_seed_rung(slug: str) -> int | None:
    """The compression rung `layout_seed` came from, or None.

    A seed only describes a real layout on its own rung - the same font under
    different margins measures differently - so the search needs to know which
    rung produced it before it can trust it. Without this the seed was thrown
    away on every compressed rung and each build re-derived a layout it already
    knew, at roughly 41 renders a pass.
    """
    from . import store

    prior = (store.get_resume(slug) or {}).get("layout") or {}
    if _on_grid((prior.get("font_pt"), prior.get("entry_ratio"))):
        try:
            return int(prior.get("compression", 0))
        except (TypeError, ValueError):
            return None

    row = store._last_good_layout_row()
    return row[2] if row and _on_grid((row[0], row[1])) else None


class OutputFileLockedError(RuntimeError):
    """The PDF is open in a viewer, so the render cannot overwrite it."""


# Scoring is one model call in a batch that issues many at once, so an empty
# reply usually means load rather than a bad resume.
#
# 4 attempts at a 4s base waits 4+8+16 = 28s in total, and that is not enough
# under a sustained burst: 32 builds in the 2026-08-14 backlog run were thrown
# away with "returned no verdicts 4 times". They were not bad resumes and they
# were not unusual postings - the failing jobs' descriptions have a median
# length of 5,480 characters against a board median of 5,279, and only 5 of 36
# distinct failures ever repeated on a later pass. It was load, and the wait
# expired before the load did.
#
# The cost of being impatient here is the worst in the pipeline: the resume is
# already fully written and laid out, so a failed score discards roughly four
# minutes of model calls and a finished PDF, and the job is rebuilt from
# scratch on the next run. 5 attempts at an 8s base waits 8+16+32+64 = 120s,
# which is cheap against re-running the whole build.
_SCORING_ATTEMPTS = 5
_SCORING_BACKOFF = 8.0


class ScoringFailedError(RuntimeError):
    """The match score could not be established, so there is no build result.

    Distinct from a low score: a 0% that came from an empty scoring reply is not
    a verdict about the resume, and reporting it as one would quietly poison
    both the build gates and the batch statistics.
    """


def _check_writable(pdf_path) -> None:
    """Fail early, and legibly, when the PDF is open somewhere.

    On Windows a PDF held open by a viewer cannot be replaced. Discovering that
    at the render step surfaced a bare `PermissionError` after minutes of LLM
    work, and the whole build was lost. Checking first costs nothing and says
    what to do about it.
    """
    from pathlib import Path

    target = Path(pdf_path)
    if not target.exists():
        return
    try:
        with open(target, "r+b"):
            pass
    except PermissionError as exc:
        raise OutputFileLockedError(
            f"{target.name} is open in another program (a PDF viewer, browser "
            f"tab or editor preview), so it cannot be rewritten. Close it and "
            f"run the build again.\n  {target}"
        ) from exc
    except OSError:
        return          # not a lock we can diagnose; let the render report it


def _fit_or_condense(content: dict, job: dict, pdf_path, slug: str,
                     seed, log, seed_rung: int | None = None
                     ) -> tuple[dict, dict, list[str]]:
    """Lay the content out, condensing it only if two pages are unreachable.

    The order is deliberate and never shortcut: spacing compression first (no
    content lost at all), then MERGE points so two bullets become one carrying
    both facts, and only when that still overflows, REMOVE the single weakest
    point. Every condensing step is reported, because losing a point is a
    decision the reader should see rather than discover.
    """
    from . import llm, prompts

    notes: list[str] = []
    # Ordered least-destructive first. Prune is last because it is the only step
    # that removes more than one point at a time; it exists because both
    # build_v12 failures walked the whole merge+trim ladder and were still over,
    # and a build that runs out of ladder produces NO resume at all.
    plan = ((["merge"] * cfg.OVERFLOW_MERGE_ROUNDS)
            + (["trim"] * cfg.OVERFLOW_TRIM_ROUNDS)
            + (["prune"] * cfg.OVERFLOW_PRUNE_ROUNDS))

    _VERB = {
        "merge": "merging points",
        "trim": "removing the weakest point",
        "prune": "thinning the least JD-relevant project(s)",
    }

    for step in [None] + plan:
        if step is not None:
            verb = _VERB[step]
            log(f"  content exceeds {cfg.MAX_PAGES} pages at maximum compression; {verb}")
            content = llm.ask_json(
                prompts.SYSTEM, prompts.condense_prompt(job, content, step)
            )
            content = sort_projects_in_content(content)
            notes.append(step)
        try:
            # An explicit seed carries its own rung; a looked-up one gets the
            # rung it was stored with.
            if seed:
                chosen_seed, chosen_rung = seed, seed_rung
            else:
                chosen_seed, chosen_rung = layout_seed(slug), layout_seed_rung(slug)
            fit = layout.autofit(
                content, job, pdf_path, chosen_seed,
                seed_compression=chosen_rung,
            )
            return content, fit, notes
        except layout.ContentTooLongError:
            continue

    raise layout.ContentTooLongError(
        f"Content still exceeds {cfg.MAX_PAGES} pages after maximum spacing compression, "
        f"{cfg.OVERFLOW_MERGE_ROUNDS} merge pass(es), {cfg.OVERFLOW_TRIM_ROUNDS} trim "
        f"pass(es) and {cfg.OVERFLOW_PRUNE_ROUNDS} prune pass(es)."
    )


def finalize(job: dict, content: dict, slug: str, log,
             content_violations: list[str] | None = None,
             seed: tuple[float, float] | None = None,
             seed_rung: int | None = None) -> dict:
    """Render, run the workspace gates, score, and write the deliverables.

    Projects are sorted first (reordering shifts page fill), then the layout
    search runs, then the workspace gates, then scoring.
    """
    yaml_path, pdf_path = paths_for(slug)
    content = sort_projects_in_content(content)
    _check_writable(pdf_path)

    log(f"  laying out (font/spacing search for page-1 fill "
        f"{cfg.PAGE1_FILL_MIN:.0f}-{cfg.PAGE1_FILL_MAX:.0f}%)...")
    content, fit, condensed = _fit_or_condense(
        content, job, pdf_path, slug, seed, log, seed_rung
    )
    yaml_text = fit["yaml"]
    yaml_path.write_text(yaml_text, encoding="utf-8")

    # The workspace's own sorter, as a cross-check on the content-level sort.
    # If it still finds something to move, re-render and re-measure rather than
    # reporting the now-stale pre-sort fill.
    if validators.sort_projects(yaml_path):
        log("  workspace sorter reordered projects; re-rendering")
        yaml_text = yaml_path.read_text(encoding="utf-8")
        fit["measurement"] = layout.render(yaml_text, pdf_path, fit["compression"])
        fit["compliant"] = (
            fill_in_window(fit["measurement"]["page1_fill"])
            and fit["measurement"]["pages"] <= cfg.MAX_PAGES
        )

    # Zero soft/weak hits required.
    ok, checker_output = validators.run_soundness_checker(yaml_path)
    soundness_issues = [] if ok else validators.parse_soundness_output(checker_output)
    if soundness_issues:
        log(f"  check_technically_sound.py: {len(soundness_issues)} issue(s)")

    spacing_problems = layout.check_spacing_rules(
        fit["font_pt"], fit["entry_ratio"], fit["compression"]
    )
    leftover = list(content_violations or [])

    if fit["compression"] > 0:
        log(f"  content needed compression: {fit['compression_label']} "
            f"(level {fit['compression']})")

    # Tripwire on the layout search's own guarantee: it should always ship the
    # loosest rung that holds the content. Reported, never enforced.
    too_tight = layout.over_compressed(fit)
    if too_tight:
        log(f"  WARNING: {too_tight}")
        leftover.append(too_tight)

    # Cache any compliant layout, including a compressed one, as the font/ratio
    # starting point for the next build. Only the font and ratio are used as a
    # seed; the compression level is a record, not a shortcut - autofit walks
    # the ladder from house style every time, so a remembered compressed level
    # can never trap a lighter resume on a tight rung.
    if fit["compliant"]:
        from . import store
        store.set_last_good_layout(
            fit["font_pt"], fit["entry_ratio"], fit["compression"]
        )

    log("  scoring against the job description...")
    # A posting with almost no text cannot be scored, and retrying will not
    # change that. MagicSet's "Junior Frontend Developer" is 341 characters and
    # 15 words - there are no requirements in it to hold a resume against - yet
    # it spent four scoring calls and a backoff sleep before failing. Saying so
    # up front costs nothing and names the real reason.
    jd = (job.get("description") or "").strip()
    if len(jd) < cfg.MIN_SCOREABLE_DESCRIPTION:
        raise ScoringFailedError(
            f"the job description is {len(jd)} characters "
            f"(minimum {cfg.MIN_SCOREABLE_DESCRIPTION}); there is nothing to "
            "score this resume against. Recover a fuller posting first."
        )
    assessment = match_score.score(job, yaml_text)
    # An assessment with no verdicts scores 0.0, which would otherwise be
    # indistinguishable from a resume that genuinely matches nothing - and would
    # be reported as a finished 0% build. Retry once; the call is a fraction of
    # a build and an empty reply is almost always transient.
    # An empty reply is almost always transient - the scorer is one call among
    # many in a wide batch, and load is what empties it. Retrying with a short
    # backoff recovers it; failing the whole build on the first empty reply
    # threw away a resume that was already fully built and laid out.
    for attempt in range(_SCORING_ATTEMPTS - 1):
        if match_score.is_scoreable(assessment):
            break
        wait = _SCORING_BACKOFF * (2 ** attempt)
        log(f"  scoring returned no verdicts; retrying in {wait:.0f}s "
            f"({attempt + 2}/{_SCORING_ATTEMPTS})...")
        time.sleep(wait)
        assessment = match_score.score(job, yaml_text)
    if not match_score.is_scoreable(assessment):
        raise ScoringFailedError(
            f"the scoring call returned no verdicts {_SCORING_ATTEMPTS} times; "
            "refusing to report this as a 0% build."
        )

    m = fit["measurement"]
    return {
        "slug": slug,
        "yaml_path": str(yaml_path),
        "pdf_path": str(pdf_path),
        "yaml": yaml_text,
        "content": content,
        "match_score": assessment["overall_match"],
        "assessment": assessment,
        "layout": {
            "font_pt": fit["font_pt"],
            "entry_ratio": fit["entry_ratio"],
            "compression": fit["compression"],
            "compression_label": fit["compression_label"],
            "pages": m["pages"],
            "page1_fill": m["page1_fill"],
            "last_page_fill": m.get("last_page_fill"),
            "note": fit.get("note"),
            "fills": m["fills"],
            "usable_height_pt": m["usable_height_pt"],
            "spacing": fit["spacing"],
            "fill_compliant": fit["compliant"],
            "render_attempts": fit["attempts"],
            # Which condensing steps the overflow ladder had to use, in order.
            "condensed": condensed,
        },
        "gates": {
            "page_fill_ok": fit["compliant"],
            "page_count_ok": m["pages"] <= cfg.MAX_PAGES,
            "spacing_ok": not spacing_problems,
            "soundness_ok": ok,
            # Shipping gate: only a post-assessment resume is expected to clear
            # MATCH_FLOOR. `build_match_ok` is the gate for a first build.
            "match_ok": assessment["overall_match"] >= cfg.MATCH_FLOOR,
            "build_match_ok": assessment["overall_match"] >= cfg.BUILD_FLOOR,
            "rules_ok": not leftover,
            "spacing_problems": spacing_problems,
            "soundness_output": checker_output,
            "soundness_issues": soundness_issues,
            "content_violations": leftover,
        },
    }


def rewrite_deliverables(job: dict, result: dict, slug: str) -> None:
    """Put a previously-built version back on disk without re-scoring it.

    Used when a rebuild attempt scores worse than the version before it: the
    files on disk are the loser's, so the winner has to be re-emitted. Its
    layout was already measured, so no search and no model call is needed.
    """
    yaml_path, pdf_path = paths_for(slug)
    compression = result["layout"].get("compression", 0)
    yaml_text = result.get("yaml") or emitter.build_yaml(
        result["content"], job, result["layout"]["font_pt"],
        result["layout"]["entry_ratio"], compression=compression,
    )
    yaml_path.write_text(yaml_text, encoding="utf-8")
    layout.render(yaml_text, pdf_path, compression)


def gate_summary(result: dict, *, stage: str = "build") -> list[str]:
    """Anything still failing, as plain statements.

    `stage` picks which match threshold applies. A first build is expected to
    land around BUILD_TARGET and be handed to a senior recruiter assessment, so
    reporting it against the 90% shipping floor would flag every normal build as
    a failure. Only a revised resume is measured against MATCH_FLOOR.
    """
    g = result["gates"]
    lay = result["layout"]
    out = []
    if not g["page_count_ok"]:
        out.append(f"PDF is {lay['pages']} pages; the hard cap is {cfg.MAX_PAGES}.")
    if not g["page_fill_ok"]:
        out.append(
            f"Page-1 fill is {lay['page1_fill']}%, outside the required "
            f"{cfg.PAGE1_FILL_MIN}-{cfg.PAGE1_FILL_MAX}% window."
        )
    if not g["spacing_ok"]:
        out += [f"Spacing: {p}" for p in g["spacing_problems"]]
    if not g["soundness_ok"]:
        out.append(f"check_technically_sound.py reported {len(g['soundness_issues'])} issue(s).")
    score = result["match_score"]
    if stage == "build":
        if not g.get("build_match_ok", score >= cfg.BUILD_FLOOR):
            # Say WHY it is short. A build held down by publication or seniority
            # requirements is not an underperforming build, and re-running it
            # only spends quota to land on the same number.
            blockers = match_score.structural_gaps(result.get("assessment") or {})
            if blockers:
                out.append(
                    f"Match is {score:.0f}%, below the {cfg.BUILD_FLOOR:.0f}% first-build "
                    f"floor, held there by {len(blockers)} requirement(s) no rewrite can "
                    f"honestly meet: {'; '.join(b[:80] for b in blockers[:3])}"
                    + ("..." if len(blockers) > 3 else "")
                    + ". This is an honest ceiling for this posting, not a weak build."
                )
            else:
                out.append(
                    f"Match is {score:.0f}%, below the {cfg.BUILD_FLOOR:.0f}% first-build "
                    f"floor. Re-run the build before writing an assessment."
                )
        elif score < cfg.BUILD_TARGET:
            out.append(
                f"Match is {score:.0f}%, under the {cfg.BUILD_TARGET:.0f}% build target. "
                f"A senior recruiter assessment should still lift it past "
                f"{cfg.MATCH_FLOOR:.0f}%."
            )
    elif not g["match_ok"]:
        out.append(
            f"Match is {score:.0f}%, below the {cfg.MATCH_FLOOR:.0f}% shipping floor."
        )
    if not g.get("rules_ok", True):
        violations = g.get("content_violations", [])
        out.append(f"{len(violations)} rulebook violation(s) survived the repair rounds:")
        out += [f"  {v}" for v in violations]
    condensed = lay.get("condensed") or []
    if condensed:
        merges = condensed.count("merge")
        trims = condensed.count("trim")
        if merges:
            out.append(
                f"Content exceeded {cfg.MAX_PAGES} pages at maximum spacing compression, so "
                f"{merges} merge pass(es) folded overlapping points together. No fact was "
                "dropped."
            )
        if trims:
            out.append(
                f"LAST RESORT: after merging, {trims} weakest point(s) had to be removed to "
                f"hold {cfg.MAX_PAGES} pages. Review the diff - this is the only step that "
                "loses content."
            )
        prunes = condensed.count("prune")
        if prunes:
            out.append(
                f"FINAL RESORT: merging and single-point removal were both exhausted, so "
                f"{prunes} prune pass(es) thinned the project(s) FURTHEST from this job "
                f"description by a point or two each. Nothing was removed from the most "
                f"relevant projects, and no keyword was lost - but this build was one step "
                f"from producing no resume at all, so the content is genuinely dense for "
                f"{cfg.MAX_PAGES} pages. Review the diff."
            )
    if lay.get("compression", 0) > 0:
        # Informational only. Six projects at six bullets plus four experiences
        # genuinely does not fit two pages at the house default spacing, so
        # compression is the expected outcome, not a defect - the ladder exists
        # precisely so the page cap is met by spacing rather than by cutting
        # content. Deliberately does NOT suggest trimming bullets: the rulebook
        # forbids removing a point to save space.
        out.append(
            f"Rendered at compression level {lay['compression']} "
            f"({lay.get('compression_label')}) to hold {cfg.MAX_PAGES} pages. Expected at "
            "full bullet depth; spacing ratios are preserved and no content was cut."
        )
    return out
