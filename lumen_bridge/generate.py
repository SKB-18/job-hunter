"""JD -> rules-compliant resume in resumes/ + rendercv_output/resumes/."""
from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor

from . import config as cfg
from . import edits as edit_ops
from . import llm, match_score, pipeline, prompts, render_budget, store


def _initial_content(job: dict, base: str | None, log) -> tuple[dict, str | None]:
    """Write fresh content, or retarget the closest existing workspace resume.

    Retargeting reuses bullets that have already been hand-tuned and shipped,
    which keeps the portfolio coherent. It falls back to a fresh build whenever
    nothing in the workspace is close enough to be a good starting point.
    """
    mode = (base or cfg.BASE_RESUME_MODE or "off").strip()
    if mode.lower() == "off":
        return llm.ask_json(prompts.SYSTEM, prompts.tailor_prompt(job)), None

    from . import reference

    try:
        if mode.lower() == "auto":
            picked = reference.auto_base(job, cfg.BASE_SIMILARITY_FLOOR)
            if not picked:
                log("  no close enough existing resume; writing fresh content")
                return llm.ask_json(prompts.SYSTEM, prompts.tailor_prompt(job)), None
            base_content, record = picked
        else:
            base_content, record = reference.load_base_content(mode)
    except Exception as exc:
        log(f"  could not load a base resume ({exc}); writing fresh content")
        return llm.ask_json(prompts.SYSTEM, prompts.tailor_prompt(job)), None

    log(f"  retargeting {record.slug}")
    reply = llm.ask_json(
        prompts.SYSTEM, prompts.retarget_prompt(job, base_content, record.label)
    )
    requested = reply.get("edits") or []
    if not requested:
        log("  retarget produced no edits; writing fresh content instead")
        return llm.ask_json(prompts.SYSTEM, prompts.tailor_prompt(job)), None

    content, changes, refusals = edit_ops.apply_edits(base_content, requested)
    for refusal in refusals[:5]:
        log(f"    refused: {refusal['edit']} -- {refusal['reason']}")

    if not changes:
        # Every edit was refused, so `content` is still the other role's resume.
        # Shipping that would target the wrong posting entirely.
        log("  every retarget edit was refused; writing fresh content instead")
        return llm.ask_json(prompts.SYSTEM, prompts.tailor_prompt(job)), None

    log(f"  applied {len(changes)} edit(s) to the base resume"
        + (f", refused {len(refusals)}" if refusals else ""))
    return content, record.slug


def _round_budget(best: dict) -> int:
    """How many gap-closing rounds this build gets: the same number, every job.

    Low scorers used to earn RESCUE_ROUNDS extra passes. That was the wrong
    lever. The reason those builds scored low was that the gaps never reached
    the generator at all - every "3 years of experience with Airflow" line was
    classed unclosable and dropped, so the extra rounds re-ran a search with
    nothing new to act on and bought minutes per resume for nothing. With the
    instructions actually flowing, three rounds is the budget: round one closes
    against the assessment, and the remaining two refine.
    """
    return cfg.MATCH_ROUNDS


# Employers whose resume is FINISHED. Each was refined over many manual
# iterations, so any fresh build is a regression, and the user's instruction is
# absolute: "never change them."
#
#   Microsoft (all roles) -> Candidate_Name_Microsoft_Combined_CV.pdf
#   Apple SWE             -> Candidate_Name_Apple_SWE_Resume.pdf
#   Apple AI/ML           -> Candidate_Name_Apple_AIML_Resume.pdf
#   Amazon SDE            -> Candidate_Name_Amazon_SDE_CV.pdf
#
# Google is deliberately NOT here. It was locked briefly and then unlocked on
# the user's instruction: its resumes are generated per role like everyone
# else's, and the ones already built score 74-96%.
#
# The guard lives HERE, at the one choke point every caller passes through -
# the pipeline, the CLI, the dashboard's Generate button and every driver
# script - because it was previously enforced only in one build script.
# run_pipeline's own build stage had no lock at all and ran unnoticed against
# the whole ranked list; nothing but luck kept it off these four.
LOCKED_EMPLOYERS = ("microsoft", "apple", "amazon")


def is_locked_employer(company: str | None) -> bool:
    """True when this employer's resume must never be generated."""
    name = (company or "").strip().lower()
    return any(locked in name for locked in LOCKED_EMPLOYERS)


class LockedEmployerError(RuntimeError):
    """Raised rather than silently skipping, so a caller cannot mistake a
    refusal for a build that merely produced nothing."""


def generate_resume(job: dict, *, log=print, close_gaps: bool = True,
                    base: str | None = None) -> dict:
    """Build a tailored resume for one job.

    job:  {title, company, location, url, description}
    base: "auto" to retarget the closest existing workspace resume, "off" to
          always write fresh, or a slug to start from a specific one. Defaults
          to config.BASE_RESUME_MODE.

    Flow, matching the locked workflow order in AGENTS.md:
      1. write or retarget content against the JD
      2. repair any rulebook violations before rendering
      3. render with layout autofit, run the workspace gates, score the match
      4. if the match is under target, apply the machine assessment's own
         honest fixes and rebuild once
    """
    if is_locked_employer(job.get("company")):
        raise LockedEmployerError(
            f"{job.get('company')} uses a finished resume that must never be "
            f"regenerated - attach the existing PDF instead"
        )

    slug = pipeline.slugify(job)
    log(f"[{slug}] building for {job.get('title')} @ {job.get('company')}")

    # A build outside a batch has a person waiting on it, so it is registered as
    # INTERACTIVE and batch workers stand aside between jobs until it finishes.
    #
    # Sharing evenly was the wrong instinct: a 12-wide batch plus one solo build
    # put 35 render subprocesses on 22 CPUs, and cutting the solo build's share
    # to match merely made the person wait longer for a tidier reason. The batch
    # is work nobody is watching; it can afford the two minutes.
    if _in_batch():
        return _build(job, slug, base, log, close_gaps)

    prior_workers = cfg.LAYOUT_WORKERS
    with render_budget.claim(1, interactive=True) as workers:
        cfg.LAYOUT_WORKERS = workers
        log(f"  interactive build: {workers} render workers, batch yielding")
        # Take back the cores the batch gives up as it drains.
        #
        # The allowance used to be claimed once, at the start. A build that
        # began while the batch was busy got the four or five cores that were
        # free at that instant and kept them for its whole five to ten minutes -
        # including the stretch after the batch had finished its in-flight
        # resumes and stopped starting new ones, when eighteen cores were
        # sitting idle. Every layout search re-reads LAYOUT_WORKERS, and a build
        # runs one per repair round, so refreshing the number lets the later
        # rounds use the machine the earlier ones could not.
        stop = threading.Event()

        def regrow():
            while not stop.wait(15.0):
                current = render_budget.interactive_workers()
                if current > cfg.LAYOUT_WORKERS:
                    cfg.LAYOUT_WORKERS = current
                    render_budget.heartbeat(1, interactive=True, workers=current)
                    log(f"  batch drained: now using {current} render workers")

        watcher = threading.Thread(target=regrow, daemon=True,
                                   name="interactive-regrow")
        watcher.start()
        try:
            return _build(job, slug, base, log, close_gaps)
        finally:
            stop.set()
            cfg.LAYOUT_WORKERS = prior_workers


_BATCH_DEPTH = threading.local()


def _in_batch() -> bool:
    """True when generate_batch already sized the budget for this thread."""
    return getattr(_BATCH_DEPTH, "active", False)


def _build(job: dict, slug: str, base, log, close_gaps: bool) -> dict:
    content, base_slug = _initial_content(job, base, log)
    content, leftover = pipeline.repair_loop(job, content, log)
    if leftover:
        log(f"  WARNING: {len(leftover)} rule violation(s) survived the repair rounds")

    result = pipeline.finalize(job, content, slug, log, leftover)
    log(f"  match {result['match_score']:.0f}% | {result['layout']['pages']}p | "
        f"page1 {result['layout']['page1_fill']}%")

    # Close the gaps the scorer found, using its own honest suggestions.
    #
    # This stage aims at BUILD_TARGET (~85%), not at the shipping floor. The
    # senior recruiter assessment is what carries a resume past 90, and pushing
    # for that here just burns rounds rewriting projects the build already got
    # right - which is how "closing gaps" could end up scoring lower than the
    # build it replaced.
    if close_gaps:
        best = result            # the highest-scoring build seen so far
        stuck = 0                # consecutive rounds that failed to improve
        for round_no in range(1, _round_budget(best) + 1):
            if best["match_score"] >= cfg.BUILD_TARGET:
                break
            below_floor = best["match_score"] < cfg.BUILD_FLOOR
            if not below_floor and round_no > 1:
                break     # good enough to review; the assessment takes it from here
            # A build sitting under the rescue mark with nothing closable left is
            # at an honest ceiling, and every further round is a full layout
            # search that lands on the same number. Say so and stop, rather than
            # spending the extra budget that mark buys.
            if best["match_score"] < cfg.RESCUE_SCORE and round_no > 1:
                closable = match_score.gaps_as_instructions(best["assessment"])
                if not closable:
                    blockers = match_score.structural_gaps(best["assessment"])
                    log(f"  {best['match_score']:.0f}% with no closable gaps left"
                        + (f"; held by {len(blockers)} structural requirement(s)"
                           if blockers else "")
                        + " - this is an honest ceiling, stopping")
                    break
            if stuck >= cfg.STUCK_ROUNDS:
                # Two rounds in a row that could not beat `best` means the gaps
                # left are ones the model cannot honestly close - usually a real
                # seniority or domain mismatch. Further rounds cost a full
                # layout search each and land back on the same build; one job
                # burned three of them to finish exactly where round 1 started.
                log(f"  no improvement in {stuck} round(s); the remaining gaps "
                    "are not closable from this profile - stopping")
                break

            instructions = match_score.gaps_as_instructions(best["assessment"])
            instructions += best["gates"]["soundness_issues"]
            if not instructions:
                break

            log(f"  {'under' if below_floor else 'below'} the build target "
                f"{cfg.BUILD_TARGET:.0f}% at {best['match_score']:.0f}%; "
                f"closing {len(instructions)} gap(s) [round {round_no}]")
            # Always retry from the BEST content, never from a regression, so a
            # bad round costs time but never quality.
            content = llm.ask_json(
                prompts.SYSTEM, prompts.repair_prompt(job, best["content"], instructions)
            )
            content, leftover2 = pipeline.repair_loop(job, content, log)
            # Same content volume as the build we just measured, so start the
            # layout search from its winner rather than the global reference.
            attempt = pipeline.finalize(
                job, content, slug, log, leftover2,
                seed=(best["layout"]["font_pt"], best["layout"]["entry_ratio"]),
            )
            if attempt["match_score"] > best["match_score"]:
                best = attempt
                stuck = 0
                log(f"  match now {best['match_score']:.0f}%")
            elif attempt["match_score"] == best["match_score"]:
                best = attempt
                stuck += 1
                log(f"  match unchanged at {best['match_score']:.0f}%")
            else:
                stuck += 1
                # One lower score is not proof the model is stuck - below the
                # floor the resume is unshippable either way, so keep spending
                # rounds rather than settling. Later rounds re-attempt from
                # `best`, so the regression is discarded, not built upon.
                log(f"  round {round_no} scored lower "
                    f"({attempt['match_score']:.0f}% vs {best['match_score']:.0f}%); "
                    "keeping the better build")

        if best is not result:
            result = best
        # The files on disk are whatever the last finalize() wrote, which may be
        # a discarded regression. Re-emit the winner so YAML and PDF match the
        # result being reported and stored.
        pipeline.rewrite_deliverables(job, result, slug)

    store.save_resume(
        slug, job,
        yaml_path=result["yaml_path"], pdf_path=result["pdf_path"],
        content=result["content"], match_score=result["match_score"],
        assessment=result["assessment"], layout=result["layout"], revision=0,
    )

    result["base_resume"] = base_slug
    result["outstanding"] = pipeline.gate_summary(result)
    for line in result["outstanding"]:
        log(f"  OUTSTANDING: {line}")
    log(f"  YAML {result['yaml_path']}")
    log(f"  PDF  {result['pdf_path']}")
    return result


def generate_batch(jobs: list[dict], *, log=print, base: str | None = None,
                   workers: int | None = None, rebuild: bool = False) -> list[dict]:
    """Build resumes for a list of jobs (e.g. Lumen's ranked scrape results).

    Builds run concurrently. A single build spends most of its wall clock
    blocked on model calls, so one at a time left the machine idle for the bulk
    of a 100-resume batch - measured at 153s for a clean build and 392s for one
    that needed repair rounds, which is six to eleven hours sequentially.

    The render bursts are the part that competes for CPU, so LAYOUT_WORKERS is
    divided by the batch width for the duration: the total number of concurrent
    rendercv subprocesses stays about what a single build used, and the overlap
    is won from the waiting rather than from oversubscribing the box.
    """
    if not jobs:
        return []

    width = max(1, int(workers if workers is not None else cfg.BATCH_WORKERS))
    width = min(width, len(jobs))

    # A locked employer is filtered out here rather than raising, so one such
    # posting in a 700-job list cannot take the batch down - but it is always
    # reported, never dropped quietly.
    locked = [j for j in jobs if is_locked_employer(j.get("company"))]
    if locked:
        names = sorted({(j.get("company") or "?").strip() for j in locked})
        log(f"  skipping {len(locked)} posting(s) at {', '.join(names)} - those use "
            f"finished resumes and must never be regenerated")
        jobs = [j for j in jobs if not is_locked_employer(j.get("company"))]
        if not jobs:
            return []

    # A job that already has a resume is NOT rebuilt unless asked for.
    #
    # The ranked list is "the best jobs in the store", not "jobs seen for the
    # first time", so it legitimately contains postings that were ranked days
    # ago and already built - 101 of 200 in the 2026-08-13 run. Without this
    # check every batch regenerated them, overwriting finished, shipped resumes:
    # 13 were rewritten before it was caught, some first built two days earlier.
    #
    # It is made worse by re-scraping. One posting reaching us from two boards
    # differs by URL and location format, so it stores as a new row, scores as
    # new, re-enters the top picks, slugifies to the SAME resume name, and
    # overwrites. Deduping location fixes the cause; this is the backstop, and
    # both are wanted - a resume that has been sent to an employer must not
    # silently change underneath it.
    if not rebuild:
        existing = [j for j in jobs if store.get_resume(pipeline.slugify(j))]
        if existing:
            log(f"  skipping {len(existing)} job(s) that already have a resume "
                f"(pass rebuild=True to regenerate them)")
            jobs = [j for j in jobs if not store.get_resume(pipeline.slugify(j))]
            if not jobs:
                return []

    buildable = [(i, j) for i, j in enumerate(jobs, 1)
                 if (j.get("description") or "").strip()]
    skipped = len(jobs) - len(buildable)
    if skipped:
        log(f"  skipping {skipped} job(s) with no description")

    # One slug is one output path, so two jobs that slugify the same cannot both
    # be built - the second only overwrites the first. Left in, they raced:
    # concurrent builds hit the same YAML and PDF, surfacing as PermissionError
    # (the file is held) or EmptyFileError (it is read half-written). Measured
    # 30 colliding slugs across 64 jobs in a 544-job run, from postings that
    # differ only by location. Collapsing them removes the waste and the race
    # together; the survivor is the first, so ordering still decides.
    seen_slugs: set[str] = set()
    unique: list[tuple[int, dict]] = []
    collisions = 0
    for i, job in buildable:
        slug = pipeline.slugify(job)
        if slug in seen_slugs:
            collisions += 1
            continue
        seen_slugs.add(slug)
        unique.append((i, job))
    if collisions:
        log(f"  collapsing {collisions} job(s) that share a resume slug with "
            f"another in this batch")
    buildable = unique

    lock = threading.Lock()
    results: list[tuple[int, dict]] = []
    done = 0

    def build(item):
        nonlocal done
        i, job = item
        lines: list[str] = []
        # Stand aside for anyone waiting on an interactive build. Checked
        # BEFORE the build starts, never during: pausing mid-build would hold
        # this job's render workers and model context open for the whole wait.
        waited = render_budget.yield_to_interactive()
        if waited:
            lines.append(f"  waited {waited:.0f}s for an interactive build")

        # The batch has already sized the budget for the whole run; each build
        # must not re-size it for itself, or twelve threads would each claim a
        # solo allowance and undo the division.
        _BATCH_DEPTH.active = True
        try:
            out = generate_resume(job, log=lines.append, base=base)
        except Exception as exc:                      # keep the batch going
            out = None
            lines.append(f"  FAILED: {type(exc).__name__}: {exc}")
        finally:
            _BATCH_DEPTH.active = False
        # Emit each build's log as one block; interleaving concurrent builds
        # line by line makes the output unreadable.
        with lock:
            done += 1
            # Refresh the cross-process claim as the run progresses, so a long
            # batch is never pruned as stale while it is still working.
            # Carry the per-build allowance through, or the refresh would drop
            # it and an interactive build would read this batch as using only
            # the floor of 2 workers per build - under-counting the machine and
            # over-allocating itself, which is the oversubscription this guards.
            render_budget.heartbeat(width, workers=per_build)
            log(f"\n=== [{done}/{len(buildable)}] {job.get('title')} @ {job.get('company')} ===")
            for line in lines:
                log(line)
            if out is not None:
                results.append((i, out))

    # Divide the CORE budget, not LAYOUT_WORKERS. Dividing the latter kept the
    # total render slots pinned at what one build already used, so the batch
    # gained only the overlapped model waits - measured at 1306s for three
    # resumes, no better than building them one after another.
    #
    # The claim is registered where OTHER PROCESSES can see it. This division
    # used to be a module global, and the API server serving "Generate Resume"
    # is a separate process: it could not see a 12-wide batch running and asked
    # for the full solo allowance, putting 35 render subprocesses on 22 CPUs.
    prior = cfg.LAYOUT_WORKERS
    with render_budget.claim(width) as per_build:
        cfg.LAYOUT_WORKERS = per_build
        if width > 1:
            log(f"[batch] {len(buildable)} resume(s), {width} at a time, "
                f"{cfg.LAYOUT_WORKERS} render workers each")
        try:
            with ThreadPoolExecutor(max_workers=width) as pool:
                list(pool.map(build, buildable))
        finally:
            cfg.LAYOUT_WORKERS = prior

    return [r for _, r in sorted(results, key=lambda pair: pair[0])]
