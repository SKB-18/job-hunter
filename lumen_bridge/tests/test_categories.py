"""Job category taxonomy: one selection drives fetching AND filtering.

The bug these cover: config.yaml's `keywords` fed the fetchers while
filter_jobs.py carried its own hardcoded title list, and the board APIs matched
job titles against full search phrases. Selecting a category fetched jobs that
were then silently dropped, and boards returned almost nothing.
"""
from __future__ import annotations

import sys

import pytest

from lumen_bridge import config as cfg

LUMEN_SRC = str(cfg.LUMEN_DIR / "src")
if LUMEN_SRC not in sys.path:
    sys.path.insert(0, LUMEN_SRC)

categories = pytest.importorskip("categories")


@pytest.fixture(scope="module")
def taxonomy():
    categories.reload()
    return categories.all_categories()


# ── taxonomy shape ──────────────────────────────────────────────────
def test_taxonomy_loads(taxonomy):
    assert taxonomy, "job_categories.yaml should define categories"


def test_every_subcategory_carries_both_halves(taxonomy):
    """A subcategory without titles would fetch jobs the filter then drops."""
    for cat_key, cat in taxonomy.items():
        for sub_key, sub in (cat.get("subcategories") or {}).items():
            assert sub.get("search"), f"{cat_key}.{sub_key} has no search queries"
            assert sub.get("titles"), f"{cat_key}.{sub_key} has no title fragments"


def test_expected_categories_exist(taxonomy):
    for key in ("software_engineering", "ai_ml", "data", "infrastructure", "security"):
        assert key in taxonomy


def test_catalog_is_ui_shaped():
    for cat in categories.catalog():
        assert {"key", "label", "subcategories"} <= set(cat)
        for sub in cat["subcategories"]:
            assert {"key", "label", "search", "titles"} <= set(sub)


# ── selection semantics ─────────────────────────────────────────────
def test_selecting_a_category_pulls_all_its_subcategories(taxonomy):
    resolved = categories.selected_subcategories(
        {"job_categories": ["data"], "job_subcategories": []})
    got = {sub for _, sub, _ in resolved}
    assert got == set(taxonomy["data"]["subcategories"])
    assert len(got) > 1, "a category must expand to its subcategories"


def test_selecting_nothing_pulls_everything(taxonomy):
    resolved = categories.selected_subcategories({"job_categories": [], "job_subcategories": []})
    total = sum(len(c.get("subcategories") or {}) for c in taxonomy.values())
    assert len(resolved) == total


def test_subcategories_narrow_a_category():
    resolved = categories.selected_subcategories(
        {"job_categories": ["data"], "job_subcategories": ["data_engineering"]})
    assert [sub for _, sub, _ in resolved] == ["data_engineering"]


def test_a_subcategory_can_be_selected_without_its_parent():
    resolved = categories.selected_subcategories(
        {"job_categories": [], "job_subcategories": ["computer_vision"]})
    assert [sub for _, sub, _ in resolved] == ["computer_vision"]


def test_unknown_category_is_ignored_not_fatal():
    resolved = categories.selected_subcategories(
        {"job_categories": ["not_a_category"], "job_subcategories": []})
    assert resolved == []


def test_selection_is_deduplicated():
    resolved = categories.selected_subcategories(
        {"job_categories": ["data", "data"], "job_subcategories": ["data_engineering"]})
    assert len(resolved) == len({(c, s) for c, s, _ in resolved})


# ── keyword derivation ──────────────────────────────────────────────
def test_search_and_title_keywords_differ_in_shape():
    config = {"job_categories": ["software_engineering"], "job_subcategories": ["backend"]}
    search = categories.search_keywords(config)
    titles = categories.title_keywords(config)

    assert any("new grad" in s or "entry level" in s for s in search)
    assert "backend engineer" in titles
    # The point of the split: a real board title matches a fragment, not a phrase.
    assert not any(s in "backend engineer ii" for s in search if len(s.split()) > 2)


def test_manual_keywords_are_added_on_top():
    config = {"job_categories": ["security"], "keywords": ["my custom query"]}
    assert "my custom query" in categories.search_keywords(config)


def test_extra_title_keywords_are_added_on_top():
    config = {"job_categories": ["security"], "extra_title_keywords": ["Widget Engineer"]}
    assert "widget engineer" in categories.title_keywords(config)


def test_entry_level_titles_are_always_allowed():
    titles = categories.title_keywords({"job_categories": ["security"]})
    assert "new grad" in titles and "entry level" in titles


def test_keywords_are_deduplicated_and_lowercased():
    titles = categories.title_keywords({"job_categories": list(categories.all_categories())})
    assert len(titles) == len(set(titles))
    assert all(t == t.lower() for t in titles)


# ── the board-API matching bug ──────────────────────────────────────
REAL_BOARD_TITLES = [
    "Software Engineer II",
    "Backend Engineer",
    "Data Engineer, Analytics",
    "Machine Learning Engineer - New Grad",
    "Site Reliability Engineer",
]


def test_board_titles_match_fragments_not_search_phrases():
    config = {"job_categories": ["software_engineering", "ai_ml", "data", "infrastructure"]}
    search = [s.lower() for s in categories.search_keywords(config)]
    titles = categories.title_keywords(config)

    for job_title in REAL_BOARD_TITLES:
        low = job_title.lower()
        assert any(t in low for t in titles), f"{job_title} should match a title fragment"

    # At least one realistic title that the old phrase matching would have missed.
    missed_by_phrases = [t for t in REAL_BOARD_TITLES
                         if not any(s in t.lower() for s in search)]
    assert missed_by_phrases, "the phrase-matching bug should be demonstrable"


@pytest.mark.parametrize("title", ["Senior Staff Architect", "Marketing Manager",
                                   "Warehouse Associate"])
def test_irrelevant_titles_still_excluded(title):
    config = {"job_categories": list(categories.all_categories())}
    titles = categories.title_keywords(config)
    assert not any(t in title.lower() for t in titles)


# ── the filter consumes the taxonomy ────────────────────────────────
def test_filter_uses_the_taxonomy():
    filter_jobs = pytest.importorskip("filter_jobs")
    keywords = filter_jobs.get_title_keywords({"job_categories": ["security"]})
    assert filter_jobs.is_relevant_title("Security Engineer", keywords)
    assert not filter_jobs.is_relevant_title("Data Engineer", keywords)


def test_filter_falls_back_when_the_taxonomy_is_unusable():
    filter_jobs = pytest.importorskip("filter_jobs")
    # An empty selection resolves to everything, never to nothing.
    assert filter_jobs.get_title_keywords({"job_categories": [], "job_subcategories": []})


def test_summary_reports_the_expansion():
    summary = categories.summary({"job_categories": ["data"], "job_subcategories": []})
    assert summary["selected_categories"] == ["data"]
    assert summary["subcategory_count"] > 1
    assert summary["search_keyword_count"] > 0
    assert summary["title_keyword_count"] > 0
