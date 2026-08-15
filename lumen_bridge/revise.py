"""Apply a senior recruiter assessment to an already-generated resume.

This is the loop the workspace already runs by hand: build, review as a senior
recruiter, apply every defensible fix, re-validate, re-render. Here the review
text comes in from Lumen's UI (written in Claude Code) and the edit happens
against the resume Lumen already produced.

The model returns edit operations, not a new resume. Python applies them, so
anything the reviewer did not raise stays byte-identical and the caller gets a
real diff instead of a promise that nothing else moved.
"""
from __future__ import annotations

from . import config as cfg
from . import edits as edit_ops
from . import llm, pipeline, prompts, store


class UnknownResume(KeyError):
    pass


def revise_resume(slug: str, assessment_text: str, *, log=print,
                  iterate_to_target: bool = True) -> dict:
    """Revise `slug`'s resume according to a recruiter assessment.

    Returns the rebuilt result plus what was applied, refused, and changed.
    """
    record = store.get_resume(slug)
    if not record:
        raise UnknownResume(
            f"No generated resume named {slug!r}. Generate it first, or check "
            f"the slug against {cfg.DB_PATH}."
        )
    if not (assessment_text or "").strip():
        raise ValueError("The recruiter assessment is empty.")

    job = {
        "title": record["title"], "company": record["company"],
        "location": record["location"], "url": record["url"],
        "description": record["description"],
    }
    before_content = record["content"]
    before_score = record.get("match_score") or 0.0
    log(f"[{slug}] applying recruiter assessment (current match {before_score:.0f}%)")

    reply = llm.ask_json(
        prompts.SYSTEM,
        prompts.revise_prompt(job, before_content, assessment_text, record.get("assessment")),
    )
    requested = reply.get("edits") or []
    applied_notes = reply.get("applied") or []
    rejected = list(reply.get("rejected") or [])

    if not requested:
        raise RuntimeError(
            "The model returned no edit operations. Nothing in the assessment was "
            "actionable, or the reply was malformed."
        )

    log(f"  {len(requested)} edit operation(s) requested")
    content, changes, refusals = edit_ops.apply_edits(before_content, requested)

    for change in changes:
        log(f"  edited: {change}")
    for refusal in refusals:
        log(f"  refused: {refusal['edit']} -- {refusal['reason']}")
        rejected.append({"suggestion": refusal["edit"], "reason": refusal["reason"]})

    if not changes:
        raise RuntimeError(
            "Every requested edit was refused; the resume is unchanged. "
            + "; ".join(f"{r['edit']}: {r['reason']}" for r in refusals[:4])
        )

    content, leftover = pipeline.repair_loop(job, content, log)
    if leftover:
        log(f"  WARNING: {len(leftover)} rule violation(s) survived the repair rounds")

    diff = edit_ops.diff_summary(before_content, content)
    log(f"  {len(diff['changed'])} field(s) changed, "
        f"{diff['bullets_untouched']} bullet(s) left untouched")

    result = pipeline.finalize(job, content, slug, log, leftover)
    log(f"  match {before_score:.0f}% -> {result['match_score']:.0f}%")

    # One extra pass if the assessment left us short of the floor.
    if iterate_to_target and result["match_score"] < cfg.MATCH_FLOOR:
        from . import match_score as ms
        instructions = ms.gaps_as_instructions(result["assessment"])
        instructions += result["gates"]["soundness_issues"]
        if instructions:
            log(f"  still under the {cfg.MATCH_FLOOR:.0f}% floor; closing {len(instructions)} gap(s)")
            patched = llm.ask_json(
                prompts.SYSTEM, prompts.repair_prompt(job, result["content"], instructions)
            )
            patched, leftover2 = pipeline.repair_loop(job, patched, log)
            improved = pipeline.finalize(
                job, patched, slug, log, leftover2,
                seed=(result["layout"]["font_pt"], result["layout"]["entry_ratio"]),
            )
            if improved["match_score"] >= result["match_score"]:
                result = improved
                log(f"  match now {result['match_score']:.0f}%")
            else:
                log("  rebuild scored lower; restoring the previous version")
                pipeline.rewrite_deliverables(job, result, slug)

    revision = int(record.get("revision") or 0) + 1
    store.save_resume(
        slug, job,
        yaml_path=result["yaml_path"], pdf_path=result["pdf_path"],
        content=result["content"], match_score=result["match_score"],
        assessment=result["assessment"], layout=result["layout"], revision=revision,
    )
    store.log_revision(slug, revision, assessment_text, applied_notes, rejected,
                       before_score, result["match_score"])

    result.update({
        "revision": revision,
        "applied": applied_notes,
        "rejected": rejected,
        "edits_applied": changes,
        "edits_refused": refusals,
        "diff": diff,
        "match_before": before_score,
        # A revised resume is the shipped article, so it is measured against
        # the 90% floor rather than the first-build target.
        "outstanding": pipeline.gate_summary(result, stage="revised"),
    })
    for line in result["outstanding"]:
        log(f"  OUTSTANDING: {line}")
    return result
