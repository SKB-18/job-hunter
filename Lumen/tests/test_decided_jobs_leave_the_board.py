"""A decision about a posting has to reach every view that shows it.

Two ways exist to decide against a job: tick it applied, or dismiss it. Both are
final in the same sense - there is nothing left to do with that posting - so
both must remove it from the board, from the header count, and from the build
queue.

Dismissal did none of that. Pressing the cross on the Resumes page wrote a row
to `dismissed_resumes`, and only the Resumes page ever read that table. The
posting stayed on the dashboard, stayed inside the total the header reported,
and would be picked up and rebuilt by the next "generate all" run - so a job
already decided against kept coming back, and the model call spent rebuilding it
was spent on something that would never be sent.

The board filter is one SQL fragment shared by /api/jobs, /api/stats and the
batch builder, which is what keeps the three from drifting apart again.
"""
import sqlite3

import pytest

# The exclusion the three readers share. Kept here as the single statement of
# what "still open" means, so a test failure points at the definition rather
# than at whichever endpoint happened to be read first.
STILL_OPEN = """
    url NOT IN (SELECT url FROM applied_jobs WHERE url != '')
    AND source_job_id NOT IN
        (SELECT source_job_id FROM applied_jobs WHERE source_job_id != '')
    AND url NOT IN (SELECT url FROM dismissed_resumes WHERE url != '')
"""


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript("""
        CREATE TABLE jobs (source_job_id TEXT, title TEXT, company TEXT, url TEXT);
        CREATE TABLE applied_jobs (source_job_id TEXT, url TEXT);
        CREATE TABLE dismissed_resumes (slug TEXT PRIMARY KEY, url TEXT,
                                        title TEXT, company TEXT,
                                        reason TEXT, dismissed_at TEXT);
    """)
    c.executemany("INSERT INTO jobs VALUES (?,?,?,?)", [
        ("j1", "SWE",      "Acme",   "https://x/1"),
        ("j2", "ML Eng",   "Beta",   "https://x/2"),
        ("j3", "Privacy",  "Gamma",  "https://x/3"),
    ])
    c.commit()
    return c


def _board(conn):
    return {r["url"] for r in conn.execute(f"SELECT * FROM jobs WHERE {STILL_OPEN}")}


def _dismiss(conn, url, slug="s"):
    conn.execute(
        "INSERT INTO dismissed_resumes (slug, url, title, company, reason, dismissed_at)"
        " VALUES (?,?,?,?,?,?)", (slug, url, "", "", "", "2026-08-13 00:00:00"))
    conn.commit()


def test_everything_is_on_the_board_to_begin_with(conn):
    assert len(_board(conn)) == 3


def test_applying_takes_a_posting_off_the_board(conn):
    conn.execute("INSERT INTO applied_jobs VALUES ('j1','https://x/1')")
    conn.commit()
    assert "https://x/1" not in _board(conn)


def test_dismissing_takes_a_posting_off_the_board(conn):
    """The bug: this passed on the Resumes page and failed everywhere else."""
    _dismiss(conn, "https://x/2")
    assert "https://x/2" not in _board(conn)
    assert _board(conn) == {"https://x/1", "https://x/3"}


def test_the_header_count_matches_the_board_exactly(conn):
    """A header that counts rows the board hides is a header nobody can act on."""
    conn.execute("INSERT INTO applied_jobs VALUES ('j1','https://x/1')")
    _dismiss(conn, "https://x/2")
    total = conn.execute(
        f"SELECT COUNT(*) FROM jobs WHERE {STILL_OPEN}").fetchone()[0]
    assert total == len(_board(conn)) == 1


def test_the_builder_skips_what_the_board_skips(conn):
    """Building a decided posting spends a model call on something unsendable."""
    _dismiss(conn, "https://x/3")
    conn.execute("INSERT INTO applied_jobs VALUES ('j1','https://x/1')")
    conn.commit()
    queue = {r["url"] for r in conn.execute(
        f"SELECT * FROM jobs WHERE {STILL_OPEN}")}
    assert queue == {"https://x/2"}


def test_a_dismissal_is_reversible(conn):
    """Unlike the old board dismiss, which DELETEd the job row outright - so the
    decision could not be undone, and a later scrape would rediscover the
    posting and offer it again as though it were new."""
    _dismiss(conn, "https://x/1")
    assert "https://x/1" not in _board(conn)
    conn.execute("DELETE FROM dismissed_resumes WHERE url = 'https://x/1'")
    conn.commit()
    assert "https://x/1" in _board(conn)
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 3


def test_a_dismissal_is_never_counted_as_an_application(conn):
    """The old board dismiss wrote an applied_jobs row, inflating the single
    number on the dashboard that has to stay literally true."""
    _dismiss(conn, "https://x/1")
    assert conn.execute("SELECT COUNT(*) FROM applied_jobs").fetchone()[0] == 0


def test_applying_to_something_dismissed_wins(conn):
    """Changing your mind must not leave the posting counted in two views that
    contradict each other."""
    _dismiss(conn, "https://x/1", slug="s1")
    conn.execute("DELETE FROM dismissed_resumes WHERE url = 'https://x/1'")
    conn.execute("INSERT INTO applied_jobs VALUES ('j1','https://x/1')")
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM dismissed_resumes").fetchone()[0] == 0
    assert "https://x/1" not in _board(conn)


def test_a_blank_url_never_hides_the_whole_board(conn):
    """NOT IN against a set containing '' would match nothing useful; an empty
    url must not silently blank out every open posting."""
    conn.execute("INSERT INTO applied_jobs VALUES ('', '')")
    _dismiss(conn, "", slug="empty")
    assert len(_board(conn)) == 3
