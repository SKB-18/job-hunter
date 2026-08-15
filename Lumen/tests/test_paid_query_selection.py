"""The paid LinkedIn slice must be the queries nothing free can reach.

Guards the bug found on 2026-08-13: the gap filter was applied AFTER slicing to
linkedin_paid_max_queries. Every company-named query lives in the config
`keywords:` list, which the taxonomy ordering puts past position 60, so the
paid slice was 60 generic discipline searches - the filter had nothing to drop,
and the day's ceiling was spent on exactly the searches the FREE guest endpoint
had already run in full.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src import linkedin_gap  # noqa: E402


def _paid_slice(named, taxonomy, covered, limit):
    """The selection fetch_all performs, isolated from the network."""
    named_set = set(named)
    prioritised = named + [k for k in taxonomy if k not in named_set]
    prioritised, dropped = linkedin_gap.gap_queries(prioritised, covered)
    return prioritised[:limit], dropped


def test_company_queries_lead_the_paid_slice():
    taxonomy = [f"backend engineer new grad {i}" for i in range(60)]
    named = ["software engineer Google", "software engineer Meta"]
    paid, _ = _paid_slice(named, taxonomy, covered=set(), limit=60)

    assert paid[:2] == named, "named-company queries must not be sliced away"


def test_covered_companies_are_dropped_before_paying():
    covered = linkedin_gap.covered_companies({"greenhouse_companies": ["openai"]})
    named = ["software engineer OpenAI", "software engineer Google"]
    paid, dropped = _paid_slice(named, [], covered, limit=60)

    assert "software engineer OpenAI" in dropped
    assert paid == ["software engineer Google"]


def test_slice_limit_still_respected():
    taxonomy = [f"query {i}" for i in range(200)]
    paid, _ = _paid_slice([], taxonomy, covered=set(), limit=60)

    assert len(paid) == 60


def test_workday_dict_entries_count_as_covered():
    """Workday holds dicts, not slugs; str()-ing them made every Workday
    employer read as uncovered and kept drawing paid queries."""
    config = {"workday_companies": [
        {"slug": "nvidia", "name": "NVIDIA", "wd": "wd5", "site": "NVIDIAExternalCareerSite"},
    ]}
    covered = linkedin_gap.covered_companies(config)
    _, dropped = _paid_slice(["machine learning engineer NVIDIA"], [], covered, limit=60)

    assert dropped == ["machine learning engineer NVIDIA"]
