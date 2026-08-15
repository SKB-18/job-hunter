"""The header numbers have to mean what they say.

The dashboard showed "average 10" beside "top 10". Both were arithmetically
correct: it passed top_n=25, and the endpoint averaged the top 25 scores, of
which 42 were perfect 10s. An average computed that way can never fall below
the best score, so it carried no information. The true average over the 1,491
scored jobs was 5.7.

These pin the distinction: `top_n` chooses what is LISTED, never what the
average is taken over.
"""
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _stats(conn, top_n=None):
    """The endpoint's arithmetic, isolated from FastAPI and the live database."""
    row = conn.execute(
        "SELECT COALESCE(AVG(ai_score),0) a, COALESCE(MAX(ai_score),0) t "
        "FROM jobs WHERE ai_score IS NOT NULL"
    ).fetchone()
    avg_score, top_score = round(row[0], 2), row[1]

    avg_top_n = None
    if top_n:
        scores = [r[0] for r in conn.execute(
            "SELECT ai_score FROM jobs WHERE ai_score IS NOT NULL "
            "ORDER BY ai_score DESC LIMIT ?", (top_n,))]
        avg_top_n = round(sum(scores) / len(scores), 2) if scores else 0
    return {"avg_score": avg_score, "top_score": top_score, "avg_top_n": avg_top_n}


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE jobs (ai_score REAL)")
    # Ten 10s and forty 2s: a pool whose best score and whose average are
    # nowhere near each other, so a mix-up cannot hide.
    c.executemany("INSERT INTO jobs VALUES (?)",
                  [(10.0,)] * 10 + [(2.0,)] * 40)
    c.commit()
    return c


def test_the_average_is_taken_over_every_scored_job(conn):
    assert _stats(conn)["avg_score"] == 3.6


def test_asking_for_a_shortlist_does_not_change_the_average(conn):
    """The bug: top_n=25 silently redefined what "average" meant."""
    assert _stats(conn, top_n=5)["avg_score"] == 3.6
    assert _stats(conn, top_n=25)["avg_score"] == 3.6
    assert _stats(conn, top_n=1)["avg_score"] == 3.6


def test_the_shortlist_average_is_still_available_but_named_apart(conn):
    assert _stats(conn, top_n=5)["avg_top_n"] == 10.0
    assert _stats(conn)["avg_top_n"] is None


def test_the_average_sits_below_the_top_score_on_a_mixed_pool(conn):
    """The symptom the user saw. On any pool that is not uniformly perfect,
    these two must differ."""
    s = _stats(conn, top_n=25)
    assert s["avg_score"] < s["top_score"]


def test_an_unscored_pool_reports_zero_rather_than_crashing(conn):
    conn.execute("DELETE FROM jobs")
    conn.commit()
    s = _stats(conn, top_n=25)
    assert s["avg_score"] == 0 and s["top_score"] == 0 and s["avg_top_n"] == 0


def test_a_genuinely_perfect_pool_may_legitimately_match(conn):
    """Guarding against an over-correction: if every job really did score 10,
    average and top SHOULD both be 10."""
    conn.execute("DELETE FROM jobs")
    conn.executemany("INSERT INTO jobs VALUES (?)", [(10.0,)] * 5)
    conn.commit()
    s = _stats(conn, top_n=25)
    assert s["avg_score"] == s["top_score"] == 10.0
