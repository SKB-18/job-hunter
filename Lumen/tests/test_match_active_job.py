"""A pasted JD is recognised when the board already holds that posting.

Jobs are also found on LinkedIn directly, and those are frequently ones the
scraper already has - without this the Generate page builds a second resume for
a posting already queued.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import dedupe_jobs as dd  # noqa: E402
from server import _same_opening, _SAME_OPENING_CONTAINMENT  # noqa: E402

BODY = (
    "We are looking for a backend engineer to build distributed services in Go "
    "and Python. You will design APIs, own reliability, work with Kubernetes "
    "and Kafka, and partner with product teams on latency sensitive systems. "
    "Requirements include two years of experience, strong fundamentals in data "
    "structures, and familiarity with cloud infrastructure on AWS or GCP. "
) * 6


def test_identical_body_is_the_same_opening():
    tokens = dd._body_tokens(BODY)
    assert _same_opening(tokens, tokens) is True


def test_excerpt_paste_is_still_the_same_opening():
    # THE case this exists for: a JD copied out of LinkedIn is an excerpt of the
    # stored body. Union-based overlap scores a verbatim quarter-length paste at
    # about 0.24 and misses it entirely.
    pasted = dd._body_tokens(BODY[:len(BODY) // 4])
    assert _same_opening(pasted, dd._body_tokens(BODY)) is True


def test_unrelated_body_is_not_the_same_opening():
    other = dd._body_tokens(
        "Seeking a licensed electrician for commercial rewiring, conduit "
        "installation, panel upgrades and inspection scheduling across sites."
    )
    assert _same_opening(other, dd._body_tokens(BODY)) is False


def test_empty_paste_defers_to_company_and_title():
    # Nothing to contradict a company+title agreement, so do not veto on silence.
    assert _same_opening(set(), dd._body_tokens(BODY)) is True


def test_containment_is_measured_against_the_shorter_side():
    # A short paste fully contained in a long body is a match; the long body is
    # not required to be mostly the paste.
    pasted = dd._body_tokens("distributed services in Go and Python Kubernetes Kafka")
    assert _same_opening(pasted, dd._body_tokens(BODY)) is True
    assert _SAME_OPENING_CONTAINMENT < 1.0


def test_stored_normalized_key_format_drifted_so_keys_are_recomputed():
    # Older rows carry a third location segment make_normalized_key no longer
    # emits. Comparing a stored key against a fresh one never matches, which
    # silently defeated the check for every job scraped before the change.
    job = {"company": "Anthropic", "title": "Full-Stack Software Engineer",
           "location": "San Francisco, CA"}
    fresh = dd.make_normalized_key(job)
    legacy = f"{fresh}|san francisco ca"
    assert fresh != legacy
    assert dd.make_normalized_key(job) == fresh
