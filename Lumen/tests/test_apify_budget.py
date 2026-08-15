"""Paid fetching has to cost a predictable, bounded amount.

The Apify free plan is $5 a cycle and the actor bills $0.002 per returned
result, so the whole month is 2,500 results. It was exhausted in two runs
because nothing bounded what a run could ask for and nothing filtered what was
worth asking for:

  2026-08-12 run: 5,027 postings fetched, 2,474 discarded as too senior. 49% of
  the bill bought jobs that could never be applied to.

Two independent guards, because they fail differently. The experience-level
facet decides WHAT is fetched and can only be wrong about relevance; the budget
decides HOW MUCH and can only be wrong about volume.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import fetch_jobs as FJ  # noqa: E402


class TestExperienceLevelFilter:
    """Levels 4-6 (Mid-Senior, Director, Executive) are unreachable at two
    years, so asking LinkedIn not to return them costs no applicable job."""

    def test_the_search_url_carries_the_experience_facet(self):
        url = FJ._linkedin_search_url("privacy engineer", "United States", 336)
        assert "f_E=1,2,3" in url

    def test_senior_levels_are_never_requested_by_default(self):
        url = FJ._linkedin_search_url("software engineer", "United States", 336)
        facet = url.split("f_E=")[1]
        assert "4" not in facet and "5" not in facet and "6" not in facet

    def test_the_freshness_window_still_survives_alongside_it(self):
        """Both facets have to coexist - an earlier bug pinned f_TPR to 24h and
        cost six days of every window."""
        url = FJ._linkedin_search_url("data engineer", "United States", 336)
        assert "f_TPR=r1209600" in url and "f_E=" in url

    def test_an_explicit_empty_list_means_do_not_filter(self):
        """Distinct from None, which means "use the default". An empty f_E would
        match nothing at all, so it must be omitted rather than sent empty."""
        url = FJ._linkedin_search_url("x", "US", 336, [])
        assert "f_E" not in url

    def test_widening_to_mid_senior_is_possible_when_asked(self):
        url = FJ._linkedin_search_url("x", "US", 336, ["1", "2", "3", "4"])
        assert "f_E=1,2,3,4" in url

    def test_the_free_guest_path_is_filtered_the_same_way(self, monkeypatch):
        """It costs nothing, but an unfiltered free path still spends the run's
        time on postings the filter will reject."""
        captured = {}

        class _Resp:
            status_code = 200
            text = ""

        def fake_get(url, params=None, headers=None, timeout=None):
            captured.update(params or {})
            return _Resp()

        monkeypatch.setattr(FJ.requests, "get", fake_get)
        FJ._linkedin_cards_for_keyword("ml engineer", "United States", 25, 336)
        assert captured.get("f_E") == "1,2,3"


class TestSettings:
    def test_levels_default_to_the_reachable_ones(self):
        assert FJ.fetch_settings({})["linkedin_experience_levels"] is None
        assert FJ.DEFAULT_LINKEDIN_EXPERIENCE_LEVELS == ("1", "2", "3")

    def test_a_configured_list_is_honoured(self):
        s = FJ.fetch_settings({"fetch": {"linkedin_experience_levels": [1, 2]}})
        assert s["linkedin_experience_levels"] == ["1", "2"]

    def test_a_comma_string_is_accepted_too(self):
        s = FJ.fetch_settings({"fetch": {"linkedin_experience_levels": "1, 2, 3"}})
        assert s["linkedin_experience_levels"] == ["1", "2", "3"]

    def test_an_empty_list_survives_as_an_empty_list(self):
        """It must not collapse back to the default - "do not filter" is a
        legitimate, deliberate choice."""
        s = FJ.fetch_settings({"fetch": {"linkedin_experience_levels": []}})
        assert s["linkedin_experience_levels"] == []

    def test_a_list_setting_does_not_crash_the_integer_coercion(self):
        """Every other fetch setting goes through max(1, int(...)), which a list
        cannot survive."""
        s = FJ.fetch_settings({"fetch": {"linkedin_experience_levels": [1, 2, 3],
                                         "workers": 4}})
        assert s["workers"] == 4 and s["linkedin_experience_levels"] == ["1", "2", "3"]

    def test_the_result_budget_has_a_default(self):
        assert FJ.fetch_settings({})["linkedin_result_budget"] > 0

    def test_the_shipped_config_stays_inside_one_months_credit(self):
        """A month is $5 / $0.002 = 2,500 results. A single run must not be able
        to consume the lot."""
        cfg = FJ.load_config()
        budget = (cfg.get("fetch") or {}).get("linkedin_result_budget")
        assert budget is not None, "the paid path must be bounded in config"
        monthly = 5.0 / FJ.APIFY_USD_PER_RESULT
        assert budget <= monthly / 3, "one run should not spend a third of the month"


class TestBudgetGuard:
    @pytest.fixture
    def no_network(self, monkeypatch):
        monkeypatch.setattr(FJ, "APIFY_TOKEN", "")
        return FJ.apify_budget_remaining()

    def test_no_token_reports_nothing_rather_than_crashing(self, no_network):
        assert no_network is None

    def test_a_billing_probe_failure_never_breaks_the_fetch(self, monkeypatch):
        monkeypatch.setattr(FJ, "APIFY_TOKEN", "tok")
        monkeypatch.setattr(FJ, "json", FJ.json)

        def boom(*a, **k):
            raise OSError("apify unreachable")

        import urllib.request
        monkeypatch.setattr(urllib.request, "urlopen", boom)
        assert FJ.apify_budget_remaining() is None

    def test_an_exhausted_plan_skips_the_paid_call_entirely(self, monkeypatch):
        """It must return empty WITHOUT invoking the actor - the free guest path
        further down still runs and still costs nothing."""
        monkeypatch.setattr(FJ, "APIFY_TOKEN", "tok")
        monkeypatch.setattr(FJ, "apify_budget_remaining", lambda: (5.0, 5.0))

        called = []

        class _Client:
            def __init__(self, *a, **k):
                called.append(1)

        monkeypatch.setitem(sys.modules, "apify_client",
                            type(sys)("apify_client"))
        sys.modules["apify_client"].ApifyClient = _Client

        assert FJ.fetch_linkedin_apify(["x"], 100) == []
        assert not called, "the actor must not be constructed with no credit"

    def test_the_price_assumption_errs_high(self):
        """Tiered pricing puts FREE at $0.002 from 14 Aug; assuming the higher
        figure means the guard spends less, never more."""
        assert FJ.APIFY_USD_PER_RESULT >= 0.002
