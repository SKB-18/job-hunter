"""The daily hundred has to be the best hundred, in the stated order.

Steady state is no longer "fetch as much as possible". The 14-day backlog is
collected, so each day brings a small number of genuinely new postings and the
work is choosing among them. On a metered scraper, fetching past the good ones
costs money and buys nothing.

Priority, as specified: reachable level first, then well-known employers over
startups, then sponsorship, then fit. Each layer only breaks ties inside the one
above it - so no amount of company prestige can lift an unreachable posting over
a reachable one, which is the property most worth pinning.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import daily_selection as DS  # noqa: E402


def job(company="Widget", tier=1, score=50.0, h1b=False, url=None, jid=None,
        posted="2026-08-13"):
    return {"company": company, "tier_rank": tier, "ai_score": score,
            "h1b_friendly": h1b, "url": url or f"https://x/{company}/{tier}/{score}",
            "source_job_id": jid or "", "posted_at": posted,
            "title": "Software Engineer"}


class TestCompanyProminence:
    @pytest.mark.parametrize("name", [
        "Google", "google", "Apple Inc.", "Meta Platforms", "NVIDIA Corporation",
        "Goldman Sachs", "OpenAI", "Anthropic", "Stripe, Inc.",
    ])
    def test_household_names_rank_top(self, name):
        assert DS.company_prominence(name) == DS.PROMINENCE_TOP

    @pytest.mark.parametrize("name", [
        "Cloudflare", "Datadog", "DoorDash", "Figma", "Waymo", "Vercel",
    ])
    def test_established_names_rank_known(self, name):
        assert DS.company_prominence(name) == DS.PROMINENCE_KNOWN

    @pytest.mark.parametrize("name", [
        "Widget Labs", "Acme Robotics", "", "Untitled Startup Inc.",
    ])
    def test_everything_else_ranks_other(self, name):
        assert DS.company_prominence(name) == DS.PROMINENCE_OTHER

    @pytest.mark.parametrize("name", [
        "Applecart", "Metabase", "Googly Analytics", "Intelligentsia",
    ])
    def test_a_substring_is_not_a_match(self, name):
        """The reason this is a word-boundary regex and not an `in` check:
        "Applecart" is not Apple and "Metabase" is not Meta, and promoting them
        would push genuinely top postings down the list."""
        assert DS.company_prominence(name) == DS.PROMINENCE_OTHER

    def test_the_more_specific_name_decides(self):
        """"Google DeepMind" must not be resolved by the "google" entry
        happening to be checked first."""
        assert DS.company_prominence("Google DeepMind") == DS.PROMINENCE_TOP

    def test_corporate_suffixes_do_not_defeat_matching(self):
        for name in ["Stripe, Inc.", "Stripe Inc", "Stripe LLC", "Stripe Ltd."]:
            assert DS.company_prominence(name) == DS.PROMINENCE_TOP


class TestLayerOrder:
    def test_level_outranks_company(self):
        """The property that matters most: a household name at an unreachable
        level must NOT outrank a reachable posting anywhere else."""
        google_mid = job("Google", tier=5, score=99)
        unknown_newgrad = job("Widget Labs", tier=0, score=10)
        assert DS.rank([google_mid, unknown_newgrad])[0] is unknown_newgrad

    def test_company_breaks_ties_within_a_level(self):
        a = job("Widget Labs", tier=1, score=99)
        b = job("Google", tier=1, score=10)
        assert DS.rank([a, b])[0] is b

    def test_sponsorship_breaks_ties_within_a_company_band(self):
        a = job("Acme", tier=1, score=80, h1b=False)
        b = job("Acme", tier=1, score=80, h1b=True)
        assert DS.rank([a, b])[0] is b

    def test_score_breaks_ties_last(self):
        a = job("Acme", tier=1, score=60, h1b=True)
        b = job("Acme", tier=1, score=95, h1b=True)
        assert DS.rank([a, b])[0] is b

    def test_new_grad_leads_entry_leads_early_mid(self):
        order = DS.rank([job("A", tier=2), job("B", tier=0), job("C", tier=1)])
        assert [j["company"] for j in order] == ["B", "C", "A"]

    def test_a_stretch_posting_sinks_below_every_ordinary_one(self):
        """2-to-5-year ranges are kept, at low priority - never dropped, never
        ahead of a role squarely aimed at two years."""
        order = DS.rank([job("Stretch", tier=5), job("Normal", tier=2)])
        assert order[0]["company"] == "Normal"

    def test_startups_are_ordered_lower_but_never_excluded(self):
        jobs = [job("Widget Labs", tier=1), job("Google", tier=1)]
        assert len(DS.rank(jobs)) == 2


class TestDailySelection:
    def test_it_returns_at_most_the_limit(self):
        assert len(DS.select_daily([job(f"C{i}") for i in range(250)], limit=100)) == 100

    def test_it_returns_the_BEST_hundred_not_the_first_hundred(self):
        jobs = [job(f"Filler{i}", tier=2, score=1) for i in range(150)]
        jobs.append(job("Google", tier=0, score=99, url="https://x/gold"))
        picked = DS.select_daily(jobs, limit=100)
        assert picked[0]["company"] == "Google"

    def test_duplicates_inside_one_day_take_one_slot(self):
        dupe = [job("Acme", url="https://x/same") for _ in range(5)]
        assert len(DS.select_daily(dupe, limit=100)) == 1

    def test_a_posting_already_stored_does_not_consume_a_slot(self):
        """Without this the daily list refills with yesterday's jobs and the
        genuinely new ones fall off the bottom."""
        old = job("Acme", url="https://x/old")
        new = job("Beta", url="https://x/new")
        picked = DS.select_daily([old, new], limit=100, seen_keys={"https://x/old"})
        assert [j["company"] for j in picked] == ["Beta"]

    def test_the_source_id_also_identifies_a_duplicate(self):
        a = job("Acme", url="https://x/a", jid="J1")
        b = job("Acme", url="https://x/b", jid="J1")
        assert len(DS.select_daily([a, b], limit=100)) == 1

    def test_an_empty_day_is_not_an_error(self):
        assert DS.select_daily([], limit=100) == []

    def test_a_missing_tier_does_not_crash_the_sort(self):
        assert len(DS.select_daily([{"company": "Acme", "url": "https://x/1"}])) == 1

    def test_a_junk_score_does_not_crash_the_sort(self):
        j = job("Acme")
        j["ai_score"] = "not a number"
        assert len(DS.select_daily([j])) == 1


class TestSummary:
    def test_it_reports_the_mix_not_just_a_count(self):
        """A hundred generic postings at unknown companies is a bad day that
        looks identical to a good one in a bare count."""
        out = DS.summarise([job("Google", tier=0), job("Widget", tier=2)])
        assert "top=1" in out and "other=1" in out and "tier0=1" in out

    def test_an_empty_selection_summarises_cleanly(self):
        assert DS.summarise([]) == "0 selected"
