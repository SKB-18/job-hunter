# Job Hunter

Scrapes job boards, ranks the postings against your profile, and writes a
tailored resume for each one that is worth applying to.

Three pieces:

- **Scraper** — seven free job-board APIs (Greenhouse, Lever, Ashby, Workday,
  SmartRecruiters, Workable, BambooHR) plus optional paid LinkedIn access.
- **Ranker** — an LLM scores each posting 1-10 against your profile and names
  hard disqualifiers (wrong country, clearance required, too senior, not
  engineering, PhD required, no visa sponsorship).
- **Resume builder** — generates a resume per posting from a fixed profile,
  repairs it against a rulebook, renders it to PDF, and scores the match against
  the job description.

A Next.js dashboard sits on top: browse ranked jobs, build a resume from a
pasted job description, revise it against a recruiter assessment, and answer
application-form questions from the resume you just built.

## How it works

```
scrape → filter → dedupe → rank → build resume → repair → render → score
```

The filters are deliberate about what they drop: postings whose *floor*
experience requirement is out of reach, roles requiring a clearance, postings
that explicitly refuse visa sponsorship, and anything the ranker flags. Jobs
whose requirements were never readable (an empty description) are dropped rather
than guessed at.

Verdicts carry the version of the rules that produced them, so when a rule is
corrected the next run re-judges the postings the old rule got wrong instead of
leaving them mis-scored forever.

## Setup

```bash
pip install -r requirements.txt          # or install into a venv
cp .env.example .env                     # then fill in AZURE_OPENAI_API_KEY

cd Lumen/frontend && npm install
```

Then edit:

1. **`lumen_bridge/base_profile.py`** — ships as a placeholder template. Put
   your own name, education, experience and projects here. Nothing in this file
   is invented per job, so whatever is here lands on every resume.
2. **`Lumen/config.yaml`** — your Azure endpoint and deployment name, the job
   titles to search, salary floor, experience ceiling and freshness window.

Run it:

```bash
python Lumen/src/run_pipeline.py --fetch-only   # scrape, filter, rank
python Lumen/api/server.py                      # dashboard API on :8000
cd Lumen/frontend && npm run dev                # dashboard on :3000
```

## Using it outside the United States

Set `filters.location` in `Lumen/config.yaml` to your country:

```yaml
filters:
  location: Germany
```

The US default has extra handling (state abbreviations, "remote — US only"
phrasing) because that is what it was built against. Any other value falls
through to a generic location match, and the ranker's `non_us` disqualifier is
driven by the same setting, so it follows whatever you configure.

Sponsorship filtering assumes a candidate who needs a visa. If that does not
apply to you, drop the `sponsorship` check in `Lumen/src/filter_jobs.py`.

## Notes on cost

Free by default. The board APIs cost nothing, and resume generation needs only
your own model key. LinkedIn scraping through Apify is the one paid source and
is capped in `config.yaml` (`linkedin_daily_ceiling`) — the pipeline never
exceeds it.

## What is not in this repo

Your personal data. `base_profile.py` is a template, and generated resumes,
PDFs, scrape databases and `.env` are all gitignored. Nothing here contains a
real profile, key or application history.

## Tests

```bash
python -m pytest Lumen/tests -q             # scraper, filters, ranker, API
python -m pytest lumen_bridge/tests -q      # resume builder
```

`Lumen/tests` passes on a fresh clone — 410 tests, nothing profile-dependent.

`lumen_bridge/tests` is a different matter, and it is worth being straight about
it: roughly 620 of its ~690 tests pass on a fresh clone, and the rest assert
against a **filled-in profile** — that a particular employer's bullets stay
within their scope lock, that named projects survive a revision, that specific
coursework appears. Against the placeholder `base_profile.py` those have nothing
real to check and fail by design. Fill in your own profile and they become
meaningful again; until then, treat `Lumen/tests` as the green suite.
