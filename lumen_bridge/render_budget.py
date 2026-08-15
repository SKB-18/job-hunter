"""How many render workers a build may use, counted across ALL processes.

generate_batch divides the render budget by the batch width, but it does that by
setting a module global - and the API server that serves "Generate Resume" is a
DIFFERENT PROCESS. It cannot see that global, so while a 12-wide batch was
running with 2 render workers each (24 subprocesses), a single build started
from the dashboard asked for the full solo allowance of 11 more. Thirty-five
render subprocesses on 22 CPUs: the batch slowed down and the single build,
competing 11-against-24, appeared to hang.

So the claim is written somewhere both processes can read. Each process
registers how many concurrent builds it is running; the per-build allowance is
the core count divided by the total across every process.

Deliberately not a lock: two processes racing here mis-size a budget for a few
seconds, which is a small and self-correcting cost, whereas a lock that outlives
a crashed build would stall every future build until someone noticed.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from . import config as cfg

CLAIMS = Path(getattr(cfg, "WORKSPACE", Path(__file__).resolve().parent.parent)) / ".render_claims.json"

# A claim older than this is treated as abandoned. This is the backstop, not the
# main defence: a batch only heartbeats as each build finishes, so a legitimately
# slow build must not be pruned out from under itself.
STALE_AFTER_S = 900


def _pid_alive(pid: int) -> bool:
    """Is this process still running?

    os.kill(pid, 0) is the usual probe and must never be used here: on Windows
    it TERMINATES the target rather than signalling it, so the liveness check
    would kill the batch it was asked about. The Windows path opens the process
    with SYNCHRONIZE only - enough to ask whether it has exited, not enough to
    affect it - and everywhere else falls back to the harmless POSIX signal 0.

    Unknown means alive. A claim that cannot be resolved is left to expire on
    the timestamp: over-counting builds costs a slightly small render budget,
    while under-counting oversubscribes every CPU on the machine.
    """
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        SYNCHRONIZE, WAIT_TIMEOUT = 0x00100000, 0x00000102
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(SYNCHRONIZE, False, pid)
        if not handle:
            return False                      # gone, or not ours to see
        try:
            # A dead-but-unreaped process signals immediately; a live one times
            # out at once because the wait is zero-length.
            return kernel32.WaitForSingleObject(
                wintypes.HANDLE(handle), 0) == WAIT_TIMEOUT
        finally:
            kernel32.CloseHandle(wintypes.HANDLE(handle))
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return True                           # exists, just not ours


def _read() -> dict:
    """Live claims only.

    The timestamp alone was not enough. A batch killed with taskkill never runs
    its release, so its claim sat in the file for the full STALE_AFTER_S with a
    frozen timestamp - and because the claim said 12 builds, every process that
    started in that window halved its own render budget to make room for a
    process that no longer existed. Restarting a batch is exactly when that
    happens, so the penalty landed on precisely the runs that needed the CPUs.
    """
    try:
        data = json.loads(CLAIMS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    now = time.time()
    live = {}
    for key, val in data.items():
        if not isinstance(val, dict):
            continue
        if now - float(val.get("ts", 0)) >= STALE_AFTER_S:
            continue
        try:
            if not _pid_alive(int(key)):
                continue
        except (TypeError, ValueError):
            pass                              # unparseable key: let it expire
        live[key] = val
    return live


def _write(data: dict) -> None:
    try:
        CLAIMS.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(CLAIMS.parent), suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, CLAIMS)      # atomic, so a reader never sees half a file
    except OSError:
        pass                          # budgeting is an optimisation, never fatal


def total_builds() -> int:
    """Concurrent builds registered by every process, including this one."""
    return max(1, sum(int(v.get("builds", 1)) for v in _read().values()))


#: Key for the hold the dashboard takes while someone is working on a resume.
#: Not a PID: the API server outlives any one build, so a claim keyed on its
#: process would pause the backlog for the life of the server.
UI_HOLD_KEY = "ui-hold"


def hold_interactive(seconds: float, reason: str = "generate page") -> float:
    """Pause new batch builds for `seconds`, refreshably.

    A build claims `interactive` for as long as IT runs, which covers the build
    and nothing else. The wait that actually matters to a person is longer than
    that: they read the PDF, write a recruiter assessment and revise, and every
    model call in that stretch queues behind whatever the batch has started
    since. This lets the page hold the batch off across the whole session.

    Expiry, not an explicit release, is what makes it safe: a closed tab or a
    crashed browser can never leave the backlog paused, because the hold dies on
    its own unless the page keeps refreshing it.
    """
    data = _read()
    data[UI_HOLD_KEY] = {
        "builds": 0,                 # holds no build slot; it only asks for quiet
        "interactive": True,
        "ts": time.time(),
        "until": time.time() + max(1.0, float(seconds)),
        "reason": reason,
    }
    _write(data)
    return data[UI_HOLD_KEY]["until"]


def release_interactive() -> None:
    """Drop the dashboard's hold immediately."""
    data = _read()
    if data.pop(UI_HOLD_KEY, None) is not None:
        _write(data)


def interactive_hold_status() -> dict:
    """`{holding, seconds_left, reason}` for the UI to show and the batch to obey."""
    entry = _read().get(UI_HOLD_KEY)
    if not entry:
        return {"holding": False, "seconds_left": 0, "reason": ""}
    left = float(entry.get("until", 0)) - time.time()
    if left <= 0:
        return {"holding": False, "seconds_left": 0, "reason": ""}
    return {"holding": True, "seconds_left": round(left),
            "reason": str(entry.get("reason", ""))}


def interactive_waiting() -> bool:
    """Is someone sitting in front of the dashboard waiting for a build?

    A batch is work nobody is watching; a build started from "Generate Resume"
    has a person waiting on it. Sharing the machine evenly between them is the
    wrong call - it makes the batch a little faster and the person wait many
    minutes. The batch yields instead.
    """
    for key, val in _read().items():
        if not val.get("interactive"):
            continue
        # An expiring hold counts only until it expires. Every other claim is
        # pruned by liveness in _read(), which cannot work for the UI hold -
        # the server process stays alive between builds.
        if key == UI_HOLD_KEY and float(val.get("until", 0)) <= time.time():
            continue
        return True
    return False


def workers_per_build(builds_here: int = 1) -> int:
    """Render workers this process should give each of its builds.

    Never below 2: one worker serialises the layout search, which costs far more
    than the contention it avoids.
    """
    data = _read()
    data.pop(str(os.getpid()), None)
    others = sum(int(v.get("builds", 1)) for v in data.values())
    total = max(1, others + max(1, builds_here))
    return max(2, (os.cpu_count() or 4) // total)


def heartbeat(builds: int, interactive: bool = False,
              workers: int | None = None) -> None:
    """Refresh this process's claim so it is not pruned mid-run.

    `workers` is the per-build render allowance this process actually took. It
    is recorded because the number cannot be re-derived later: it depends on how
    many builds were claimed across all processes at the moment of the claim, and
    that changes. Without it, another process can only guess how much of the
    machine is really in use.
    """
    data = _read()
    entry = {"builds": int(builds), "ts": time.time(),
             "interactive": bool(interactive)}
    if workers is not None:
        entry["workers"] = int(workers)
    data[str(os.getpid())] = entry
    _write(data)


def subprocesses_in_use(exclude_pid: int | None = None) -> int:
    """Render subprocesses other live processes are currently running.

    builds x per-build workers, summed. Falls back to the floor of 2 for a claim
    written before `workers` was recorded, which under-counts rather than over-
    counts - the conservative direction, since over-counting would starve a new
    build down to the minimum for no reason.
    """
    skip = str(exclude_pid if exclude_pid is not None else os.getpid())
    total = 0
    for pid, entry in _read().items():
        if pid == skip:
            continue
        total += int(entry.get("builds", 1)) * int(entry.get("workers", 2))
    return total


def interactive_workers() -> int:
    """Render workers for a build a person is waiting on.

    This used to be a flat `cpu // 2` on the stated assumption that "the batch
    is standing aside for it". THAT ASSUMPTION IS FALSE while builds are already
    in flight: a batch worker only yields BETWEEN jobs, so a 12-wide batch keeps
    its 24 subprocesses running and the interactive build added 11 more - 35 on
    22 cores, which is the oversubscription this module exists to prevent, and
    exactly why an interactive build felt slow while a batch ran.

    Sized against what is genuinely free instead, so the interactive build still
    gets the largest share available without pushing the machine past its cores.

    A FLOOR OF cpu//4 IS RESERVED even when that means the machine is slightly
    oversubscribed. A person is waiting on this build, and sizing it purely to
    what is free hands it 2 workers while a 12-wide batch holds 24 - correct
    arithmetic, wrong priority: the batch has no deadline and the person does.
    The floor costs the batch a little throughput and buys the interactive build
    several times its layout speed.
    """
    cpu = os.cpu_count() or 4
    free = cpu - subprocesses_in_use()
    floor = max(2, cpu // 4)
    return max(floor, min(cpu // 2, free))


# How long a batch worker will hold off for an interactive build before starting
# its next job anyway.
#
# Was 240s, on the estimate that an interactive build takes about two minutes
# with the machine to itself. Measured against a running backlog it is five to
# TEN minutes - the batch's twelve concurrent builds saturate the Azure quota, a
# single build is six to eight sequential model calls, and each of those calls
# now queues. So the batch went back to work three quarters of the way through
# the very build it was standing aside for, and the person at the screen spent
# the rest of it competing again.
#
# Sized to cover a full interactive build plus the assessment that follows it.
# Nothing can leak: every claim is pruned when its process dies, and the UI hold
# carries its own expiry.
YIELD_TIMEOUT_S = 900


def yield_to_interactive(sleep=time.sleep) -> float:
    """Block while a person is waiting on an interactive build.

    Called by batch workers between jobs, never mid-build: suspending a build
    half way through would hold its render workers and its model context open
    for the whole wait, which helps nobody.
    """
    waited = 0.0
    while interactive_waiting() and waited < YIELD_TIMEOUT_S:
        sleep(2.0)
        waited += 2.0
    return waited


@contextmanager
def claim(builds: int, interactive: bool = False):
    """Register `builds` concurrent builds; yields the per-build worker budget.

    The claim is always released, so a crashed build costs at most STALE_AFTER_S
    of a slightly conservative budget elsewhere rather than a permanent one.
    """
    allowance = interactive_workers() if interactive else workers_per_build(builds)
    # Record the allowance with the claim so other processes can see how much of
    # the machine is genuinely committed rather than assuming the floor.
    heartbeat(builds, interactive, workers=allowance)
    try:
        yield allowance
    finally:
        data = _read()
        data.pop(str(os.getpid()), None)
        _write(data)
