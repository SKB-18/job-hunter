"""LinkedIn credit must only ever buy what nothing free can reach.

The metered budget is 100 postings a day. 224 company boards are configured
across Greenhouse, Lever, Ashby, SmartRecruiters, Workable and BambooHR, all
free and unlimited, so a credit spent on a company already on one of those
boards is wasted twice: it buys a posting we would have had anyway, and it
displaces one only LinkedIn could have supplied.

The tests that matter most here are the ones about NOT over-excluding. Dropping
a query is cheap to get wrong in the expensive direction - a slug that matches
too eagerly silently removes a whole discipline from the paid search, and
nothing in the output would show it.
"""
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import linkedin_gap as LG  # noqa: E402


@pytest.fixture
def covered():
    return LG.covered_companies({
        "greenhouse_companies": ["stripe", "scale-ai", "airbnb"],
        "ashby_companies": ["openai", "elevenlabs"],
        "lever_companies": ["palantir"],
    })


class TestCoverage:
    def test_every_board_list_contributes(self, covered):
        assert {"stripe", "scaleai", "airbnb", "openai", "elevenlabs",
                "palantir"} <= covered

    def test_missing_lists_are_not_an_error(self):
        assert LG.covered_companies({}) == set()

    def test_workday_entries_are_dicts_and_must_still_register(self):
        """Workday needs a tenant, a host and a site, so its list holds dicts
        rather than slugs. Passing those through str() yielded
        "{'slug': 'nvidia', ...}" as the company name, so every Workday
        employer read as uncovered and kept drawing paid LinkedIn queries for
        postings that were already free - 28 employers' worth."""
        covered = LG.covered_companies({"workday_companies": [
            {"slug": "nvidia", "wd": "wd5", "site": "X", "name": "NVIDIA"},
            {"slug": "capitalone", "wd": "wd12", "site": "Y", "name": "Capital One"},
        ]})
        assert LG.is_covered_free("NVIDIA", covered)
        assert LG.is_covered_free("Capital One", covered)
        assert not any("{" in c for c in covered), "a dict leaked in as a name"

    def test_both_the_slug_and_the_display_name_are_matched(self):
        """The posting says "Capital One"; the slug is "capitalone"."""
        covered = LG.covered_companies({"workday_companies": [
            {"slug": "capitalone", "name": "Capital One"}]})
        assert LG.is_covered_free("capitalone", covered)
        assert LG.is_covered_free("Capital One", covered)

    def test_a_dead_board_slug_must_not_be_treated_as_coverage(self):
        """40 Greenhouse slugs in the shipped config fetched NOTHING - uber,
        netflix, nvidia, openai, tesla, github among them - because those
        companies had moved boards. Each one still suppressed the LinkedIn
        query that was the only remaining way to reach that employer, so the
        posting was neither fetched free nor bought. Verified slugs only;
        diag/verify_boards.py is what proves one."""
        covered = LG.covered_companies({"greenhouse_companies": ["uber"]})
        keep, _ = LG.gap_queries(["software engineer Uber"], covered)
        assert keep == [], "a CONFIGURED slug does suppress - so only list live ones"

    @pytest.mark.parametrize("name", [
        "Stripe", "stripe", "Stripe, Inc.", "STRIPE", "Scale AI", "scale-ai",
        "OpenAI", "open ai",
    ])
    def test_spelling_differences_do_not_defeat_a_match(self, name, covered):
        """Board slugs and posting names rarely match literally, and every miss
        buys a posting we already had."""
        assert LG.is_covered_free(name, covered)

    @pytest.mark.parametrize("name", [
        "Google", "Meta", "Apple", "Netflix", "Uber", "Goldman Sachs",
    ])
    def test_the_employers_only_linkedin_can_reach_are_not_covered(self, name, covered):
        """These run closed career portals on no readable board - they are
        exactly what the paid path exists for."""
        assert not LG.is_covered_free(name, covered)

    def test_a_short_slug_cannot_swallow_unrelated_companies(self):
        """A two-character slug is a substring of half the companies alive.
        Without the length floor it would exclude them all from LinkedIn and
        nothing in the output would say so."""
        covered = LG.covered_companies({"greenhouse_companies": ["ai", "co"]})
        assert not LG.is_covered_free("Google", covered)
        assert not LG.is_covered_free("Coinbase", covered)

    def test_an_empty_company_is_not_covered(self, covered):
        assert not LG.is_covered_free("", covered)
        assert not LG.is_covered_free(None, covered)


class TestGapQueries:
    def test_a_query_naming_a_covered_company_is_dropped(self, covered):
        keep, drop = LG.gap_queries(["software engineer Stripe"], covered)
        assert keep == [] and drop == ["software engineer Stripe"]

    def test_a_query_naming_an_unreachable_company_is_kept(self, covered):
        keep, _ = LG.gap_queries(["software engineer Google"], covered)
        assert keep == ["software engineer Google"]

    def test_a_plain_discipline_query_is_always_kept(self, covered):
        """No company named means no board covers it - that is the paid path's
        whole purpose."""
        keep, drop = LG.gap_queries(
            ["privacy engineer", "machine learning engineer", "data engineer"],
            covered)
        assert len(keep) == 3 and drop == []

    @pytest.mark.parametrize("query,slug", [
        # Both of these were really being dropped against the live config.
        ("speech recognition engineer", "cognition"),
        ("multimodal machine learning engineer", "modal"),
        ("observability engineer", "observe"),
    ])
    def test_a_slug_hiding_inside_a_word_does_not_drop_a_discipline(self, query, slug):
        """The expensive failure, and it was live: "recognition" contains
        "cognition" and "multimodal" contains "modal" once spaces are stripped,
        so two whole disciplines were being removed from the paid search with
        nothing in the output to show it."""
        covered = LG.covered_companies({"ashby_companies": [slug]})
        keep, drop = LG.gap_queries([query], covered)
        assert keep == [query] and drop == []

    def test_a_company_named_as_whole_words_is_still_dropped(self):
        """The fix must not cost the saving it exists to protect."""
        covered = LG.covered_companies({"ashby_companies": ["modal", "scale-ai"]})
        keep, drop = LG.gap_queries(
            ["research engineer Modal", "ml engineer Scale AI"], covered)
        assert keep == [] and len(drop) == 2

    def test_a_multi_word_company_name_matches(self):
        covered = LG.covered_companies({"greenhouse_companies": ["hudsonrivertrading"]})
        keep, _ = LG.gap_queries(["swe Hudson River Trading"], covered)
        assert keep == []

    def test_recognition_is_not_cognition_for_company_names_either(self):
        covered = LG.covered_companies({"ashby_companies": ["cognition"]})
        assert not LG.is_covered_free("Recognition Systems Corp", covered)
        assert LG.is_covered_free("Cognition Labs", covered)

    def test_the_split_loses_nothing(self, covered):
        queries = ["a Stripe role", "privacy engineer", "swe Google"]
        keep, drop = LG.gap_queries(queries, covered)
        assert sorted(keep + drop) == sorted(queries)

    def test_an_empty_query_list_is_fine(self, covered):
        assert LG.gap_queries([], covered) == ([], [])


class TestResidual:
    def test_already_stored_postings_are_removed(self):
        jobs = [{"url": "https://x/1"}, {"url": "https://x/2"}]
        assert LG.residual(jobs, {"https://x/1"}) == [{"url": "https://x/2"}]

    def test_duplicates_within_the_batch_collapse(self):
        jobs = [{"url": "https://x/1"}, {"url": "https://x/1"}]
        assert len(LG.residual(jobs, set())) == 1

    def test_the_board_id_also_identifies_a_duplicate(self):
        """LinkedIn hands the same posting back under more than one URL, so the
        URL alone is not sufficient."""
        jobs = [{"url": "https://x/a", "source_job_id": "J1"},
                {"url": "https://x/b", "source_job_id": "J1"}]
        assert len(LG.residual(jobs, set())) == 1

    def test_the_baseline_is_not_mutated(self):
        """Callers measure several sources against one baseline; mutating it
        would make the second measurement wrong."""
        already = {"https://x/1"}
        LG.residual([{"url": "https://x/2"}], already)
        assert already == {"https://x/1"}

    def test_a_posting_with_no_identity_is_kept(self):
        """Better a duplicate than a silent drop."""
        assert len(LG.residual([{"title": "SWE"}], set())) == 1


class TestStoredKeys:
    def test_it_reads_both_identities(self, tmp_path):
        db = tmp_path / "jobs.db"
        conn = sqlite3.connect(db)
        conn.execute("CREATE TABLE jobs (url TEXT, source_job_id TEXT)")
        conn.execute("INSERT INTO jobs VALUES ('https://x/1','J1')")
        conn.commit()
        conn.close()
        keys = LG.stored_keys(str(db))
        assert "https://x/1" in keys and "id:J1" in keys

    def test_a_missing_database_never_blocks_a_fetch(self, tmp_path):
        assert LG.stored_keys(str(tmp_path / "nope.db")) == set()


class TestOverlapReport:
    def test_it_names_the_number_worth_watching(self):
        free = [{"url": "https://x/1"}]
        paid = [{"url": "https://x/1"}, {"url": "https://x/2"}]
        out = LG.overlap_report(free, paid, set())
        assert "1 genuinely new" in out and "50% wasted" in out

    def test_a_fully_wasted_run_is_reported_as_such(self):
        free = [{"url": "https://x/1"}]
        out = LG.overlap_report(free, [{"url": "https://x/1"}], set())
        assert "100% wasted" in out

    def test_an_empty_paid_haul_does_not_divide_by_zero(self):
        assert "0 paid posting(s)" in LG.overlap_report([], [], set())
