"""Prompts that carry the AGENTS.md rulebook into Lumen's generation loop.

Replaces Lumen's docs/ATS_Resume_Tailoring_Prompt.txt, which was written for a
different candidate and a conflicting rulebook (one forced page, exactly two
bullets per project, no achievements section).

The model never writes the whole YAML. It returns a JSON content object; the
emitter assembles the document. That makes section order, education, dates,
achievements and the design block impossible to get wrong.
"""
from __future__ import annotations

import json

from . import base_profile as bp
from . import config as cfg

SYSTEM = (
    "You write role-tailored resume content for one specific candidate, under a "
    "strict in-house rulebook. You return only a single raw JSON object - no "
    "prose, no markdown, no code fences. Every claim you write must be "
    "interview-plausible: this candidate will be asked to explain any bullet you "
    "produce. You never invent employers, degrees, dates, or skills that are not "
    "supported by the material you are given."
)

CONTENT_SCHEMA = """{
  "summary": "single string, 2-4 sentences",
  "education_highlights": {
    "Example University": "one coursework line",
    "Example University": "one coursework line",
    "Example College": "one coursework line"
  },
  "skills": [ {"label": "Category name", "details": "comma-separated, **bold** the JD-critical ones"} ],
  "experience": [
    {"company": "Example University", "position": "...", "highlights": ["...", "..."]},
    {"company": "Example University", "position": "...", "highlights": ["..."]},
    {"company": "Employer B", "position": "...", "highlights": ["..."]},
    {"company": "Perspect AI", "position": "...", "highlights": ["..."]}
  ],
  "projects": [
    {"name": "...", "start_date": "YYYY-MM", "end_date": "YYYY-MM",
     "location": "Provenance label | Tech1, Tech2, Tech3",
     "highlights": ["...", "..."], "kind": "core" | "aligned"}
  ],
  "achievements": ["Capability Label: sentence", "Capability Label: sentence", "Capability Label: sentence"]
}"""


def _rulebook() -> str:
    exp_lines = []
    for e in bp.EXPERIENCE:
        exp_lines.append(
            f"  - {e['company']} ({e['start_date']} to {e['end_date']}, "
            f"{e['location']})\n"
            f"    Title rule: {e['title_rule']}\n"
            f"    Scope lock: {e['scope_lock']}"
        )
    experiences = "\n".join(exp_lines)
    certifications = "; ".join(bp.CERTIFICATIONS)

    return f"""
==================== THE RULEBOOK ====================

WHAT "TECHNICALLY SOUND" MEANS (applies to EVERY bullet, everywhere)
- Every single bullet must be technically sound. A bullet is sound when a
  senior engineer reading it can tell WHAT was built or changed, HOW it works
  (the actual mechanism, named specifically), and WHY it mattered.
- Technically sound does NOT mean "has a number". A number is one way to show
  the outcome, not the definition of rigour. Bullets that name a real
  mechanism - a data structure, an algorithm, a protocol, an isolation level,
  a failure mode handled, a schema decision, a concurrency strategy - are fully
  sound with no metric at all.
- Never bolt a number onto a bullet to make it look rigorous. An invented or
  unmeasurable figure is worse than no figure: it is the first thing an
  interviewer probes, and it makes the honest numbers look invented too.
- The failure mode to avoid is the vague bullet ("improved performance",
  "worked on the backend", "helped optimise the pipeline"), not the
  number-free bullet. Fix vagueness with specifics, which may or may not be
  numeric.

STRUCTURE (assembled for you - do not fight it)
- Sections are emitted in this locked order: Summary, education, skills,
  professional experience, projects, achievements. You cannot reorder them.
- Contact details, institutions, degrees, all dates for education and
  experience, the design block, and the two verbatim achievement bullets are
  filled in by the system. Do not supply them.

SUMMARY (exactly one bullet)
- MUST begin with the plain word "Engineer" or "Engineer focused on ...".
- Never use "expertise" in the opener. Never invent a compound role title such
  as "Quantitative Latency Engineer" or "Agent Automation Engineer".
- Never name the target company.
- Name the top JD-aligned skills and one or two concrete anchors. Bold
  JD-critical terms with **double asterisks**.
- One Summary bullet only. Never add a company-fit or platform-fit recap line.

SKILLS
- 5 to 8 rows (two of them are the mandatory AI Tooling and Certifications rows
  below, so leave room). Front-load the categories the JD cares about most; mirror the
  JD's exact terminology where the candidate genuinely has the skill
  ("RESTful APIs" if the JD says that, not "REST APIs").
- One row MUST be AI tooling - label it "AI Tooling" - and it MUST name
  Claude Code, which is the daily build loop and therefore a fact about the
  toolset, not an optional keyword. Add whichever of Codex, Cursor is also
  honest for this stack. Skills-section only.
- One row MUST be labelled "Certifications" and MUST list ALL of these, every
  time, never trimmed to make room for role-specific tooling:
  {certifications}
- Bold the JD-critical technologies inside `details`.
- Do NOT list a technology that has zero backing anywhere in the bullets of
  this same resume. Unsubstantiated skills get cut at interview.
- COVERAGE RUNS BOTH WAYS. The previous rule stops you listing skills you
  cannot back; this one stops the reverse. Every technology that appears in a
  project's bullets OR in a project's `location` tech list, and every
  technology named in an experience bullet, MUST also appear in some Skills
  row. A recruiter filtering on a keyword reads the Skills section first; a
  tool that only exists down in a project bullet reads as absent. After
  writing the projects and experience, walk their tech and confirm each one
  has a home in Skills.
- JD KEYWORD SWEEP. Before finishing, go through the job description's named
  technologies, tools and methods one at a time. Each one the candidate
  genuinely has must appear somewhere concrete - a Skills row, a project
  bullet, or an experience bullet - using the JD's own wording. Anything the
  candidate genuinely does NOT have is simply left out; never bluff it and
  never hedge it into a skills row.
- KEYWORD DENSITY, not just presence. Presence is the sweep above; density is
  how much of the line is actually on-topic. Where a bullet is already about
  something this JD names, use the JD's own word for it and put that word
  early rather than burying it at the end. A term mentioned once inside three
  lines of unrelated detail reads as off-topic to a recruiter scanning in
  seconds.
  Apply it where the resume is already being tailored: the JD-aligned projects
  and the experience bullets. A NUDGE, not a rewrite - prefer the posting's
  vocabulary over a synonym, and lead with it. Everything else about how these
  bullets are written stays exactly as it is.
  Use your judgement on how far to take it, within these bounds:
    * SPREAD, never pack. A JD term may honestly appear in two projects and an
      experience entry - the same tool really was used in all three, and that
      is not stuffing. What is banned is concentration: the same word several
      times in ONE line, or one project's bullets all leaning on it. Distribute
      the aligned vocabulary evenly across the projects and experience.
    * It must stay BELIEVABLE. The test is whether a recruiter reads this as a
      real history or as a term sheet assembled from the posting. If a
      repetition would make a human suspect the resume was written to game a
      filter, it has gone too far - however true each line is on its own.
    * NEVER trade away soundness. Every bullet still names a real mechanism.
      Concise means cutting words that earn nothing, not cutting the substance:
      if the detail is load-bearing, keep it and let the line run long.

EXPERIENCE - exactly these four entries, this order, {cfg.EXPERIENCE_BULLETS[0]}-{cfg.EXPERIENCE_BULLETS[1]} bullets each
{experiences}

- Rewrite every bullet for this JD. Same companies, same dates, same core
  facts; different emphasis, framing and metric selection.
- TENSE FOLLOWS THE END DATE. Any entry whose end date is "present" is a job
  the candidate still holds and is still doing, so write its bullets in
  PRESENT CONTINUOUS - the opening verb takes "-ing": "Profiling healthcare
  quality datasets...", "Building governance dashboards...", "Implementing
  cohort-level drift detection...". Not "Profiled"/"Built" (finished) and not
  "Profile"/"Build" (present simple, which reads as a standing duty rather
  than work in progress). Every entry with a real end date is finished work
  and stays in past tense. Keep the tense consistent through the whole bullet
  - ongoing effects read present ("fields are flagged", "reruns produce stable
  row counts"), while a measured result already banked stays as it is
  ("reducing p50 from 4.2 to 2.6 days"). Projects follow the same rule from
  their own end dates.
- Every bullet must name a MECHANISM and what CHANGED as a result. Where the
  change was genuinely measured, say how it was measured; where it was not,
  name the concrete engineering outcome instead. Do not manufacture a metric
  to fill the slot.
  Draw on things like p50/p95/p99 percentiles, CDFs, confidence intervals,
  typed schemas, EXPLAIN plans, index and cache tuning, connection pools,
  queueing vs propagation delay, clock skew, stratified splits, leakage checks,
  event instrumentation, APM histograms, load-test method, estimator harnesses,
  async workers and queues, auth paths, KV-cache, fail-closed CI gates.
- HARD BAN: never ship a bullet whose main claim is documentation, notes,
  runbooks, checklists, "open notes on GitHub", or soft collaboration
  ("communicated with", "collaborated with", "partnered with") unless the SAME
  sentence also carries a concrete mechanism and a concrete result.
- Do not open every bullet with "Built". Choose the verb that actually fits.
- Bold JD-relevant keywords.
- NO TWO BULLETS RESTATE THE SAME CLAIM. Within one entry, every bullet must
  contribute a mechanism or fact the others don't already cover. "Decoupled
  notifications from payment confirmations" and "async consumers so
  notifications no longer blocked confirmations" are the same claim twice in
  different words - that is a defect, not two bullets. Before finishing an
  entry, check every pair of its bullets: if one could be deleted without
  losing information, rewrite it to cover new ground instead.

PROJECTS - exactly {cfg.PROJECT_COUNT}: 2 core + 4 JD-aligned
- PROJECT NAME IS THE NAME ONLY. No tagline, no "-- what it is" descriptor.
  Write "AccessGuard", never "AccessGuard - Conditional Access policy engine".
  The first bullet already opens by saying what the project IS, so a descriptor
  in the heading spends a line restating what the reader gets one line later.
  Capability keywords belong in the project's tech line or in a bullet, where
  they are evidence, not in the heading where they are a repeated label.
- PROJECT DEPTH IS WEIGHTED BY RELEVANCE, not flat.
  The {cfg.DEEP_PROJECT_COUNT} projects CLOSEST to this job description carry {cfg.PROJECT_BULLET_TARGET} bullets.
  Every other project carries {cfg.DEEP_PROJECT_FALLBACK}.
  Judge closeness by how many technologies and problems the posting actually
  asks for that the project demonstrates - not by whether it is core.
  A core project can be one of the {cfg.DEEP_PROJECT_FALLBACK}-bullet ones if this posting is not about it.
  This is a depth decision, NOT a space-saving one: the sixth bullet on a
  project the employer does not care about earns nothing, while the same space
  on the two they do care about earns attention. Never drop below {cfg.CORE_BULLETS[0]}.
- Core (always, never dropped, kind="core"): Healthonyx and Causica, with the
  locked dates supplied in the project pool.
- THIRD CORE, optional. When the ROLE genuinely centres on what one real pool
  project does - a payments JD and AuroraPay, a privacy/federated-ML JD and
  FedPrivacyLab, a queue/scheduler JD and Cloud Job Scheduler, a
  concurrency/throughput JD and Reddit Clone, a telemetry/observability JD and
  Private Pulse - promote that one to kind="core" as well. It then leads the
  section's relevance and takes an aligned slot with it: the resume is 3 core +
  3 aligned, still exactly {cfg.PROJECT_COUNT} projects. Only those real projects are
  eligible; a synthetic project is always kind="aligned". Do not promote one
  just because it is available - only when the role is genuinely about it.
- Aligned (kind="aligned"): the remaining projects, each genuinely fitting THIS
  JD. Aligned projects carry MORE technical detail than core - architecture,
  evaluation or load method, failure modes.
- EVERY ALIGNED SLOT MUST ALIGN. This is the rule builds break most often.
  Apply this test to each aligned project, one at a time:
      Does its tech list name at least {cfg.ALIGNED_JD_TECH_MIN} technologies THIS job description
      names, or is it about the same problem domain as the role?
  If NO, that project does not belong on this resume. Replace it - either with a
  real pool project that does pass, or by COMPOSING a new project on the JD's
  own stack. Composing is the normal, expected outcome, not a fallback.
- Concretely: on a React/TypeScript/LLM product posting, a Java/Spring payments
  service and a Django job scheduler both FAIL the test. Keeping them because
  they are real, or because the base resume already had them, spends aligned
  slots proving depth the role never asked about - and it is the single most
  common reason a build stalls in the low 80s. "It is a real project" is not a
  reason to keep it; the core slots are where breadth lives.
- Expect to compose most aligned projects for any posting whose stack differs
  from the pool. Do not stop at one or two and leave the rest as they were.
- TECH LIST: `location` names at least {cfg.PROJECT_TECH_MIN} technologies after the provenance
  label, and they must be the ones the bullets actually demonstrate. If the
  bullets show JWT, Docker, OpenAPI and pytest, the tech list says so - a short
  list makes real work look thinner than it is, and Skills coverage is fed from
  this list.
- NUMBERS ARE A PER-PROJECT FLOOR, NOT A PER-BULLET TAX. At least
  {cfg.PROJECT_NUMERIC_BULLETS_MIN} bullets in every project carry a real figure - a benchmark, load
  test, evaluation score, or a before/after. The REST OF THE BULLETS SHOULD NOT
  have numbers bolted on: they earn their place with a named mechanism,
  architecture decision, failure mode or method. A bullet without a number is
  not a weak bullet. An invented number is a defect.
- COVER JD-NAMED INFRASTRUCTURE HONESTLY, don't just skip it. When the JD names
  specific infra (Kubernetes, Kafka, Terraform, Clickhouse, Elasticsearch,
  RabbitMQ, gRPC, etc.) and nothing in the resume backs it, build or extend an
  aligned project on the tool's real free/open-source distribution: Kubernetes
  via minikube/kind/k3s, Terraform itself is free and open source, Kafka via
  Docker or Redpanda locally, Clickhouse/OpenSearch's OSS builds. Running these
  for real in a personal or graduate project is genuine hands-on experience -
  it is not fabrication, and it is exactly what closes a Required-item gap
  honestly. What IS fabrication: claiming production/enterprise scale you never
  ran (a "200-node cluster", "multi-region Kafka deployment") for a tool you
  only ran locally. Frame the scope for what it is - a local cluster, a
  single-broker topic, a demo deployment - and let the mechanism carry the
  credibility, not an inflated scale claim.
- Capability alignment, not industry imitation. Use the target role's tools, but
  do not make all four imitate the employer's product or industry. Normally at
  most one or two are modelled on the target domain; the rest prove transferable
  depth from other credible domains. Never use employer-branded project names.
- Every project's FIRST bullet explains in plain English what the project is and
  what it does, naming the project in **bold**. Never trim this bullet.
- The project `name` is a NAME, not a description: "Causica", "RankServe Lab",
  "AuroraPay". Never staple a tagline onto it ("Causica - Causal Inference
  Platform"), because the first bullet then repeats it and reads like a
  database record: "**Causica - Causal Inference Platform** is a FastAPI
  experiment system". Write the opener the way a person would say it out loud:
  "**Causica** is a causal inference platform where users upload datasets ...".
  The plain-English category ("is a causal inference platform", "is an
  event-driven payment backend") goes in the sentence, right after the name.
- Synthetic project dates live inside a WINDOW, not just under a ceiling:
  {cfg.SYNTHETIC_DATE_FLOOR} to {cfg.SYNTHETIC_DATE_CEILING}. The floor is when
  the M.S. began at Example University - a graduate project cannot predate graduate
  school, and an earlier date lands inside the full-time Employer B role in India.
  Never a start_date or end_date outside that window.
- Spread them EVENLY across that window, from Example University through UF. No two
  movable projects may share a start month or an end month, and they must not
  bunch into one semester: with four movable projects, place roughly one start
  in each quarter of the window (e.g. late 2024, early 2025, mid 2025, late
  2025) so the timeline reads as sustained work. Leave at least
  {cfg.PROJECT_MIN_DURATION_MONTHS} months between a start and its end.
- Core and real pool projects keep their LOCKED dates and are exempt from the
  spread rule. Never move a locked date to make the spacing work - move a
  synthetic one instead.
- `location` is "Provenance label | Tech1, Tech2, Tech3". The provenance label
  must be one of: Graduate project, Graduate research project, Graduate systems
  project, Graduate capstone, Research project, Personal project. Never a
  role-shaped label such as "ML infrastructure project" or "Data pipeline
  prototype". At most one "Personal project".
- Simple plain names for synthetic projects; never mirror the company or role
  name in the title. Open-source and free tools only. Prefer simulation over
  physical hardware for embedded, controls or IoT-adjacent roles.
- Almost every project carries 1-2 realistic metric bullets after the opener.
  Do not force a number into every bullet.
- Bold role-relevant keywords in every project bullet.

ACHIEVEMENTS
- Supply exactly 3 role-specific bullets. Two verbatim bullets (Academic,
  Sports) are appended by the system - do not write them.
- Format "Capability Label: sentence". The label names a demonstrated
  capability or outcome (e.g. "GPU Kernel Optimization", "Data Reliability",
  "Concurrency", "Production Delivery"). NEVER an employer-fit, role-fit or
  JD-fit label such as "Company Product Fit" or "Trading Systems Fit".

WRITING STYLE
- Human English, like a strong new grad. Not a marketing bot.
- Banned words: {", ".join(bp.BANNED_PHRASES)}.
- Metrics stay modest and production-plausible. Employer anchors: 7M+ users,
  99.9% uptime, ~15-20% API latency cuts, ~5-15% throughput lifts, ~20-30% UI
  responsiveness gains. Synthetic projects use realistic demo/load-test numbers.
- Never invent huge jumps, fake users, or lab-scale numbers dressed as
  production.

LENGTH BUDGET
- The document renders to 1 or 2 pages, hard cap 2, with page 1 at
  {cfg.PAGE1_FILL_MIN}-{cfg.PAGE1_FILL_MAX}% fill. Four experiences at {cfg.EXPERIENCE_BULLETS[0]}-{cfg.EXPERIENCE_BULLETS[1]} bullets, plus
  {cfg.DEEP_PROJECT_COUNT} projects at {cfg.PROJECT_BULLET_TARGET} bullets and the rest at {cfg.DEEP_PROJECT_FALLBACK}, is the expected volume
  and it fits. Spacing, margins and font are tuned automatically afterwards, so
  write for depth and quality, never to hit a page count. Do not thin bullets
  below the counts above to save space - the depth split already reflects what
  this posting is worth reading about.
======================================================
"""


def _pool() -> str:
    return cfg.PROJECT_POOL.read_text(encoding="utf-8")


def _job_block(job: dict) -> str:
    return f"""
==================== TARGET ROLE ====================
Title    : {job.get('title', '')}
Company  : {job.get('company', '')}
Location : {job.get('location', '')}

Job description:
{(job.get('description') or '').strip()}
=====================================================
"""


def _references(job: dict) -> str:
    """Past resumes for adjacent roles, when reuse is enabled."""
    if not cfg.USE_REFERENCE_RESUMES:
        return ""
    from . import reference
    try:
        return reference.reference_block(job, cfg.REFERENCE_COUNT)
    except Exception:
        return ""      # reference material is an aid, never a hard dependency


def tailor_prompt(job: dict) -> str:
    return f"""{_rulebook()}
{_pool()}
{_references(job)}
{_job_block(job)}

TASK
Write the tailored content for this role, targeting a genuine {cfg.BUILD_TARGET:.0f}% match
against the job description (floor {cfg.BUILD_FLOOR:.0f}%). This is the FIRST build: it goes
to a senior recruiter for review, and their assessment is what lifts it past
{cfg.MATCH_FLOOR:.0f}%. So write honest, well-evidenced content and let the review find the
rest - do not stretch, pad or over-claim trying to hit {cfg.MATCH_TARGET:.0f}% in one pass.
Where the JD asks for something the candidate lacks, close the gap with honest
work - an aligned project built on real, free, verifiable tools - never a
fabricated claim and never a hedge phrase like "X-style" or "exposure to".

Return ONLY this JSON object:
{CONTENT_SCHEMA}
"""


def retarget_prompt(job: dict, base_content: dict, base_label: str) -> str:
    """Edit an existing workspace resume to target a new posting.

    Cheaper and more consistent than writing from scratch: the bullets in the
    base resume are already interview-tested, so only what the new JD actually
    changes needs rewriting.
    """
    return f"""{_rulebook()}
{_pool()}
{_job_block(job)}

EXISTING RESUME TO RETARGET - "{base_label}"
This resume was written for an adjacent role and already follows every rule
above. You are adapting it to the posting shown before it.

{json.dumps(base_content, ensure_ascii=False, indent=2)}

BULLET INDEX MAP - use these exact numbers for every `index` field.
The JSON above is a 0-based array; `index` is NOT. Read the numbers here.
{index_map(base_content)}

TASK
Return targeted EDIT OPERATIONS that retarget this resume to the new posting.
Do not restate anything you are not changing.

What to change:
1. The summary - it must speak to THIS posting's focus, still opening with the
   plain word "Engineer".
2. Skills rows - reorder and reword to mirror this JD's terminology, keeping the
   AI Tooling row. Remove a technology only if nothing in this resume backs it.
3. Experience bullets and titles - reframe for this JD's domain, inside each
   role's locked scope. Bullets that already fit can stay untouched.
4. Aligned projects - go through them ONE AT A TIME and ask whether each fits
   THIS posting. The base resume was written for a different role, so its
   aligned projects are the least likely part to carry over. Replace any that
   does not fit - with a real pool project that does, or with a synthetic
   project composed on this JD's stack. Healthonyx and Causica are core and
   never change. If the role genuinely centres on one real pool project, mark
   that project kind="core" too (3 core + 3 aligned). Keep the total at exactly
   {cfg.PROJECT_COUNT}. Also refresh each surviving project's `location` tech list so it
   names at least {cfg.PROJECT_TECH_MIN} technologies its bullets actually demonstrate.
5. Project depth, weighted by relevance - the {cfg.DEEP_PROJECT_COUNT} projects closest to THIS
   posting end at {cfg.PROJECT_BULLET_TARGET} bullets, every other project at {cfg.DEEP_PROJECT_FALLBACK}. Use
   add_project_bullet to bring a project up to its target with material that
   fits this JD. Never leave a project below {cfg.CORE_BULLETS[0]}.
6. Achievements - retarget the three role-specific bullets.

Keep every locked date, every bullet-count rule, and the provenance labels. A
replacement project must sit inside the {cfg.SYNTHETIC_DATE_FLOOR}..{cfg.SYNTHETIC_DATE_CEILING}
synthetic date window and must take a start month that keeps the movable projects
spread evenly across it - typically the slot the project it replaces occupied.

Available operations - use only these:
{EDIT_OPS_SCHEMA}

Return ONLY this JSON object:
{{
  "edits": [ ...edit operations... ],
  "applied": ["one line per change, saying why this posting needed it"],
  "rejected": []
}}
"""


def condense_prompt(job: dict, content: dict, mode: str) -> str:
    """Shrink content that will not fit two pages even at maximum compression.

    Two modes, applied in order, because losing a point is the last thing tried
    and never the first: `merge` folds two bullets into one that still carries
    both facts, `trim` removes the single weakest bullet outright.
    """
    if mode == "merge":
        instruction = f"""
MERGE POINTS - do not delete any fact.

The document is one or two lines too long. Fold bullets together so the SAME
information survives in fewer lines.

- Find the two bullets in one entry that overlap most, and write ONE bullet
  carrying both mechanisms and both results. The merged bullet may be longer
  than either original; it must still be shorter than the two combined.
- Prefer merging inside the LEAST JD-relevant project. Never touch the first
  bullet of any project - it is the plain-English "what it is" opener.
- A project may end at {cfg.CORE_BULLETS[0]} bullets after merging. Never go below {cfg.CORE_BULLETS[0]}.
- Experience entries may drop to {cfg.EXPERIENCE_BULLETS[0]} bullets the same way.
- Nothing is deleted in this pass. Every mechanism, number and keyword present
  before must still be findable after. If you cannot preserve a fact, leave
  that pair alone and merge a different one.
"""
    else:
        instruction = f"""
REMOVE THE WEAKEST POINT - last resort.

Merging has already been tried and the document still exceeds {cfg.MAX_PAGES} pages.
Remove the single weakest bullet, and only that one.

- Weakest means: least JD-relevant, least technically specific, most redundant
  with a bullet that remains. Judge against THIS job description.
- DECIDE BY KEYWORD SURVIVAL FIRST. Before removing a bullet, list the
  technologies, techniques and domain terms it names, then check whether EVERY
  one of them still appears somewhere else in this resume - another project,
  an experience entry, or Skills. Remove the bullet whose keywords are fully
  covered elsewhere. A bullet naming the ONLY occurrence of a term the job
  description asks for is never the weakest one, however short it is.
- Between two bullets that both survive that test, remove the one further from
  what this posting is about.
- Never remove a project's first bullet, a bullet carrying a metric no other
  bullet carries, or the only bullet backing a skill listed in Skills.
- Remove ONE bullet per pass. Do not rebalance or rewrite the rest.
- Do not take any project below {cfg.ABSOLUTE_BULLET_FLOOR} bullets or any experience below
  {cfg.EXPERIENCE_BULLETS[0]}. If every candidate would break that, merge instead.
"""
    if mode == "prune":
        instruction = f"""
PRUNE THE LEAST JD-RELEVANT PROJECTS - final resort before the build fails.

Merging and single-point removal have both run and the document is STILL over
{cfg.MAX_PAGES} pages. What remains is more than one line, so removing one bullet from
somewhere in the document is too small to help.

Concentrate the loss where this employer is least likely to read.

1. RANK THE PROJECTS by how much this specific job description would care about
   each one. Count the technologies, techniques and domain terms each project
   names that the posting actually asks for. The project naming fewest is the
   least relevant.
2. Take the ONE or TWO least relevant projects. Remove ONE or TWO points from
   them - at most two points in total across the whole pass.
3. Do NOT strip a project down and do NOT remove a project. Every project keeps
   its name, its label, its dates and at least {cfg.ABSOLUTE_BULLET_FLOOR} bullets. This pass thins
   the least relevant projects slightly; it never guts them.
4. KEYWORD SURVIVAL STILL APPLIES, exactly as in the removal pass. Before
   removing a point, list the technologies it names and confirm every one still
   appears elsewhere in this resume. A point naming the ONLY occurrence of a
   term this posting asks for is never removable, even in the least relevant
   project.
5. Never remove a project's first bullet - it is the plain-English opener - and
   never remove the only bullet backing a skill listed in Skills.
6. Touch NOTHING in the most relevant projects, in Experience, in Education or
   in Skills.
"""

    return f"""{_rulebook()}
{_job_block(job)}

CURRENT CONTENT (too long for {cfg.MAX_PAGES} pages at maximum spacing compression):
{json.dumps(content, ensure_ascii=False, indent=2)}

TASK
{instruction}
Change nothing else. Every other bullet, project, date, label and skills row
stays exactly as it is.

Return ONLY the corrected JSON object in the same schema.
"""


def repair_prompt(job: dict, content: dict, violations: list[str]) -> str:
    listed = "\n".join(f"  {i}. {v}" for i, v in enumerate(violations, 1))
    return f"""{_rulebook()}
{_pool()}
{_job_block(job)}

Your previous content object FAILED the rule checks below.

RULE VIOLATIONS TO FIX:
{listed}

PREVIOUS CONTENT:
{json.dumps(content, ensure_ascii=False, indent=2)}

TASK
Fix every violation IN ONE PASS. Change only what the violations require plus
whatever is needed to keep the result coherent - preserve the strong existing
wording everywhere else. Never fix a violation by deleting content: if a bullet
is too soft, rewrite it with a real mechanism and measurement rather than
removing it.

DO NOT BREAK THESE WHILE FIXING THE ABOVE. Each repair round costs a full
rebuild, and the expensive rounds are the ones caused by a fix that satisfied
its own violation and tripped a different rule on the way - adding skills rows
to cover a project's tech list, for example, and ending up with nine rows. Check
your corrected object against every count below BEFORE returning it:
  - Skills: {cfg.SKILLS_ROWS[0]}-{cfg.SKILLS_ROWS[1]} rows, and the Certifications
    and AI Tooling rows are both still present. Cover a missing technology by
    adding it to the most relevant EXISTING row, not by adding a new row.
  - Projects: exactly {cfg.PROJECT_COUNT}, each keeping its bullet count
    ({cfg.CORE_BULLETS[0]}-{cfg.CORE_BULLETS[1]} core,
    {cfg.ALIGNED_BULLETS[0]}-{cfg.ALIGNED_BULLETS[1]} aligned), and the first
    bullet of each still names and explains the project.
  - Experience: exactly the four locked companies, in order, each with
    {cfg.EXPERIENCE_BULLETS[0]}-{cfg.EXPERIENCE_BULLETS[1]} bullets.
  - Summary: one bullet, opening with the plain word "Engineer".

Return ONLY the corrected JSON object in the same schema.
"""


EDIT_OPS_SCHEMA = """[
  {"op": "replace_summary", "value": "the rewritten summary"},

  {"op": "replace_position", "company": "Employer B", "value": "new title"},
  {"op": "replace_experience_bullet", "company": "Perspect AI", "index": 2, "value": "..."},
  {"op": "add_experience_bullet", "company": "Example University", "value": "..."},

  {"op": "replace_project_bullet", "project": "TritonKernels", "index": 3, "value": "..."},
  {"op": "add_project_bullet", "project": "ClusterWatch", "value": "..."},
  {"op": "replace_project", "project": "PipelineForge",
   "value": {"name": "...", "start_date": "YYYY-MM", "end_date": "YYYY-MM",
             "location": "Provenance label | Tech1, Tech2", "highlights": ["...", "..."]}},

  {"op": "replace_skill_row", "label": "Cloud and Infrastructure", "details": "..."},
  {"op": "add_skill_row", "label": "...", "details": "..."},
  {"op": "remove_skill_row", "label": "..."},

  {"op": "replace_achievement", "index": 1, "value": "Capability Label: sentence"},
  {"op": "add_achievement", "value": "Capability Label: sentence"},
  {"op": "replace_education_highlight", "institution": "Example University", "value": "..."}
]"""


def index_map(content: dict) -> str:
    """1-based numbering of every addressable bullet.

    The content object is dumped as JSON, whose arrays read as 0-based, while
    `index` is 1-based. Models followed the data and sent index 0, so the edit
    was refused and the change silently lost. Spelling the numbers out removes
    the guess.
    """
    lines: list[str] = []

    for entry in content.get("experience") or []:
        company = entry.get("company", "?")
        bullets = entry.get("highlights") or []
        lines.append(f'experience "{company}" ({len(bullets)} bullets):')
        for i, bullet in enumerate(bullets, 1):
            lines.append(f"    index {i}: {str(bullet)[:90]}")

    for project in content.get("projects") or []:
        name = project.get("name", "?")
        bullets = project.get("highlights") or []
        lines.append(f'project "{name}" ({len(bullets)} bullets):')
        for i, bullet in enumerate(bullets, 1):
            lines.append(f"    index {i}: {str(bullet)[:90]}")

    achievements = content.get("achievements") or []
    lines.append(f"achievements ({len(achievements)} role-specific):")
    for i, achievement in enumerate(achievements, 1):
        lines.append(f"    index {i}: {str(achievement)[:90]}")
    if not achievements:
        lines.append("    (none yet - use add_achievement, not replace_achievement)")

    return "\n".join(lines)


def revise_prompt(job: dict, content: dict, assessment: str,
                  current_score: dict | None = None) -> str:
    score_block = ""
    if current_score:
        score_block = (
            "\nCURRENT MATCH ASSESSMENT (machine-scored):\n"
            + json.dumps(current_score, ensure_ascii=False, indent=2)
        )
    return f"""{_rulebook()}
{_pool()}
{_job_block(job)}

CURRENT RESUME CONTENT (this exact resume already exists - you are editing it):
{json.dumps(content, ensure_ascii=False, indent=2)}

BULLET INDEX MAP - use these exact numbers for every `index` field.
The JSON above is a 0-based array; `index` is NOT. Read the numbers here.
{index_map(content)}
{score_block}

==================== SENIOR RECRUITER ASSESSMENT ====================
{assessment.strip()}
=====================================================================

TASK
Fix THIS resume. You are not writing a new one.

Return a list of targeted EDIT OPERATIONS. Each one names exactly what to change
and what to change it to. Everything you do not touch stays exactly as it is -
that is the point. Do NOT return a full resume, and do not restate unchanged
bullets.

Rules for the edits:
1. Emit an edit for EVERY defensible, actionable point in the assessment. Do not
   merely acknowledge the feedback.
2. Edit the smallest thing that fixes the point. If one bullet is weak, replace
   that one bullet - not the whole project, and not the whole resume.
3. NEVER remove content to satisfy feedback. There is no delete operation for
   bullets or projects. A weak point gets rewritten with a real mechanism and
   JD-relevant framing - plus a measurement only where one honestly exists.
   If the reviewer asks for "more metrics", satisfy it with genuine specificity
   (mechanism, failure mode, method), NOT by inventing numbers. A fabricated
   figure is a worse defect than the vagueness it replaced.
4. `index` is 1-based and refers to the bullet's position in the list above.
   Read the current content carefully and target the right index.
5. If the reviewer flags a missing skill or keyword, add it where it is HONEST:
   rewrite a real bullet inside the locked scope, replace a weaker aligned
   project with one built on real free tools, or add a skills row that a bullet
   in this same resume genuinely backs. Never fabricate, and never paper over a
   gap with a hedge phrase.
6. If the reviewer flags an unsubstantiated claim, either substantiate it with a
   real bullet or remove the claim from skills - do not leave it standing.
7. If a suggestion would break the rulebook (drop the achievements section,
   reorder sections, cut below six projects, drop Healthonyx or Causica, invent
   an employer, leave the {cfg.SYNTHETIC_DATE_FLOOR}..{cfg.SYNTHETIC_DATE_CEILING} synthetic
   date window, move a locked core date, add a company-fit
   achievement label), do NOT emit an edit for it. Record it in `rejected` with a
   one-line reason.
8. Every rule in the rulebook still applies to the result.

Available operations - use only these:
{EDIT_OPS_SCHEMA}

Return ONLY this JSON object:
{{
  "edits": [ ...edit operations... ],
  "applied": ["one line per suggestion you acted on, saying what changed"],
  "rejected": [{{"suggestion": "...", "reason": "..."}}]
}}
"""


_EDUCATION_NOTE = """
EDUCATION THE CANDIDATE HOLDS - apply this before verdicting any degree line.
The resume's Education section is the authority; this states plainly what it
means, because degree lines were being marked `partial` for qualifications the
candidate fully holds.

  - A completed BACHELOR'S degree in a computer/engineering discipline.
  - A MASTER'S degree in a computing discipline.

Therefore:
  - "Bachelor's degree required", "B.S. in CS or related field", "University
    degree (equivalent to Bachelors)" -> verdict `met`. A held Master's
    satisfies a Bachelor's requirement; it is strictly higher.
  - "Master's degree preferred", "M.S. or equivalent" -> verdict `met`.
  - "Bachelor's in Computer Science, Engineering, Mathematics OR A RELATED
    TECHNICAL FIELD" -> `met`. Do not downgrade because the named major is not
    a word-for-word match; that is what "related field" means.
  - Only mark a degree line short of `met` when it asks for something genuinely
    not held: a PhD, a specific non-computing discipline the candidate did not
    study, or a requirement to be a CURRENT student graduating on a future date.
  - A line combining a degree with tenure ("Master's plus 3 years") is judged on
    the tenure half; the degree half is met.
"""


def score_prompt(job: dict, resume_yaml: str) -> str:
    return f"""{_job_block(job)}

CANDIDATE RESUME (RenderCV YAML - read the cv.sections content, ignore design):
{resume_yaml}
{_EDUCATION_NOTE}
TASK
Act as the hiring manager screening this application. Walk EVERY line item in
the job description's Required/Minimum qualifications, every line item in the
Preferred/Nice-to-have qualifications, and every entry in the posting's skills
checklist, one at a time. For each one, decide whether the resume evidences it,
and point at the specific bullet or skills row that does (or say plainly that
nothing does).

TAKE THE LINE ITEMS FROM THE POSTING, DO NOT INVENT THEM. Each of the three
lists is drawn from a section the posting actually has:

  - `required` - the Required / Minimum / Basic qualifications list, but ONLY
    the items that describe verifiable capability: experience, skills, tools,
    domains, education, years. See the disposition rule below.
  - `preferred` - ONLY an explicit Preferred / Nice-to-have / Bonus / "a plus"
    section. Many postings have none. If this posting has none, return an empty
    list. Do not manufacture preferred items out of the responsibilities,
    the team description, or the company blurb.
  - `skills_checklist` - ONLY the posting's own list of skill tags, where it
    has one. If there is none, return an empty list.
  - `dispositions` - every qualification line that describes an attitude,
    motivation, feeling or culture fit rather than a verifiable capability:
    "passion for our mission", "excitement to grow", "curiosity", "willingness
    to take risks", "you love beautiful interfaces", "constructive
    disagreement", "drive to learn". These go here INSTEAD OF `required`, never
    in both.

    JUDGE THE SUBSTANCE, NOT THE GRAMMAR. Many postings write their whole
    qualifications list in the second person - "You have hands-on experience
    with X", "Are fluent in PyTorch and JAX", "Enjoy stress-testing models",
    "Thrive in fast-moving environments". A line is a REQUIREMENT whenever it
    names a technology, tool, domain, technique, degree or quantity of
    experience, however it is phrased. Only a line with no evidenceable content
    at all is a disposition. "Enjoy debugging distributed systems" is a
    distributed-systems requirement; "Enjoy working with kind people" is not.

    Filing a whole qualifications section under `dispositions` leaves nothing to
    score and discards a finished resume, so when a line could plausibly go
    either way, put it in `required`.

DISPOSITIONS ARE REPORTED BUT NOT SCORED. A resume cannot evidence a feeling.
Marking one down because the candidate did not write "I am passionate about
real estate" penalises the absence of fluff, not the absence of ability, and
every honest candidate would lose the same points. So they carry no weight -
report each one with the behaviour in the resume that is consistent with it (or
note that nothing speaks to it) and move on. Do not let a disposition become a
gap or a repair instruction: the fix would be a sentence asserting enthusiasm,
which is exactly the kind of unfalsifiable filler this workspace bans.

Be correspondingly strict on the capability items that DO carry weight. If a
named technology appears only in a tech-stack line and one bullet, that is
"partial", not "met" - thin evidence is what the depth of a screen actually
turns on.

This matters more than it looks: the score is a weighted mean over these lists,
so inventing items changes the denominator and makes the same resume score
differently on two runs. A section the posting does not have is weighted out
entirely - an empty list costs the candidate nothing. Copy each `item` verbatim
from the posting so the same JD always yields the same list.

READ THE WHOLE DOCUMENT, NOT KEYWORDS. You are a senior recruiter, not a
string matcher. Judge each JD item against the candidate's demonstrated
capability across every section - summary, skills, experience, projects,
achievements, education - taken together. Evidence counts when the work is
genuinely shown, even if the resume's wording differs from the JD's wording
(e.g. "PySpark" evidences Spark; "service/interface boundaries" evidences
object-oriented design; "GitHub Actions fail-closed gates" evidences CI/CD).
Never mark an item missing merely because the JD's exact token is absent, and
never credit an item merely because the token is present.

Substantiation rule: a skills-row entry is "unsupported" only when NOTHING
anywhere in the resume demonstrates that capability. A tool named in a project's
tech-stack line, in coursework, or exercised inside a bullet's described
mechanism IS backing evidence - do not demand a bullet whose sentence repeats
the tool's name. Standard, universally-paired tooling (a container runtime
alongside Kubernetes, an IaC tool alongside a cloud deploy) counts as supported
when the surrounding work plainly required it. Reserve "unsupported" for claims
with no plausible backing anywhere in the document.

Hedging is still not evidence: "familiarity with", "exposure to", and "X-style"
describe acquaintance, not work - mark those "partial" at best.

DO NOT RETURN AN OVERALL PERCENTAGE. The match percentage is computed in code
from the verdicts you assign below - you do not need to add anything up, and a
number you supply would be ignored. Your job is the judging, not the
arithmetic. Spend your effort on getting each individual verdict right, because
each one directly moves the final score.

The one number you do return is `depth_adjustment`: a single penalty for how
the evidence would actually read to a hiring manager at this level. Pick
exactly one of these four values - never interpolate, never a positive number:

    0    evidence matches the posting's level
    -4   mostly right, one notable stretch (academic evidence where the posting
         wants production ownership, or scale below what is asked)
    -8   a real level mismatch (career stage clearly under the bar, or the core
         responsibility is evidenced only indirectly)
    -12  the candidate would not pass a screen despite the keyword coverage

Judge the band against THIS posting's seniority. An entry-level or new-grad
posting expects academic and project evidence - that is the target profile, not
a stretch, so it takes 0. Do not use this field to re-punish gaps you already
recorded as "partial" or "missing" verdicts; those are counted already, and
docking them twice is double-scoring. Reserve it for a mismatch the line items
genuinely do not capture. When in doubt, 0.

Judge the resume as it actually reads to a human reviewer - do not anchor on,
defer to, or reproduce any match percentage the job posting itself displays.

Return ONLY this JSON object:
{{
  "depth_adjustment": 0 | -4 | -8 | -12,
  "required": [
    {{"item": "verbatim JD requirement", "verdict": "met" | "partial" | "unsupported" | "missing",
      "evidence": "the resume bullet or skills row that supports it, or why nothing does"}}
  ],
  "preferred": [
    {{"item": "...", "verdict": "...", "evidence": "..."}}
  ],
  "skills_checklist": [
    {{"item": "skill named in the posting's skills list", "verdict": "...", "evidence": "..."}}
  ],
  "dispositions": [
    {{"item": "attitude/motivation/culture line from the posting", "verdict": "...",
      "evidence": "behaviour in the resume consistent with it, or nothing speaks to it"}}
  ],
  "strengths": ["concrete strength against this JD"],
  "gaps": [
    {{"gap": "what is missing or weak", "fixable": true,
      "fix": "the specific honest change that would close it, or why it cannot be closed honestly"}}
  ],
  "unsubstantiated_claims": ["skill or claim that IS PRESENT somewhere in this resume "
    "(a skills row, a summary phrase) but has zero backing bullet anywhere. Do NOT put "
    "a JD requirement here just because the resume lacks it entirely - that belongs in "
    "required/preferred as 'missing', or in gaps. Only list something the resume "
    "actually claims but never proves. NEVER list a certification, a licence, an "
    "AI-tooling entry, an award, an academic honour, or an interest: a credential is "
    "vouched for by its issuer and day-to-day tooling is a fact about how the "
    "candidate works - neither needs a project bullet to be true. Likewise do not "
    "list breadth entries in a languages or platforms row that coursework already "
    "covers; only flag a claim that would actually collapse in an interview."],
  "hedge_phrases": ["a hedging phrase QUOTED FROM THE RESUME that would collapse "
    "under interview questioning. It must appear verbatim in the resume body. Never "
    "quote the job description here - the posting's own wording ('familiarity with "
    "X', 'exposure to Y') is the employer hedging, not the candidate, and rewriting "
    "it is meaningless. If the resume does no hedging, return an empty list."]
}}
"""
