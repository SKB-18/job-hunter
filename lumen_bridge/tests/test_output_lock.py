"""A PDF held open by a viewer must fail early and say so.

Windows will not let a render replace a file another process has open. Left
undetected this surfaced as a bare PermissionError at the render step, after
the whole build's LLM work was already spent.
"""
from __future__ import annotations

import sys

import pytest

from lumen_bridge import pipeline


def test_a_missing_pdf_is_writable(tmp_path):
    pipeline._check_writable(tmp_path / "not_there_yet.pdf")


def test_an_unlocked_pdf_passes(tmp_path):
    target = tmp_path / "resume.pdf"
    target.write_bytes(b"%PDF-1.7")
    pipeline._check_writable(target)


@pytest.mark.skipif(sys.platform != "win32", reason="POSIX allows the rewrite")
def test_a_locked_pdf_is_reported_with_the_fix(tmp_path):
    """Hold the file the way a PDF viewer does - opened with no sharing.

    A byte-range lock is not enough to reproduce this: the failure comes from
    the share mode the viewer requests, which makes the open itself fail.
    """
    import ctypes
    from ctypes import wintypes

    target = tmp_path / "resume.pdf"
    target.write_bytes(b"%PDF-1.7")

    CreateFileW = ctypes.windll.kernel32.CreateFileW
    CreateFileW.restype = wintypes.HANDLE
    handle = CreateFileW(
        str(target),
        0x80000000 | 0x40000000,   # GENERIC_READ | GENERIC_WRITE
        0,                         # dwShareMode = 0: deny everyone else
        None,
        3,                         # OPEN_EXISTING
        0x80,                      # FILE_ATTRIBUTE_NORMAL
        None,
    )
    assert handle != wintypes.HANDLE(-1).value, "could not hold the test file"
    try:
        with pytest.raises(pipeline.OutputFileLockedError) as exc:
            pipeline._check_writable(target)
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)

    assert "open in another program" in str(exc.value)
    assert "Close it and run the build again" in str(exc.value)
    # And once the viewer lets go, the build can proceed.
    pipeline._check_writable(target)
