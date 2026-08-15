"""The dashboard can hold the backlog off while someone works on a resume.

The batch and a hand-driven build share one Azure deployment quota. The batch
runs twelve builds at a time; a single interactive build is six to eight
SEQUENTIAL model calls, so it has no concurrency to hide behind and pays the
queueing cost of every batch call ahead of it - measured at five to ten minutes
against one to two with the quota free.
"""
import json
import time

import pytest

from lumen_bridge import render_budget as rb


@pytest.fixture(autouse=True)
def clean_claims(tmp_path, monkeypatch):
    monkeypatch.setattr(rb, "CLAIMS", tmp_path / "claims.json")
    yield


def test_hold_makes_the_batch_yield():
    assert rb.interactive_waiting() is False
    rb.hold_interactive(60, "generate page")
    assert rb.interactive_waiting() is True
    assert rb.interactive_hold_status()["holding"] is True


def test_hold_expires_on_its_own():
    # A closed tab or a crashed browser must never pause the backlog for the
    # rest of the night, so the hold dies unless the page keeps refreshing it.
    # A hold is floored at one second - a zero or negative one would be a
    # no-op rather than a pause - so this waits that second out.
    rb.hold_interactive(1, "abandoned tab")
    assert rb.interactive_waiting() is True
    time.sleep(1.1)
    assert rb.interactive_waiting() is False
    assert rb.interactive_hold_status()["holding"] is False


def test_release_ends_the_hold_immediately():
    rb.hold_interactive(600)
    rb.release_interactive()
    assert rb.interactive_waiting() is False


def test_refreshing_extends_rather_than_stacking():
    rb.hold_interactive(5)
    first = json.loads(rb.CLAIMS.read_text(encoding="utf-8"))[rb.UI_HOLD_KEY]["until"]
    rb.hold_interactive(600)
    data = json.loads(rb.CLAIMS.read_text(encoding="utf-8"))
    assert data[rb.UI_HOLD_KEY]["until"] > first
    assert len([k for k in data if k == rb.UI_HOLD_KEY]) == 1


def test_hold_claims_no_build_slot():
    # It asks the batch for quiet; it is not itself a build, and counting it as
    # one would shrink every other build's render allowance for nothing.
    rb.hold_interactive(60)
    entry = json.loads(rb.CLAIMS.read_text(encoding="utf-8"))[rb.UI_HOLD_KEY]
    assert entry["builds"] == 0


def test_yield_returns_once_the_hold_expires():
    rb.hold_interactive(0.2)
    slept = []
    waited = rb.yield_to_interactive(sleep=lambda s: (slept.append(s),
                                                      time.sleep(0.25)))
    assert waited > 0
    assert rb.interactive_waiting() is False


def test_yield_timeout_covers_a_real_interactive_build():
    # Was 240s on an estimate of a two-minute build. Measured against a running
    # backlog it is five to ten minutes, so the batch went back to work three
    # quarters of the way through the build it was standing aside for.
    assert rb.YIELD_TIMEOUT_S >= 600
