"""A rate limit is shared, so the wait for it has to be shared too.

The failure these cover: four workers hit one 429, each slept its own backoff,
woke on the same tick and hit it again, while the three not yet limited kept
firing throughout the first one's wait. Five attempts ran out inside a single
busy stretch and those jobs came back permanently unscored - several Google
roles among them.
"""
import os
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src import ai_ranker as AR


@pytest.fixture(autouse=True)
def _clear_gate():
    """The gate is process-wide, so it must not leak between tests."""
    AR._RESUME_AT = 0.0
    yield
    AR._RESUME_AT = 0.0


class TestRateLimitDetection:
    @pytest.mark.parametrize("message", [
        "Error code: 429 - too many requests",
        "Your requests to gpt-5.3-codex have exceeded rate limit.",
        "{'type': 'too_many_requests'}",
    ])
    def test_a_rate_limit_is_recognised(self, message):
        assert AR._is_rate_limit(Exception(message))

    @pytest.mark.parametrize("message", [
        "Error code: 500 - internal server error",
        "Connection reset by peer",
        "no JSON object in reply",
    ])
    def test_other_failures_are_not_treated_as_rate_limits(self, message):
        """These must retry fast, not open a shared 60-second gate."""
        assert not AR._is_rate_limit(Exception(message))


class TestRetryAfter:
    def test_a_retry_after_header_is_honoured(self):
        exc = Exception("429")
        exc.response = type("R", (), {"headers": {"retry-after": "12"}})()
        assert AR._retry_after(exc) == 12.0

    def test_the_header_is_read_off_the_exception_itself_too(self):
        exc = Exception("429")
        exc.headers = {"Retry-After": "7"}
        assert AR._retry_after(exc) == 7.0

    def test_a_spelled_out_delay_in_the_message_is_used(self):
        assert AR._retry_after(Exception("Please retry after 5 seconds")) == 5.0

    def test_no_advice_means_no_number(self):
        assert AR._retry_after(Exception("429 rate limited")) is None

    def test_a_junk_header_does_not_crash_the_ranker(self):
        exc = Exception("429")
        exc.headers = {"retry-after": "soon"}
        assert AR._retry_after(exc) is None


class TestSharedGate:
    def test_one_worker_hitting_a_limit_holds_back_all_of_them(self):
        """The whole point: the quota is per deployment, not per thread."""
        AR._hold_off(0.4)
        started = time.time()
        AR._wait_for_gate()
        assert time.time() - started >= 0.35

    def test_the_gate_is_open_when_nothing_is_limited(self):
        started = time.time()
        AR._wait_for_gate()
        assert time.time() - started < 0.2

    def test_the_longest_hold_wins_rather_than_the_latest(self):
        """A worker told to wait 10s must not have that shortened by another
        worker that only needs 1s - the account is still over quota."""
        AR._hold_off(30.0)
        AR._hold_off(0.1)
        with AR._RATE_GATE:
            assert AR._RESUME_AT - time.time() > 20

    def test_workers_do_not_all_resume_on_the_same_tick(self):
        """Without jitter they recreate the burst that caused the limit."""
        AR._hold_off(0.3)
        waits = []

        def worker():
            start = time.time()
            AR._wait_for_gate()
            waits.append(time.time() - start)

        threads = [threading.Thread(target=worker) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len(set(round(w, 2) for w in waits)) > 1, waits
