"""The batch must not claim more of the machine than the machine has.

Measured mid-batch with one interactive build running: 29 render subprocesses in
use on a 22-core box, CPU at 88%, and the interactive build crawling because the
cores it was allotted were already spoken for. Pausing the batch does not fix
that on its own - the pause stops NEW builds, while the twelve already running
keep rendering.
"""
import os

from lumen_bridge import config as cfg
from lumen_bridge import render_budget as rb


def test_batch_render_workers_fit_in_the_machine():
    cores = os.cpu_count() or 4
    # Every batch build takes at least the per-build floor, so this is the
    # minimum the batch commits - not a worst case.
    committed = cfg.BATCH_WORKERS * 2
    assert committed <= cores, (
        f"batch commits {committed} render subprocesses on {cores} cores"
    )


def test_headroom_is_left_for_an_interactive_build():
    cores = os.cpu_count() or 4
    headroom = cores - (cfg.BATCH_WORKERS * 2)
    assert headroom >= cfg.INTERACTIVE_RESERVE_CORES
    # And that headroom has to be worth something: below the floor of 2 an
    # interactive build's layout search serialises, which is the very cost the
    # floor exists to avoid.
    assert headroom >= 2


def test_per_build_floor_is_what_forces_the_reserve():
    # workers_per_build never returns below 2, so dividing cores by a large
    # build count does NOT keep the total within the machine - the floor wins.
    # This is why the width has to be capped rather than trusted to the divide.
    assert rb.workers_per_build(1000) == 2
