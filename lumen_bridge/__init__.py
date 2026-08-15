"""Lumen <-> Resume workspace bridge.

Lumen ships a resume builder wired to a different candidate and a different
rulebook (one forced page, 6.6pt font, 2 bullets per project, no achievements).
This package replaces that half of Lumen with a generator that follows the
rules in AGENTS.md and .cursor/rules/role-resumes.mdc, writes YAML into
`resumes/`, and renders PDFs into `rendercv_output/resumes/`.

Entry points:
    generate.generate_resume(job)                  JD -> validated YAML + PDF
    revise.revise_resume(slug, assessment)         recruiter notes -> revision
"""

import sys

# Job descriptions and resume text carry arrows, Greek letters and dashes, and
# on Windows stdout defaults to cp1252 - especially when redirected to a file,
# where there is no console to negotiate UTF-8. Printing one of those glyphs
# then raises UnicodeEncodeError from `log=print`, the default logger.
#
# cli.py has guarded itself this way for a while, but nothing else did, so the
# batch path was unprotected: a single 'rho' in a Stripe posting and a single
# arrow in an Allied Solutions one each killed a whole chunk of 24 resumes
# mid-run. The guard belongs where every entry point picks it up - the CLI, the
# API server and any batch script alike - which is here.
for _stream in (sys.stdout, sys.stderr):
    if getattr(_stream, "encoding", None) and _stream.encoding.lower() != "utf-8":
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            # Not a reconfigurable stream (captured, wrapped, or already closed).
            # Nothing to do, and failing to import over it would be far worse.
            pass

__all__ = ["config", "generate", "revise", "validators", "layout", "store"]
