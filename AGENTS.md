# Resume Workspace Instructions

These instructions apply to the whole `Resume` workspace.

## RenderCV workflow

- **New role resumes (LOCKED):** every new role-tailored YAML source goes in the `resumes/` subfolder (`resumes/Candidate_Name_{Company}_{Role}_CV.yaml`). The rendered PDF goes to `rendercv_output/resumes/Candidate_Name_{Company}_{Role}_CV.pdf` only — do not also copy it into `resumes/`. Legacy resumes already at the workspace root stay where they are — do not move them unless asked.
- Role-tailored resume files should be named `Candidate_Name_{Company}_{Role}_CV.yaml` when multiple roles exist for the same company, otherwise `Candidate_Name_{Company}_CV.yaml`.
- Render with `rendercv render <yaml-file>`.
- RenderCV often writes role variants to `rendercv_output/resumes/Candidate_Name_CV.pdf` because `cv.name` is shared; after rendering a variant, copy that PDF to the variant-specific PDF name, then re-render `Candidate_Name_CV.yaml` to restore the base PDF.
- **Apple AIML:** source is `Candidate_Name_Apple_AIML_CV.yaml`; primary user-facing PDF is `Candidate_Name_Apple_AIML_Resume.pdf` (also copy to `Candidate_Name_Apple_AIML_CV.pdf`). For gap-closing on this resume: **light tweaks only** — do not rewrite existing project info/keywords; slightly modify or add short wording.
- Add every new role YAML to `render_all_resumes.py`.
- Run `python sort_projects_by_date.py` after project edits.
- Measure PDF page fill after rendering. Keep a hard cap of two pages. Only **page 1** has a fill target (see the page-fill rule below); page 2 has none — let real content decide where it ends.

## Primary role-resume rules

- Paste the full job description at the very top of each role YAML as YAML comments before `cv:`.
- **LOCKED section order:** Every resume must use this section sequence: **Summary → Education → Skills → Work Experience → Projects → Certifications & Achievements**. Keep `Skills` directly below `Education`; place certifications and achievements together as the final section.
- Reframe summary, skills, professional experience, project bullets, and metrics for the specific job description.
- **Summary opener:** always start with plain `Engineer` or `Engineer focused on …` — never “expertise” in the summary opener; never invent compound role titles (e.g. not “Quantitative Latency Engineer”). Tailor the focus clause to the JD; keep experience job titles role-framed as needed.
- Keep experience order by descending start date: Example University (Research Assistant, Aug 2026-Present), Pennsylvania State University, Employer B Network Technologies, Employer C AI.
- **Example University (position: "Research Assistant", Aug 2026-Present) is now a standing base experience entry**, alongside Employer A/Employer B/Employer C. It is a semester-based, mentored AI/ML training role at the university's Quality and Patient Safety initiative (Research Lab) — real ongoing role, not synthetic. Keep bullets honest to the actual JD scope (data profiling/EDA, healthcare data-quality rules, drift detection, stakeholder/governance communication) — do not inflate into an independent senior deployment role. Tools/technologies used in the bullets can be adapted per target JD (e.g., swap AWS S3 for the JD's cloud, add RAG/LLM framing when the role is AI-heavy) since the actual toolset for this role is flexible; the scope and seniority framing must stay fixed.
- Use 4-5 bullets for each experience entry.
- Keep the Employer A title honest as `Research Assistant`, optionally with a role suffix.
- Keep companies, dates, and core facts interview-plausible; adjust emphasis and metrics only within believable bounds. **Employer B:** own only the **REST APIs you developed**—not full services/microservices.
- **Keep the `achievements` section on every role resume, AND always keep the Academic and Sports achievement bullets verbatim (from `Candidate_Name_CV.yaml`: "Academic: Multiple academic scholarships and honors; medals in National Olympiads and talent examinations in mathematics and science" and "Sports: National-level cricket player and football team member with awards for teamwork, leadership, and reliable performance under pressure") — append role-specific technical achievement bullets on top of these, never replace them.**
- **Default visual baseline:** Use the original Candidate alignment from `Candidate_Name_Glean_ContextPlatform_CV.yaml` unless a specific resume requires small measured tuning: `New Computer Modern`, centered header, justified body text, right-aligned date/location column, normal left/right page balance, standard `4.15cm` date/location column, `0.86cm` page margins as the starting point, and `\u2022` bullets. Avoid narrow/middle-shifted layouts unless the user explicitly asks.
- **Full black rendering:** All role resumes must render in black by default. Include `design.colors` with text, name, connections, section titles, and links set to `rgb(0, 0, 0)`; keep link underlines and external-link icons off unless the user asks otherwise.
- **Lock a content-adaptive spacing hierarchy on every resume; never copy universal approximate values.** Tune spacing from that resume's font, wrapping, content density, and section mix, then measure the rendered PDF.
- Wrapped lines within one point must be closest; a new point must have a consistently larger gap; comparable entry/subsection gaps must remain balanced; and every section title must have the same measured gap to its first content. Skills rows must not look more widely spaced than Experience or Project points.
- As a visual check, new-point baseline distance can be roughly 15-25% larger than wrapped-line distance, but choose exact values per resume. Keep section-title gaps within about 0.1-0.2pt and continuation lines exactly aligned beneath first-line text.
- Never recover page fill by breaking this hierarchy. Tune relevant content and balanced spacing to fill both pages; use hundredth/thousandth precision when needed.
- **Page 2 does not need to be fully filled (UPDATED RULE):** Only page 1 must land in the `>90% and <=99%` fill window. Page 2 can end wherever the real content naturally ends — do not stretch spacing or inflate entry/bullet gaps just to chase a fill percentage on the trailing page. A page 2 sitting at 60-90% fill is fine as long as it looks neat: consistent spacing throughout (same wrapped-line/bullet/entry ratios as page 1, never loosened just for page 2), no huge dangling whitespace from artificially inflated gaps, and no orphaned entry titles or split bullets at the page boundary.
- Keep the page boundary semantically clean: page 1 should end after a complete bullet or entry, and page 2 should begin with a complete heading or entry. Do not ship orphaned entry titles, detached continuation bullets, or bullets split across pages.
- Page-break edge-gap matching between page 1's bottom and page 2's top is no longer required — page 2's trailing whitespace is expected and fine.

### Spacing math — mandatory before every delivery

Convert every spacing value to points before comparing (1cm = 28.3465pt; `Nem` at font size `F`pt = `N × F`pt). Do not eyeball cm/em values directly against each other.

- **Wrapped-line gap** = `text.leading` (em) × `font_size` (pt). This is the smallest gap on the page.
- **Bullet gap** = `highlights.vertical_space_between_highlights` (cm) × 28.3465. Must be **15–25% larger** than the wrapped-line gap (e.g. wrapped 4.50pt → bullet gap 5.18–5.63pt window).
- **Entry/project gap** = `entries.vertical_space_between_entries` (em) × `font_size` (pt). Must be larger than the bullet gap (comparable-tier gaps stay balanced across Education/Experience/Projects — same value, not per-section tuning).
- **Section-title gap** = `section_titles.vertical_space_above` (cm) × 28.3465, applied identically to every section — do not vary this per section.
- Run the ratio check with a one-line `python -c` snippet (font, leading, bullet gap, entries gap → print pt values and % delta) before shipping. If bullet gap is not 15–25% above wrapped-line gap, fix the YAML, don't ship.

### Page-fill math — mandatory before every delivery

Page fill must be measured against the **usable content height**, not raw page height:

```
usable_height_pt = 792 - (top_margin_cm × 28.3465) - (bottom_margin_cm × 28.3465)
```

Measure actual rendered content span per page (top of first block to bottom of last block) with PyMuPDF (`fitz`), then `fill% = content_span / usable_height × 100`. A one-line check:

```python
import fitz
doc = fitz.open("<pdf>")
top_m, bot_m = <top_margin_cm>*28.3465, <bottom_margin_cm>*28.3465
usable = 792 - top_m - bot_m
for i, page in enumerate(doc):
    blocks = page.get_text("blocks")
    top, bottom = min(b[1] for b in blocks), max(b[3] for b in blocks)
    print(f"Page {i+1}: fill={(bottom-top)/usable*100:.2f}%")
```

- **Target: page 1 only, `>90% and <=99%` fill.** Exactly 2 pages when content needs it (`file <pdf>` must report `2 page(s)`), never 3. Page 2 has no fill target — let real content determine where it ends.
- Use one consistent spacing config (wrapped-line/bullet/entry ratios per the Spacing math section above) across the whole document — never loosen spacing specifically to inflate page 2, and never tighten it specifically to cram more onto page 1. Tune spacing once to satisfy the ratio rules and page-1 fill target; let page 2 fall out naturally.
- If page 1 doesn't land in range at the default spacing, reclaim space from margins (top/bottom), header spacing (name-to-connections, connections-to-first-section), and font size — in that order — before cutting content.

## Projects — PRIMARY RULE: exactly 6 (2 core + 4 JD-aligned)

- **Mix:** **2 core + 4 JD-aligned = 6 projects** on every new/updated role resume (prefer over older 4+2/3 or 3+4). When the role genuinely centres on a **real pool** project, that one may be promoted to a **third core**, making the shape **3 core + 3 aligned** — still exactly 6, never a 7th. Only real pool projects are promotable; a synthetic project is always aligned.
- **LOCKED - capability alignment, not industry imitation:** Use the target role's relevant tools and technologies across the four aligned projects, but do not force every project to imitate the employer, product, or industry. Projects may come from different credible domains when they demonstrate transferable architecture, algorithms, data, reliability, or product skills and show that the candidate can adapt those capabilities to the role. Normally keep only one or two projects directly modeled on the target domain; use the remaining aligned slots to prove reusable technical depth. Never add employer-branded project names or imply employer/industry experience that did not occur.
- **Core 2 (always):** Healthonyx, Causica — never drop.
- **Aligned 4:** four projects that directly fit the JD. Prefer **Private Pulse** and/or **FedPrivacyLab** as aligned slots when privacy / telemetry / DP / FL / ML-systems / governance fits; fill the rest with strong JD projects.
- **Enrichment:** every project bullet (core and aligned) must be fully enriched and technically sound—no short/vague stubs. **Bullet counts:** **6 bullets on every project**, core and aligned alike — that is the standard, not a ceiling. Drop to **5** only when a project genuinely has nothing further that is technically sound to say, and never to save space: two pages is a cap handled by spacing, not by thinning bullets. **Aligned projects need more technical detail** (architecture, eval/load method, failure modes), not thinner writeups than core.
- **Experience:** every work-experience bullet (Employer A, Employer B, Employer C) must meet the same technical-soundness bar—mechanism + change + measurement.
- Every project must start with a plain-English bullet explaining what the project is and what it does; never trim this explanation to save space.
- Use simple, plain names for synthetic projects, and do not mirror company or role names in project titles.
- **LOCKED - project provenance labels:** Project location/type fields must identify provenance with labels such as `Graduate project`, `Graduate research project`, `Graduate systems project`, `Research project`, or `Personal project`. This naming convention is mandatory for every new or updated resume. Do not use role-shaped category labels such as `Data pipeline prototype`, `ML infrastructure project`, `Developer tooling project`, or `Platform security project` as the provenance label. Keep the mix credible across the academic timeline; use no more than one `Personal project` **among the synthetic projects**. Real projects keep their locked labels — FedPrivacyLab and Private Pulse are both genuinely `Personal project`, and neither is ever relabelled to stay under the cap.
- Use open-source/free tools for synthetic projects.
- Prefer simulation over physical hardware for embedded, controls, or IoT-adjacent roles.
- Keep all projects realistic for a Computer Science graduate and interview-plausible.
- Bold role-relevant keywords in every project bullet.
- **PRIMARY RULE — synthetic project dates:** synthetics live inside the window **2024-08 → 2026-01**. The floor is when the M.S. began at Employer A: a graduate project cannot predate graduate school, and anything earlier sits inside the full-time Employer B role in India. Never a synthetic `start_date`/`end_date` outside that window.
- **Spread them evenly across the window, Employer A → the present role.** No two movable projects share a start or end month, and they must not bunch into one semester — with four movable projects, roughly one start per quarter of the window (late 2024, early 2025, mid 2025, late 2025). Do not cluster four projects in Feb–Jun 2026, and do not stack them all in Aug–Dec 2024 either.
- **Locked dates are never moved to fix spacing.** Healthonyx, Causica, FedPrivacyLab, Private Pulse, Reddit Clone, Cloud Job Scheduler and AuroraPay keep their real dates and are exempt from the spread rule; move a synthetic instead.
- Do not change dates for existing/kept real projects; only new synthetic projects get new plausible dates (≤ Jan 2026).
- **Sort projects newest first by `start_date`, then `end_date` — MANDATORY, run before every render, not just after edits.** Run `python sort_projects_by_date.py` (it now scans `resumes/*.yaml` too) after writing or editing ANY project block — including brand-new resumes — never hand-order projects by "core first, then aligned." Core projects (Healthonyx, Causica) get sorted into the list by their actual dates like everything else; they are never pinned to a fixed position. Re-verify order after any edit that touches the projects section, since reordering shifts page fill and requires a page-fill re-check per the Page-fill math section.

## AI tooling usage (LOCKED, applies to every NEW resume going forward — do not retrofit old resumes)

- **Every new resume must include AI-tool usage in the Skills section** under an "AI Tooling" label. The row **must name Claude Code** — it is the daily build loop, so it is a fact about the toolset rather than a per-JD keyword — plus whichever of Codex and Cursor is honest for the described stack. Skills-section mention only; no need to force it into project/experience bullets.
- **Free AI certifications (to-do, JD-adaptive):** add free/no-cost AI certifications to the Certifications & Achievements section, **chosen per-JD to match the company's actual tool/cloud stack** — not a fixed static list. E.g. if the JD is AWS-heavy, weight toward AWS's free AI/ML badges (AWS Educate, AWS Skill Builder free tier); if GCP-heavy, weight toward Google's free AI/ML certificates (Google Cloud Skills Boost, Google AI Essentials); if the role touches Claude/Anthropic tooling, weight toward Anthropic's free Claude/Claude Code learning materials. Only list certifications actually completed/earned — never speculative.

## Writing style and metrics

- **Achievement labels:** Never use employer-fit, job-fit, role-fit, or JD-fit phrasing such as `Company Product Fit`, `Growth Data Fit`, `Role Fit`, or `Trading Systems Fit`. Name the demonstrated capability or outcome directly, such as `GTM Workflow Systems`, `Data Reliability`, `Concurrency`, or `Production Delivery`.
- Write in human English, like a strong new grad rather than a marketing bot.
- **Tense follows the end date.** Any experience entry whose end date is `present` is a job still held, so its bullets open in **present tense** ("Profile healthcare quality datasets…", "Build governance dashboards…"), never "Profiled"/"Built". Entries with a real end date are finished work and stay past tense; the rule follows the date, not the company (today only the university Research Lab is ongoing). Only the opening verb switches — mixed tense inside a bullet is correct, since ongoing effects read present ("fields are flagged") while a banked measurement stays as it is ("reducing p50 from 4.2 to 2.6 days"). Enforced by `validators._tense_violations`, which reads the authoritative date from `base_profile.EXPERIENCE` and catches irregulars like "built".
- **PRIMARY RULE — every bullet enriched & technically sound (HARD LOCK):** **every** experience and project bullet must be fully enriched—never short/vague stubs. Each point should name a **mechanism** and what **changed**, plus how it was measured *when it genuinely was* and (when useful) a modest metric. **Technically sound ≠ has a number.** A bullet that names a real mechanism—a data structure, algorithm, protocol, isolation level, failure mode handled, schema decision, concurrency strategy—is fully sound with no metric at all. The failure mode to eliminate is the **vague** bullet (“improved performance”, “worked on the backend”), not the number-free bullet; and never bolt on an invented figure to look rigorous, since that is the first thing an interviewer probes. Cover percentiles (p50/p95/p99), CDFs, CIs, schemas, EXPLAIN/index/cache, queueing vs propagation, clock skew, stratified splits, event instrumentation, APM histograms, estimator harnesses, async workers, auth paths, KV-cache/CI gates.
- **HARD BAN:** do not ship bullets whose main claim is documented notes, partner notes, runbooks, checklists, “open notes on GitHub,” or soft collab (“communicated / collaborated / asked questions”) unless the same sentence also has a concrete mechanism + concrete result. Otherwise **delete or rewrite**. Soft skills belong in summary/skills only when the JD asks. All **2 core + 4 aligned** projects must meet this bar before shipping; enrich aligned projects with extra technical detail. Pre-ship: scan every highlight for notes/docs fluff.
- **MANDATORY POST-WRITE RECHECK:** After writing or editing bullets, re-read every experience/project highlight before render. Then run `python check_technically_sound.py <yaml>` — **zero soft/weak hits required** before deliver. If the checker fails, rewrite and re-run; do not ship.
- **Metrics:** do **not** force a number into every bullet. **Almost every project** should have **1–2 strong, realistic metric bullets** after the “what it is” opener (skip only if a metric would be useless or dishonest). **Do not thin bullet counts** when adding metrics—keep substantive technical content from the reference version and attach metrics. Synthetic projects use plausible demo/load-test numbers; employers stay production-grade.
- Avoid generic AI phrasing such as `leveraged`, `spearheaded`, `cutting-edge`, `robust end-to-end`, `passionate`, `synergy`, `utilized`, and `innovative solutions`.
- Avoid opening every bullet with `built`; choose natural verbs that fit the work.
- Use modest, production-grade metrics for employer experience: roughly 15-20% API latency cuts, 5-15% throughput/process lifts, 20-30% UI/responsiveness gains, 99.9% uptime, and 7M+ users where appropriate.
- Do not invent huge jumps, fake users, or lab-scale numbers presented as production.
- Synthetic project metrics can be realistic demo/capstone/load-test numbers if clearly scoped.

## Cover letters

- **LOCKED — do NOT auto-generate:** only write a cover letter when the user explicitly asks for one for that resume. Do not create one by default alongside a new/updated role resume.
- When asked, keep it under ~200 words.
- Sources: `cover_letters/sources/Candidate_Name_{Variant}_CL.md`
- PDFs: `cover_letters/pdfs/Candidate_Name_{Variant}_CL.pdf` via `python cover_letters/generate_cover_letter_pdf.py …`
- Deliver a clickable `file:///` PDF link alongside the resume PDF/YAML links.

## Workflow order (LOCKED — fully autonomous, run every time without being asked)

Whenever the user pastes a job description, run this full loop without being prompted step-by-step:

1. **Quick hard-blocker scan first.** Check degree requirements, required-years-of-experience, and any non-negotiable technical requirement against the real portfolio. If there's a genuine, unfixable blocker (wrong degree field, required experience that can't be reframed), say so plainly before building — don't build a resume that can't survive an interview.
2. **Build the resume aligned to the JD.** Matching runs in two stages: the **first build** targets a realistic **~85%** (floor 80%), and the **senior recruiter assessment** applied on top is what lifts it past the **90% shipping floor** (target 95%). Do not stretch or over-claim trying to reach 90% in one pass. Pick the 2 core + 4 aligned projects, reframe skills/summary, and where a real gap exists, close it with genuinely honest work (e.g., a new project using real, free, verifiable tools/frameworks — never a fabricated claim or a hedge phrase like "X-style"). Run the full mandatory pipeline every time: `sort_projects_by_date.py`, `check_technically_sound.py` (zero hits required), render, page-fill measurement (page 1 must land in `>90% and <=99%`), copy the variant PDF, restore the base resume PDF.
3. **Self-review as a senior recruiter — always, not just when something looks off.** State a match percentage, list concrete strengths, list concrete weaknesses/gaps against the JD, and say how each gap would be fixed or why it can't be fixed honestly.
4. **Apply every defensible fix immediately** — including unsubstantiated claims (a skill/tech listed with zero backing bullet in that same resume) or hedge phrases that would collapse under interview questioning. Re-validate and re-render after fixing. Do not leave it for the user to catch.
5. **Deliver the final YAML + PDF links.** No cover letter unless explicitly requested (see Cover letters section). Do not ask the user for permission to proceed through these steps — only pause if a hard blocker in step 1 makes the whole build indefensible.

## Quality loop

- When the user provides a strict assessment or reviewer suggestions, apply every defensible, actionable change to the YAML and cover letter, then revalidate and rerender. Do not merely acknowledge the feedback. Keep structural or unverifiable gaps explicit rather than inventing evidence.
- Before or after a first draft, compare the full job description to the YAML/PDF and identify missing keywords, weak claims, vague verbs, and missing tools.
- Rewrite the whole YAML around the posting, while preserving the primary rules above.
- Interrogate every bullet for **specificity**, not for numbers: add believable metrics only where they genuinely fit, ask for real unknowns if needed, and avoid unsupported claims. A vague bullet needs a concrete mechanism — which may or may not come with a figure.
- If an external Claude Code or reviewer artifact exists, read the real artifact and apply accepted suggestions; do not invent a substitute review.

## Lumen integration (automated resume generation)

`Lumen/` is a job-hunting pipeline (scrape → filter → dedupe → rank) wired into this workspace through `lumen_bridge/`. Lumen's own resume builder (`Lumen/src/build_all_resumes.py`) targets a different candidate and a conflicting rulebook — it is left in place but nothing calls it.

- **Outputs go to the normal places:** YAML to `resumes/Candidate_Name_{Company}_{Role}_CV.yaml`, PDF to `rendercv_output/resumes/Candidate_Name_{Company}_{Role}_CV.pdf`. Same naming, same folders as hand-built resumes.
- **The model never writes the YAML.** It returns a content JSON (summary, skills, experience bullets, 6 projects, 3 achievement bullets); `lumen_bridge/emitter.py` assembles the document. Section order, education, all locked dates, the verbatim Academic/Sports bullets, the black design block and the JD comment header are therefore structural, not model output.
- **Rendering is isolated.** `lumen_bridge/layout.py` renders into a temp output folder and copies the result to the variant PDF name, so the shared `Candidate_Name_CV.pdf` is never overwritten and no restore step is needed. This also makes batch runs safe.
- **Project sorting is scoped.** The bridge calls `sort_projects_by_date.py`'s `reorder_file` on the single file it built, not the script's global glob, so a Lumen run never rewrites other resumes.
- **Gates enforced per build:** match `>=80%` on a first build (target 85%) and `>=90%` once a recruiter assessment has been applied (target 95%), `<=2` pages, page-1 fill `>90%` and `<=99%`, bullet gap 15-25% over the wrapped-line gap with the entry gap above it, and `check_technically_sound.py` at zero hits. Failures are reported as `outstanding`, never hidden by dropping content.
- **Senior recruiter assessment loop:** paste an assessment into Lumen's Generate page or the Resumes page (or `python -m lumen_bridge.cli revise --slug ... --assessment ...`) and the existing resume is edited **in place** — same slug, same files, no second version. The model returns targeted edit operations (replace this bullet, this skills row, this title), Python applies them, so anything the reviewer did not raise stays byte-identical and a real diff is reported. There is no delete operation for bullets or projects: weak points get rewritten, never removed. Rule-breaking suggestions come back in a `rejected` list with a reason.
- **Overflow ladder (2 pages is a hard cap):** when content genuinely exceeds two pages, spacing is reclaimed in the AGENTS.md order — margins, then header spacing, then font size — across four levels, and the level used is reported as an outstanding note. The spacing hierarchy holds at every level. If maximum compression still cannot reach two pages, the build fails and tells you to trim content rather than shipping three pages.
- **Reusing existing resumes:** `lumen_bridge/reference.py` indexes every resume in the workspace and ranks them against a new JD. The closest few are cited in the prompt for consistency, and `BASE_RESUME_MODE: auto` retargets the closest one via the same edit operations instead of writing from scratch. Set to `off` to always write fresh, or to a slug to pin a specific starting point.
- **Job categories:** `Lumen/job_categories.yaml` defines categories and subcategories; selecting a category pulls every subcategory under it. The same taxonomy drives both the search queries sent to job boards and the title filter, so a selection works end to end. Pick them in Settings, or set `job_categories` / `job_subcategories` in `Lumen/config.yaml`.
- **Review packet:** the Generate and Resumes pages have a "Copy review packet" button producing markdown (JD + resume as shipped + machine assessment + revision history) to paste into Claude Code when writing the assessment. Also `GET /api/resumes/review-packet/{slug}`.
- **Page-fill formula is settled empirically:** measuring the 15 resumes already in `resumes/` shows the AGENTS.md formula `(bottom - top) / usable_height` puts 14/15 inside the 95-98% window (they cluster at 97.4-98.8), while `tune_page_fill.py`'s `bottom / 792` puts only 1/15 there. The bridge uses the AGENTS.md formula; treat `tune_page_fill.py`'s target as a separate, looser heuristic.
- **Entry spacing, not font size, moves page-1 fill.** Sweeping the whole font grid at entry ratio 1.40 found no layout inside the window for dense content (all 99-100%); widening the entry ratio found one immediately, because page 1 breaks before an entry heading. The search exhausts entry ratios at a font before stepping the font, capped at ratio 1.80 (shipped resumes sit at ~1.44-1.47).
- **Layout caching:** the font/spacing search starts from that resume's previous winner, then the last layout that satisfied the fill window for any resume, then the reference layout. Revisions usually settle on the first render.
- **Setup:** endpoint and deployment in `Lumen/config.yaml`, `AZURE_OPENAI_API_KEY` in `Lumen/.env`. Verify with `python -m lumen_bridge.cli doctor`.
- **Tests:** `python -m pytest lumen_bridge/tests -m "not slow" -q` for the rule/emitter/prompt suite; drop the marker filter to include real renders and full builds.
- Full detail in `lumen_bridge/README.md`.

## Professor outreach workflow

- Inputs are `professors/professor_list.xlsx` and `Candidate_Name_CV.yaml`.
- Verify first with `python professors/verify_professor_list.py --check-pages`.
- Generate with `python professors/generate_professor_resumes.py`.
- Pilot with `--limit 5` before a full batch.
- Do not change the RA, Employer B, or Employer C experience bullets for professor resumes.
- Replace only Reddit Clone with the cluster capstone from `professors/project_clusters.yaml`.
- Use neutral project names and restore the Name PDF after batch generation.
