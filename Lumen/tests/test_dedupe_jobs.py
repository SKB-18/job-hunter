"""One posting must reach the board once - and every real posting must reach it.

The bias is the same as the filter's: a duplicate is a visible annoyance, a
wrongly collapsed job is invisible and gone. So every over-collapse case here
guards a job that two different-looking rows genuinely represent.
"""
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src import dedupe_jobs as DJ


def _job(**kw):
    base = {"company": "Cisco", "title": "Software Engineer, Backend",
            "location": "San Jose, CA", "url": "https://x/1",
            "description": "Build backend services. " * 40, "source": "greenhouse"}
    base.update(kw)
    return base


# ── the description layer ───────────────────────────────────────────
class TestDescriptionKey:
    def test_the_same_body_relisted_under_a_new_title_is_one_job(self):
        """The Cisco case: two rows, same company and body, cosmetic title
        difference, both stored and colliding on a single resume slug."""
        a = _job(title="Software Engineer, Backend")
        b = _job(title="Backend Software Engineer (Hybrid)", url="https://x/2")
        assert DJ.make_description_key(a) == DJ.make_description_key(b)

    def test_the_same_body_in_two_cities_stays_two_jobs(self):
        """Big employers reuse one boilerplate body across genuinely different
        reqs. Hashing the body alone would silently delete a real opening."""
        a = _job(location="Seattle, WA")
        b = _job(location="Austin, TX", url="https://x/2")
        assert DJ.make_description_key(a) != DJ.make_description_key(b)

    def test_the_same_body_at_two_companies_stays_two_jobs(self):
        a = _job(company="Cisco")
        b = _job(company="Juniper", url="https://x/2")
        assert DJ.make_description_key(a) != DJ.make_description_key(b)

    @pytest.mark.parametrize("body", ["", "Apply now.", "Backend engineer. " * 5])
    def test_a_short_body_is_never_used_as_an_identity(self, body):
        """A truncated card is boilerplate by definition; keying on it would
        collapse every job a board returned without a full description."""
        assert DJ.make_description_key(_job(description=body)) is None

    def test_whitespace_and_punctuation_do_not_create_a_second_job(self):
        a = _job()
        b = _job(url="https://x/2",
                 description=_job()["description"].replace(" ", "  ").upper() + "!!")
        assert DJ.make_description_key(a) == DJ.make_description_key(b)


# ── the cross-run layer ─────────────────────────────────────────────
class TestCrossRunGuard:
    """A posting already stored must not come back under a new URL."""

    def _db(self, tmp_path, rows):
        db = tmp_path / "jobs.db"
        conn = sqlite3.connect(db)
        conn.execute("CREATE TABLE jobs (url TEXT UNIQUE, normalized_key TEXT)")
        conn.executemany("INSERT INTO jobs VALUES (?, ?)", rows)
        conn.commit()
        return conn

    def _survivors(self, conn, incoming):
        """The guard exactly as save_jobs applies it."""
        existing = {k: u for k, u in conn.execute(
            "SELECT normalized_key, url FROM jobs "
            "WHERE TRIM(COALESCE(normalized_key,'')) != ''")}
        out = []
        for job in incoming:
            key, url = job.get("normalized_key", ""), job["url"]
            if key and existing.get(key, url) != url:
                continue
            if key:
                existing[key] = url
            out.append(job)
        return out

    def test_a_relisted_job_under_a_new_url_is_not_stored_twice(self, tmp_path):
        conn = self._db(tmp_path, [("https://x/1", "cisco|software engineer|san jose ca")])
        incoming = [{"url": "https://x/2", "normalized_key": "cisco|software engineer|san jose ca"}]
        assert self._survivors(conn, incoming) == []

    def test_the_same_url_still_passes_through_to_be_refreshed(self, tmp_path):
        """Re-scraping an unchanged posting must reach the upsert, or its
        run_date and tier go stale and it drops off the board."""
        conn = self._db(tmp_path, [("https://x/1", "cisco|software engineer|san jose ca")])
        incoming = [{"url": "https://x/1", "normalized_key": "cisco|software engineer|san jose ca"}]
        assert len(self._survivors(conn, incoming)) == 1

    def test_a_genuinely_new_job_is_never_blocked(self, tmp_path):
        conn = self._db(tmp_path, [("https://x/1", "cisco|software engineer|san jose ca")])
        incoming = [{"url": "https://x/9", "normalized_key": "stripe|backend engineer|new york ny"}]
        assert len(self._survivors(conn, incoming)) == 1

    def test_a_job_with_no_key_is_never_blocked(self, tmp_path):
        """An empty key must not become a bucket that swallows every keyless job."""
        conn = self._db(tmp_path, [("https://x/1", "cisco|software engineer|san jose ca")])
        incoming = [{"url": "https://x/7", "normalized_key": ""},
                    {"url": "https://x/8", "normalized_key": ""}]
        assert len(self._survivors(conn, incoming)) == 2

    def test_two_new_copies_in_one_batch_collapse_to_one(self, tmp_path):
        conn = self._db(tmp_path, [])
        incoming = [{"url": "https://x/1", "normalized_key": "a|b|c"},
                    {"url": "https://x/2", "normalized_key": "a|b|c"}]
        assert len(self._survivors(conn, incoming)) == 1
