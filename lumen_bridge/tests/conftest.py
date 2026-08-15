"""Shared pytest configuration for the bridge test suite."""
from __future__ import annotations

import sys
from pathlib import Path

# Make `lumen_bridge` importable when pytest is run from anywhere.
WORKSPACE = Path(__file__).resolve().parents[2]
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "slow: shells out to rendercv or runs a full build; skip with -m 'not slow'",
    )
