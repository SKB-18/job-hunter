"""A scoring verdict must not outlive the rules it was formed under.

rank_jobs selected `WHERE ai_score IS NULL`, so a job judged once was never
judged again: every later correction to the rules applied only to jobs not yet
seen. 562 postings stayed barred as senior_level after the floor rule was fixed,
and recovering them took a hand-written one-off script. Stamping each verdict
with the rules version makes the next ordinary run re-judge stale ones.
"""
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import ai_ranker as R


def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY, title TEXT, "
                 "ai_score REAL, ai_reason TEXT, run_date TEXT)")
    R.ensure_verdict_columns(conn)
    return conn


def _stale_query(conn):
    return conn.execute(
        "SELECT id FROM jobs WHERE ai_score IS NULL "
        "OR COALESCE(rules_version, 0) < ?", (R.RULES_VERSION,)).fetchall()


def test_verdict_from_an_older_ruleset_is_requeued():
    conn = _db()
    conn.execute("INSERT INTO jobs (id, title, ai_score, rules_version) "
                 "VALUES (1, 'SWE', 8.0, ?)", (R.RULES_VERSION - 1,))
    assert [r["id"] for r in _stale_query(conn)] == [1]


def test_verdict_under_current_rules_is_left_alone():
    conn = _db()
    conn.execute("INSERT INTO jobs (id, title, ai_score, rules_version) "
                 "VALUES (1, 'SWE', 8.0, ?)", (R.RULES_VERSION,))
    assert _stale_query(conn) == []


def test_unscored_job_is_still_picked_up():
    conn = _db()
    conn.execute("INSERT INTO jobs (id, title, ai_score) VALUES (1, 'SWE', NULL)")
    assert [r["id"] for r in _stale_query(conn)] == [1]


def _row(**over):
    base = {"ai_score": 8.0, "rules_version": R.RULES_VERSION - 1,
            "dismissed": 0, "disqualifiers": ""}
    base.update(over)
    return base


def test_board_job_under_older_rules_is_rejudged():
    # Its SCORE, not just its bar, came from the older prompt.
    assert R._needs_judging(_row()) is True


def test_dismissed_on_an_unaffected_bar_is_not_rejudged():
    # v2 restated the seniority floor. It says nothing new about clearances, so
    # re-judging one buys the same answer at the price of a scoring call.
    assert R._needs_judging(
        _row(dismissed=1, disqualifiers="security_clearance")) is False


def test_dismissed_on_an_affected_bar_is_rejudged():
    assert R._needs_judging(_row(dismissed=1, disqualifiers="senior_level")) is True


def test_dismissed_on_a_mixed_bar_is_rejudged():
    assert R._needs_judging(
        _row(dismissed=1, disqualifiers="security_clearance,senior_level")) is True


def test_sweep_dismissal_is_not_the_rankers_to_revisit():
    assert R._needs_judging(_row(dismissed=1, disqualifiers="")) is False


def test_unscored_job_is_always_judged():
    assert R._needs_judging(_row(ai_score=None, dismissed=1)) is True


def test_pre_versioning_rows_default_to_stale_not_current():
    # Defaulting the new column to RULES_VERSION would mark exactly the stale
    # verdicts this mechanism exists to catch as already up to date.
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY, title TEXT, "
                 "ai_score REAL, ai_reason TEXT, run_date TEXT)")
    conn.execute("INSERT INTO jobs (id, title, ai_score) VALUES (1, 'SWE', 8.0)")
    R.ensure_verdict_columns(conn)
    assert conn.execute("SELECT rules_version FROM jobs").fetchone()[0] == 0
    assert [r["id"] for r in _stale_query(conn)] == [1]
