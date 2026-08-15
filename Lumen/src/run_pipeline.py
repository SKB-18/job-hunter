"""
run_pipeline.py
Orchestrates the full pipeline: fetch -> filter -> dedupe -> save -> rank.
Run manually:  python run_pipeline.py
Scheduled:     Windows Task Scheduler calls this script daily.
"""
import argparse
import os
import sys
import traceback
from datetime import datetime

# Ensure src/ modules are importable regardless of cwd
_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
_BASE_DIR = os.path.dirname(_SRC_DIR)
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

# JSON files that are regenerated each run — cleared before every pipeline start
_OUTPUT_DIR = os.path.join(_BASE_DIR, "output")
_STALE_FILES = [
    "raw_jobs.json",
    "filtered_jobs.json",
    "deduped_jobs.json",
    "top25_jobs.json",
]

_LOG_DIR = os.path.join(_BASE_DIR, "logs")
_KEEP_LOGS = 20


class _Tee:
    """Write to the console and the run log at once.

    The pipeline is spawned with CREATE_NEW_CONSOLE, so its entire output used
    to live in a window that vanished when it closed - a failed run left
    nothing behind to read. Every run now also lands in logs/.
    """

    def __init__(self, *streams):
        self._streams = streams

    def write(self, data):
        for s in self._streams:
            try:
                s.write(data)
            except (ValueError, OSError):
                pass
        self.flush()
        return len(data)

    def flush(self):
        for s in self._streams:
            try:
                s.flush()
            except (ValueError, OSError):
                pass

    def isatty(self):
        return False


def _open_log():
    """(file handle, path) for this run's log, oldest logs pruned."""
    os.makedirs(_LOG_DIR, exist_ok=True)
    existing = sorted(
        (f for f in os.listdir(_LOG_DIR) if f.startswith("pipeline_") and f.endswith(".log")),
        reverse=True,
    )
    for stale in existing[_KEEP_LOGS - 1:]:
        try:
            os.remove(os.path.join(_LOG_DIR, stale))
        except OSError:
            pass
    path = os.path.join(_LOG_DIR, f"pipeline_{datetime.now():%Y%m%d_%H%M%S}.log")
    return open(path, "w", encoding="utf-8", errors="replace"), path


STEPS = [
    ("Fetching jobs",          "fetch_jobs",       "fetch_all"),
    ("Filtering jobs",         "filter_jobs",      "filter_jobs"),
    ("Deduplicating jobs",     "dedupe_jobs",      "dedupe_jobs"),
    ("Saving to SQLite",       "save_to_sqlite",   "save_jobs"),
    ("AI ranking (top 25)",    "ai_ranker",        "rank_jobs"),
    # candidate_resume, NOT build_all_resumes: the latter is Lumen's legacy builder
    # for a different candidate and the opposite rulebook. See candidate_resume.build_all.
    ("Building resumes",       "candidate_resume",   "build_all"),
    ("Auto-applying",          "auto_apply",       "auto_apply"),
]

# Runs after the pipeline proper. Reports rather than aborts: the run's output
# is already on disk by then, and the point is to say plainly whether it can be
# trusted. A green step log is not evidence of a usable result - one run
# reported success with 31 of its 100 top picks never actually scored.
VERIFY_STEP = ("Verifying run", "verify_run", "verify")


def clear_outputs():
    """Delete all stale JSON files from a previous run before starting fresh."""
    print("--- Clearing previous output files ---")
    for fname in _STALE_FILES:
        fpath = os.path.join(_OUTPUT_DIR, fname)
        if os.path.exists(fpath):
            os.remove(fpath)
            print(f"  Removed: {fname}")
        else:
            print(f"  Skipped (not found): {fname}")
    print()


def _run_steps(fetch_only: bool, log_path: str) -> None:
    start = datetime.now()
    print(f"\n{'=' * 60}")
    print(f"  Job Hunter Pipeline - {start.strftime('%Y-%m-%d %H:%M:%S')}")
    if fetch_only:
        print(f"  Mode: fetch + rank only (no resume build / auto-apply)")
    print(f"  Log: {log_path}")
    print(f"{'=' * 60}\n")

    clear_outputs()

    steps = STEPS[:5] if fetch_only else STEPS

    for label, module_name, func_name in steps:
        step_start = datetime.now()
        print(f"--- {label} ---")
        try:
            import importlib
            module = importlib.import_module(module_name)
            fn = getattr(module, func_name)
            fn()
            print(f"    ({(datetime.now() - step_start).seconds}s)\n")
        except Exception:
            print(f"\n[ERROR] Step '{label}' failed:")
            traceback.print_exc()
            print("\nPipeline aborted.")
            sys.exit(1)

    label, module_name, func_name = VERIFY_STEP
    print(f"--- {label} ---")
    try:
        import importlib
        getattr(importlib.import_module(module_name), func_name)()
    except Exception as exc:
        print(f"  [verify] could not run ({exc})")
    print()

    elapsed = (datetime.now() - start).seconds
    print(f"{'=' * 60}")
    print(f"  Pipeline completed in {elapsed}s - {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"  Log: {log_path}")
    print(f"{'=' * 60}\n")


def run_pipeline(fetch_only=False):
    log_file, log_path = _open_log()
    real_stdout, real_stderr = sys.stdout, sys.stderr
    sys.stdout = _Tee(real_stdout, log_file)
    sys.stderr = _Tee(real_stderr, log_file)
    try:
        _run_steps(fetch_only, log_path)
    finally:
        sys.stdout, sys.stderr = real_stdout, real_stderr
        log_file.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--fetch-only", action="store_true",
                        help="Run only fetch/filter/dedupe/save/rank (skip resume build & auto-apply)")
    args = parser.parse_args()
    run_pipeline(fetch_only=args.fetch_only)
