"""Build the markdown packet you paste into Claude Code to write an assessment.

The loop the workspace runs is: generate, review as a senior recruiter, apply
every defensible fix. The review happens in Claude Code, which needs the job
description, the resume as shipped, and what the machine scorer already found -
otherwise the review repeats work or misses what the scorer flagged.
"""
from __future__ import annotations

from pathlib import Path

from . import config as cfg
from . import match_score, store


class UnknownResume(KeyError):
    pass


def build(slug: str) -> str:
    record = store.get_resume(slug)
    if not record:
        raise UnknownResume(f"No generated resume named {slug!r}.")

    layout = record.get("layout") or {}
    assessment = record.get("assessment") or {}
    yaml_path = Path(record["yaml_path"])
    yaml_text = yaml_path.read_text(encoding="utf-8") if yaml_path.exists() else "(missing)"
    # The JD is already in the YAML header; strip it so it appears once.
    body = yaml_text.split("\ncv:", 1)[-1]

    history = store.revision_history(slug)
    history_block = ""
    if history:
        lines = ["", "## Revision history", ""]
        for h in history:
            lines.append(
                f"**rev {h['revision']}** ({h['match_before']:.0f}% -> {h['match_after']:.0f}%)"
            )
            for a in h["applied"]:
                lines.append(f"- applied: {a}")
            for r in h["rejected"]:
                lines.append(f"- refused: {r.get('suggestion')} ({r.get('reason')})")
            lines.append("")
        history_block = "\n".join(lines)

    return f"""# Recruiter review packet - {record['company']} / {record['title']}

Resume: `{record['yaml_path']}`
PDF: `{record['pdf_path']}`
Current match: **{record.get('match_score') or 0:.0f}%** \
(a first build lands around {cfg.BUILD_TARGET:.0f}%; YOUR assessment is what lifts it \
past the {cfg.MATCH_FLOOR:.0f}% shipping floor, target {cfg.MATCH_TARGET:.0f}%)
Layout: {layout.get('pages', '?')} page(s), page 1 at {layout.get('page1_fill', '?')}%, \
{layout.get('font_pt', '?')}pt
Revision: {record.get('revision', 0)}

## Job description

```
{(record.get('description') or '').strip()}
```

## Machine assessment already run

```
{match_score.format_report(assessment) if assessment else '(none)'}
```

## Resume as shipped

```yaml
cv:{body}
```
{history_block}
## What to produce

Write a senior recruiter assessment of this resume against this job description.
Walk each Required and Preferred line item. Name concrete weaknesses, any skill
listed without a backing bullet, and any phrasing that would collapse under
interview questioning. For each gap say the specific honest fix, or say plainly
that it cannot be closed honestly.

Paste your assessment back into Lumen's Generate page and hit
**Apply Assessment & Rebuild**. Suggestions that would break the rulebook
(dropping the achievements section, cutting below six projects, reordering
sections, inventing an employer) will be refused with a reason, so write the
review as you see it.
"""
