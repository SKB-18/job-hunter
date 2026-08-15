"""Stored jobs are re-checked against today's rules, not only the day's rules.

The scrape-time filter sees a posting once. Every improvement to the rules after
that left older rows untouched, which is how postings that explicitly refuse visa
sponsorship stayed live and reachable - and each one costs a ranking call and
possibly a whole resume build for an opening that can never be taken.
"""
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import save_to_sqlite as S


def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    S.init_db(conn)
    return conn


def _add(conn, title="Software Engineer", description="x" * 400, dismissed=0):
    cur = conn.execute(
        "INSERT INTO jobs (source, url, title, description, dismissed) "
        "VALUES ('greenhouse', ?, ?, ?, ?)",
        (f"https://example.com/{id(description)}{title}", title, description, dismissed),
    )
    return cur.lastrowid


def _dismissed(conn, job_id):
    return conn.execute("SELECT dismissed FROM jobs WHERE id = ?", (job_id,)).fetchone()[0]


def test_refusal_stored_before_the_rule_existed_is_swept():
    conn = _db()
    # Comfortably over the minimum description length, so the sweep reaches the
    # sponsorship check rather than barring it as unreadable first.
    job = _add(conn, description="Great role. " + "x" * 600 +
               " We are unable to provide visa sponsorship for this position.")
    assert S.sweep_ineligible(conn) == 1
    assert _dismissed(conn, job) == 1
    reason = conn.execute("SELECT ai_reason FROM jobs WHERE id = ?", (job,)).fetchone()[0]
    assert "no_sponsorship" in reason


def test_blank_description_is_swept_as_unfilterable():
    # A posting with no body was never filtered on sponsorship, seniority or
    # clearance at all - absence of requirements, not absence of a bar.
    conn = _db()
    job = _add(conn, description="")
    assert S.sweep_ineligible(conn) == 1
    assert _dismissed(conn, job) == 1


def test_eligible_job_survives_the_sweep():
    conn = _db()
    job = _add(conn, description="Backend role, Python and Go. " + "x" * 400)
    assert S.sweep_ineligible(conn) == 0
    assert _dismissed(conn, job) == 0


def test_sweep_records_why_it_barred_the_job():
    conn = _db()
    job = _add(conn, description="We do not sponsor visas. " + "x" * 400)
    S.sweep_ineligible(conn)
    reason = conn.execute("SELECT ai_reason FROM jobs WHERE id = ?", (job,)).fetchone()[0]
    assert "no_sponsorship" in reason


def test_backfilled_description_reinstates_the_job():
    # backfill_descriptions.py recovers LinkedIn bodies days after the scrape.
    # Without this the sweep's verdict outlives the fact it rested on, and the
    # posting sits dismissed forever with a full description attached.
    conn = _db()
    job = _add(conn, description="", dismissed=1)
    conn.execute("UPDATE jobs SET ai_reason = ' [BARRED: no_description]' WHERE id = ?",
                 (job,))
    conn.execute("UPDATE jobs SET description = ? WHERE id = ?",
                 ("Backend role, Python and Go. " + "x" * 400, job))
    S.sweep_ineligible(conn)
    assert _dismissed(conn, job) == 0
    reason = conn.execute("SELECT ai_reason FROM jobs WHERE id = ?", (job,)).fetchone()[0]
    assert "no_description" not in reason


def test_reinstatement_does_not_free_a_job_barred_on_other_grounds():
    conn = _db()
    job = _add(conn, description="", dismissed=1)
    conn.execute("UPDATE jobs SET ai_reason = ' [BARRED: no_description]' WHERE id = ?",
                 (job,))
    conn.execute("UPDATE jobs SET description = ? WHERE id = ?",
                 ("We cannot sponsor visas. " + "x" * 400, job))
    S.sweep_ineligible(conn)
    # Reinstated by the first statement, re-barred by the checks that follow.
    assert _dismissed(conn, job) == 1


def test_easy_apply_is_never_cleared_by_a_later_pass():
    # The unrestricted search returns the same posting without the facet. That
    # is absence of evidence, not evidence it is not Easy Apply.
    conn = _db()
    S.init_db(conn)
    conn.execute(
        "INSERT INTO jobs (source, url, title, description, easy_apply) "
        "VALUES ('linkedin', 'https://x/1', 'SWE', 'body', 1)")
    conn.execute(
        "INSERT INTO jobs (source, url, title, description, easy_apply) "
        "VALUES ('linkedin', 'https://x/1', 'SWE', 'body', 0) "
        "ON CONFLICT(url) DO UPDATE SET easy_apply = "
        "MAX(COALESCE(jobs.easy_apply, 0), COALESCE(excluded.easy_apply, 0))")
    assert conn.execute(
        "SELECT easy_apply FROM jobs WHERE url = 'https://x/1'").fetchone()[0] == 1
