"""Render workers are a shared resource, so the budget is shared too.

The failure this fixes: generate_batch divided the render budget by setting a
module global, and the API server that serves "Generate Resume" runs in a
different process. While a 12-wide batch ran with 2 workers each (24 render
subprocesses), a single build started from the dashboard asked for the full
solo allowance of 11 more - 35 subprocesses on 22 CPUs. The batch slowed and
the single build, which someone was sitting and waiting for, appeared to hang.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

import pytest

from lumen_bridge import render_budget as rb

# Grabbed before any fixture can stub it out, so the liveness tests below run
# against the real probe rather than the stand-in the sharing tests need.
_REAL_PID_ALIVE = rb._pid_alive

DEAD_PIDS: set[str] = set()


@pytest.fixture(autouse=True)
def claims_file(tmp_path, monkeypatch):
    """Never touch the real claims file; it coordinates live builds.

    Liveness is stubbed for the sharing tests, which invent pids that do not
    belong to any process. They are about how a budget is DIVIDED; the real
    probe is exercised against real processes in TestLiveness below.
    """
    monkeypatch.setattr(rb, "CLAIMS", tmp_path / "claims.json")
    DEAD_PIDS.clear()
    monkeypatch.setattr(rb, "_pid_alive", lambda pid: str(pid) not in DEAD_PIDS)
    yield tmp_path / "claims.json"
    DEAD_PIDS.clear()


def _foreign(path, pid: str, builds: int, age_s: float = 0.0, alive: bool = True):
    """A claim belonging to some other process."""
    data = {}
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
    data[pid] = {"builds": builds, "ts": time.time() - age_s}
    path.write_text(json.dumps(data), encoding="utf-8")
    (DEAD_PIDS.discard if alive else DEAD_PIDS.add)(str(pid))


class TestSharing:
    def test_a_lone_build_gets_a_generous_budget(self):
        assert rb.workers_per_build(1) >= 2

    def test_a_batch_elsewhere_shrinks_a_solo_build(self, claims_file):
        """The exact bug: a solo build must notice the batch in another process."""
        alone = rb.workers_per_build(1)
        _foreign(claims_file, "99999", builds=12)
        shared = rb.workers_per_build(1)
        assert shared < alone
        assert shared >= 2

    def test_the_budget_never_drops_below_two(self, claims_file):
        """One worker serialises the layout search, costing more than the
        contention it avoids."""
        for pid in range(50):
            _foreign(claims_file, f"pid{pid}", builds=8)
        assert rb.workers_per_build(1) == 2

    def test_this_process_does_not_count_itself_twice(self, claims_file):
        """A stale claim from an earlier run in THIS pid must not halve the
        budget of the run replacing it."""
        rb.heartbeat(4)
        with_own = rb.workers_per_build(4)
        claims_file.unlink()
        without = rb.workers_per_build(4)
        assert with_own == without


class TestLifecycle:
    def test_a_claim_is_released_even_when_the_build_raises(self, claims_file):
        with pytest.raises(RuntimeError):
            with rb.claim(6):
                raise RuntimeError("build blew up")
        assert str(os.getpid()) not in json.loads(claims_file.read_text(encoding="utf-8"))

    def test_an_abandoned_claim_stops_counting(self, claims_file):
        """A crashed process must not throttle every future build forever."""
        _foreign(claims_file, "12345", builds=12, age_s=rb.STALE_AFTER_S + 60)
        assert rb.total_builds() == 1

    def test_a_live_claim_still_counts(self, claims_file):
        _foreign(claims_file, "12345", builds=7, age_s=5)
        assert rb.total_builds() == 7

    def test_a_heartbeat_keeps_a_long_batch_alive(self, claims_file):
        _foreign(claims_file, str(os.getpid()), builds=12,
                 age_s=rb.STALE_AFTER_S + 60)
        assert rb.total_builds() == 1, "stale to begin with"
        rb.heartbeat(12)
        assert rb.total_builds() == 12


class TestInteractivePriority:
    """A batch is work nobody is watching; a dashboard build has a person
    waiting. Sharing the machine evenly makes the batch slightly faster and the
    person wait many minutes, so the batch stands aside instead."""

    def test_an_interactive_claim_is_visible_to_other_processes(self, claims_file):
        assert not rb.interactive_waiting()
        with rb.claim(1, interactive=True):
            assert rb.interactive_waiting()
        assert not rb.interactive_waiting()

    def test_a_batch_claim_does_not_look_interactive(self, claims_file):
        with rb.claim(12):
            assert not rb.interactive_waiting()

    def test_an_interactive_build_is_not_throttled_by_the_batch(self, claims_file):
        """It is jumping the queue; dividing by the batch's claim would hand
        back the very slowness this exists to remove."""
        _foreign(claims_file, "99999", builds=12)
        with rb.claim(1, interactive=True) as workers:
            assert workers > rb.workers_per_build(1)

    def test_a_batch_worker_waits_while_someone_is_waiting(self, claims_file):
        _foreign(claims_file, "99999", builds=1)
        data = json.loads(claims_file.read_text(encoding="utf-8"))
        data["99999"]["interactive"] = True
        claims_file.write_text(json.dumps(data), encoding="utf-8")

        slept = []
        # Clears the interactive flag after two sleeps, standing in for the
        # interactive build finishing.
        def fake_sleep(seconds):
            slept.append(seconds)
            if len(slept) == 2:
                claims_file.write_text("{}", encoding="utf-8")

        waited = rb.yield_to_interactive(sleep=fake_sleep)
        assert waited == 4.0 and len(slept) == 2

    def test_waiting_gives_up_rather_than_stalling_all_night(self, claims_file):
        """A claim leaked by a crashed server must not stop the batch forever."""
        _foreign(claims_file, "99999", builds=1)
        data = json.loads(claims_file.read_text(encoding="utf-8"))
        data["99999"]["interactive"] = True
        claims_file.write_text(json.dumps(data), encoding="utf-8")

        waited = rb.yield_to_interactive(sleep=lambda s: None)
        assert waited == rb.YIELD_TIMEOUT_S

    def test_nobody_waiting_means_no_delay(self, claims_file):
        assert rb.yield_to_interactive(sleep=lambda s: None) == 0.0


class TestLiveness:
    """A killed batch must stop claiming CPUs the moment it dies.

    The timestamp alone was not enough. taskkill skips the release, so the claim
    sat in the file for the full STALE_AFTER_S saying it was running 12 builds -
    and every process starting in that window halved its render budget to make
    room for a process that no longer existed. Restarting a batch is exactly
    when that happens, so the penalty landed on the runs that needed the CPUs
    most: a fresh 12-wide batch was measured getting 2 render workers per build
    where it should have had 4.

    These tests use the REAL probe against REAL processes; the fixture's stub is
    bypassed by calling rb._pid_alive through the module it was patched on only
    where liveness is incidental.
    """

    @staticmethod
    def _probe():
        """The genuine implementation, captured before the autouse stub."""
        return _REAL_PID_ALIVE

    def test_this_very_process_is_alive(self):
        assert self._probe()(os.getpid())

    def test_a_process_that_has_exited_is_dead(self):
        """Started and reaped for real - not a pid picked out of the air."""
        proc = subprocess.Popen([sys.executable, "-c", "pass"])
        proc.wait()
        assert not self._probe()(proc.pid)

    def test_a_running_process_is_alive(self):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            assert self._probe()(proc.pid)
        finally:
            proc.kill()
            proc.wait()

    def test_probing_never_kills_what_it_probes(self):
        """os.kill(pid, 0) TERMINATES the target on Windows. Using it here would
        make the liveness check kill the batch it was asked about."""
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            for _ in range(5):
                self._probe()(proc.pid)
            assert proc.poll() is None, "the probe killed the process it examined"
        finally:
            proc.kill()
            proc.wait()

    def test_a_nonsense_pid_is_dead_not_an_exception(self):
        assert not self._probe()(-1)
        assert not self._probe()(0)

    def test_a_killed_batch_stops_throttling_immediately(self, claims_file):
        """The whole point: a fresh batch gets its full budget straight away,
        not fifteen minutes later."""
        _foreign(claims_file, "5144", builds=12, age_s=5, alive=False)
        assert rb.total_builds() == 1
        starved = rb.workers_per_build(12)

        _foreign(claims_file, "5144", builds=12, age_s=5, alive=True)
        assert rb.workers_per_build(12) <= starved

    def test_a_live_claim_is_still_honoured_however_recent(self, claims_file):
        """Liveness must not become an excuse to ignore real neighbours."""
        _foreign(claims_file, "5144", builds=12, age_s=5, alive=True)
        assert rb.total_builds() == 12


class TestRobustness:
    def test_a_corrupt_claims_file_is_ignored_not_fatal(self, claims_file):
        claims_file.write_text("{not json", encoding="utf-8")
        assert rb.total_builds() == 1
        assert rb.workers_per_build(1) >= 2

    def test_a_missing_claims_file_is_fine(self, claims_file):
        if claims_file.exists():
            claims_file.unlink()
        assert rb.workers_per_build(1) >= 2

    def test_claim_yields_a_usable_budget(self):
        with rb.claim(12) as workers:
            assert isinstance(workers, int) and workers >= 2
