"""An interactive build takes back the cores the batch gives up as it drains.

The allowance used to be claimed once, at the start. A build that began while
the batch was busy got the four or five cores free at that instant and kept them
for its whole five to ten minutes - including the stretch after the batch had
finished its in-flight resumes and eighteen cores were sitting idle.
"""
import os

from lumen_bridge import render_budget as rb


def test_allowance_grows_when_the_batch_drains(tmp_path, monkeypatch):
    monkeypatch.setattr(rb, "CLAIMS", tmp_path / "claims.json")
    cores = os.cpu_count() or 4

    # A busy batch: nine builds, two render workers each, in ANOTHER process -
    # subprocesses_in_use deliberately ignores the caller's own claim, so a
    # batch written under this pid would be invisible and the test would pass
    # for the wrong reason.
    monkeypatch.setattr(rb, "_pid_alive", lambda pid: True)
    rb._write({"99999": {"builds": 9, "workers": 2, "interactive": False,
                         "ts": 1e12}})
    busy = rb.interactive_workers()

    # The batch finishes and drops its claim.
    rb._write({})
    drained = rb.interactive_workers()

    assert drained > busy, (
        f"an interactive build should gain workers when the batch drains "
        f"({busy} -> {drained})"
    )
    assert drained <= cores


def test_allowance_never_drops_below_the_floor(tmp_path, monkeypatch):
    # One worker serialises the layout search, which costs far more than the
    # contention it avoids - so even a saturated machine keeps the floor.
    monkeypatch.setattr(rb, "CLAIMS", tmp_path / "claims.json")
    monkeypatch.setattr(rb, "_pid_alive", lambda pid: True)
    rb._write({"99999": {"builds": 64, "workers": 2, "interactive": False,
                         "ts": 1e12}})
    assert rb.interactive_workers() >= 2
