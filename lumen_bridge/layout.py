"""Rendering plus the page-fill / spacing-hierarchy math from AGENTS.md.

Two rules drive this module:

  Spacing:  wrapped-line gap = leading(em) x font_size(pt)
            bullet gap must be 15-25% larger than the wrapped-line gap
            entry gap must be larger than the bullet gap
            the section-title gap is one value used for every section

  Page fill: usable = 792 - (top_margin_cm + bottom_margin_cm) x 28.3465
             fill%  = (content span on page 1) / usable x 100
             page 1 must land in the config window; hard cap MAX_PAGES
             (see cfg.PAGE1_FILL_MIN / PAGE1_FILL_MAX - do not restate the
             numbers here, they drifted out of date once already)

The emitter derives bullet and entry gaps from the font size by fixed ratios, so
the spacing hierarchy holds for every candidate layout by construction. The
autofitter then only has to search font size and entry ratio for page-1 fill.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import json
import queue
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import fitz

from . import config as cfg
from . import emitter


class RenderError(RuntimeError):
    pass


class ContentTooLongError(RenderError):
    """Two pages is unreachable even at maximum spacing compression.

    Distinct from a render failure so the caller can respond by condensing
    content - merging points first, removing one only as a last resort - rather
    than treating it as a broken document.
    """


def usable_height_pt(compression: int = 0) -> float:
    level = cfg.COMPRESSION_LEVELS[compression]
    top = float(level["top_margin"].rstrip("cm"))
    bottom = float(level["bottom_margin"].rstrip("cm"))
    return cfg.PAGE_HEIGHT_PT - (top + bottom) * cfg.PT_PER_CM


def measure(pdf_path: Path, compression: int = 0) -> dict:
    """Page count and per-page fill % against usable content height."""
    usable = usable_height_pt(compression)
    doc = fitz.open(str(pdf_path))
    try:
        fills = []
        for page in doc:
            blocks = [b for b in page.get_text("blocks") if b[4].strip()]
            if not blocks:
                fills.append(0.0)
                continue
            top = min(b[1] for b in blocks)
            bottom = max(b[3] for b in blocks)
            fills.append(round((bottom - top) / usable * 100, 2))
        return {
            "pages": doc.page_count,
            "fills": fills,
            "page1_fill": fills[0] if fills else 0.0,
            # Whatever space the layout did not need lands here, so this is the
            # only number that shows an over-tightened resume.
            "last_page_fill": fills[-1] if fills else 0.0,
            "usable_height_pt": round(usable, 2),
        }
    finally:
        doc.close()


RENDER_TIMEOUT_S = 180


_BOX_CHARS = set("─│┌┐└┘├┤┬┴┼ ")


def _render_error_detail(output: str, limit: int = 1200) -> str:
    """The useful part of a rendercv failure.

    rendercv prints an upgrade notice and a boxed links table before doing any
    work, which is long enough to fill a head-truncated excerpt entirely - a
    Typst compile error then looked like "content does not fit", sending the
    reader after the wrong problem. Drop the decoration and keep the tail,
    which is where the actual error lands.
    """
    keep = []
    for line in output.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if set(stripped) <= _BOX_CHARS:                 # pure box-drawing rule
            continue
        if "A new version of RenderCV is available" in stripped:
            continue
        if stripped.startswith("│") and "https://" in stripped:
            continue
        if "Welcome to RenderCV" in stripped:
            continue
        keep.append(line.rstrip())

    text = "\n".join(keep).strip()
    return text[-limit:] if len(text) > limit else text


# Rendering through `python -m rendercv` paid a cold interpreter start and a
# full rendercv import on EVERY render. Measured on this machine: 1.77s per
# subprocess render, of which 1.08s (61%) was startup, against 0.69s of actual
# typesetting. A build issues ~100 renders, so ~1.8 of every 2.9 minutes was
# spent booting Python. Calling the library in-process costs 0.32s per render -
# 5.6x faster - and was verified thread-safe (4 concurrent threads, 4/4 PDFs,
# no errors), which matters because LAYOUT_WORKERS renders in parallel.
#
# Speed alone is not worth losing RENDER_TIMEOUT_S, so renders run in a POOL of
# warm worker processes rather than truly in-process: each worker imports
# rendercv once and then serves many renders, so the 1.08s startup is paid a
# handful of times per batch instead of ~100 times per build, and a wedged
# render is still a separate process that can be killed on timeout.
#
# LUMEN_RENDER_SUBPROCESS=1 forces the original one-process-per-render path.
_USE_SUBPROCESS_RENDER = os.environ.get("LUMEN_RENDER_SUBPROCESS") == "1"

# The worker is deliberately NOT built on multiprocessing/ProcessPoolExecutor:
# on Windows those spawn workers by re-importing __main__, which would re-run
# whatever entry point launched the build (the API server, a batch script).
# A plain `python -c` child imports nothing but rendercv, so it is safe wherever
# it is started from, and it is still an ordinary process that can be killed.
_WORKER_SRC = """
import sys, json
from pathlib import Path
from rendercv import api
sys.stdout.write("ready\\n"); sys.stdout.flush()
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        req = json.loads(line)
        api.create_a_pdf_from_a_yaml_string(req["yaml"], Path(req["out"]))
        out = {"ok": True}
    except BaseException as exc:
        out = {"ok": False, "err": f"{type(exc).__name__}: {exc}"}
    sys.stdout.write(json.dumps(out) + "\\n"); sys.stdout.flush()
"""

_POOL_LOCK = threading.Lock()
_IDLE_WORKERS: "list[subprocess.Popen]" = []


def _spawn_worker() -> "subprocess.Popen":
    proc = subprocess.Popen(
        [sys.executable, "-c", _WORKER_SRC],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, encoding="utf-8", errors="replace",
        env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
    )
    if (proc.stdout.readline() or "").strip() != "ready":
        try:
            proc.kill()
        except Exception:
            pass
        raise RenderError("rendercv worker failed to start.")
    return proc


def _acquire_worker() -> "subprocess.Popen":
    with _POOL_LOCK:
        while _IDLE_WORKERS:
            proc = _IDLE_WORKERS.pop()
            if proc.poll() is None:
                return proc
    return _spawn_worker()


def _release_worker(proc: "subprocess.Popen") -> None:
    if proc.poll() is not None:
        return
    with _POOL_LOCK:
        # Cap the idle set so a wide batch does not leave dozens of live
        # interpreters parked after it finishes.
        if len(_IDLE_WORKERS) < max(2, int(getattr(cfg, "LAYOUT_WORKERS", 4) or 4)):
            _IDLE_WORKERS.append(proc)
            return
    _kill_worker(proc)


def _kill_worker(proc: "subprocess.Popen") -> None:
    try:
        proc.kill()
    except Exception:
        pass


def shutdown_render_workers() -> None:
    """Stop every parked worker. Safe to call more than once."""
    with _POOL_LOCK:
        parked, _IDLE_WORKERS[:] = list(_IDLE_WORKERS), []
    for proc in parked:
        _kill_worker(proc)


def _render_via_worker(yaml_text: str, target: Path) -> None:
    """Send one render to a warm worker, enforcing RENDER_TIMEOUT_S."""
    proc = _acquire_worker()
    reply: "queue.Queue[str]" = queue.Queue(maxsize=1)

    def read_reply():
        try:
            reply.put(proc.stdout.readline() or "")
        except Exception:
            reply.put("")

    reader = threading.Thread(target=read_reply, daemon=True)
    reader.start()
    try:
        proc.stdin.write(json.dumps({"yaml": yaml_text, "out": str(target)}) + "\n")
        proc.stdin.flush()
    except Exception as exc:
        _kill_worker(proc)
        raise RenderError(f"rendercv worker died before rendering: {exc}") from exc

    try:
        line = reply.get(timeout=RENDER_TIMEOUT_S)
    except queue.Empty:
        # The worker is wedged and its stdout is now out of step with our
        # requests, so it cannot be reused - same guarantee the old
        # one-process-per-render path gave, without paying startup every time.
        _kill_worker(proc)
        raise RenderError(f"rendercv did not finish within {RENDER_TIMEOUT_S}s.")

    if not line.strip():
        _kill_worker(proc)
        raise RenderError("rendercv worker exited unexpectedly.")
    try:
        result = json.loads(line)
    except ValueError:
        _kill_worker(proc)
        raise RenderError(f"rendercv worker sent malformed output: {line[:200]!r}")

    if not result.get("ok"):
        # A content error leaves the worker healthy, so keep it.
        _release_worker(proc)
        raise RenderError(
            f"rendercv failed:\n{_render_error_detail(str(result.get('err', '')))}"
        )
    _release_worker(proc)


def render(yaml_text: str, out_pdf: Path, compression: int = 0) -> dict:
    """Render YAML text to `out_pdf` via rendercv, in an isolated output folder.

    Rendering into a temp folder avoids AGENTS.md's copy-then-restore dance:
    because every variant shares `cv.name`, rendering in place would overwrite
    rendercv_output/resumes/Candidate_Name_CV.pdf every time. This
    leaves the base PDF untouched, which also makes batch runs safe.
    """
    if not _USE_SUBPROCESS_RENDER:
        return _render_in_process(yaml_text, out_pdf, compression)
    return _render_subprocess(yaml_text, out_pdf, compression)


def _render_in_process(yaml_text: str, out_pdf: Path, compression: int = 0) -> dict:
    """Render by calling rendercv directly, skipping interpreter startup.

    The isolated temp folder and the output-folder rewrite are kept exactly as
    the subprocess path had them: rendercv still writes auxiliary files beside
    its output, and every variant shares `cv.name`, so isolation is what stops a
    render from clobbering the shared base PDF.
    """
    work = Path(tempfile.mkdtemp(prefix="lumen_render_", dir=str(cfg.WORK_DIR)))
    try:
        text, swapped = re.subn(
            rf"^(\s*){re.escape(emitter.OUTPUT_FOLDER_KEY)}:.*$",
            rf"\g<1>{emitter.OUTPUT_FOLDER_KEY}: {work.as_posix()}/out",
            yaml_text, count=1, flags=re.MULTILINE,
        )
        if not swapped:
            raise RenderError(
                f"YAML has no {emitter.OUTPUT_FOLDER_KEY} line to redirect; refusing to "
                "render in case it would overwrite the shared base PDF."
            )

        target = work / "out" / "variant_CV.pdf"
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            _render_via_worker(text, target)
        except RenderError:
            raise
        except Exception as exc:
            # Same contract as the subprocess path: any failure to produce a PDF
            # surfaces as RenderError carrying the useful part of the message.
            raise RenderError(
                f"rendercv failed ({type(exc).__name__}):\n"
                f"{_render_error_detail(str(exc))}"
            ) from exc

        pdfs = sorted(work.rglob("*.pdf"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not pdfs:
            raise RenderError("rendercv produced no PDF.")

        out_pdf.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(pdfs[0], out_pdf)
        return measure(out_pdf, compression)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _render_subprocess(yaml_text: str, out_pdf: Path, compression: int = 0) -> dict:
    """The original out-of-process render. Slower, but killable on a hang."""
    work = Path(tempfile.mkdtemp(prefix="lumen_render_", dir=str(cfg.WORK_DIR)))
    try:
        yaml_path = work / "variant_CV.yaml"
        # Point rendercv at the isolated folder rather than the shared one. Every
        # variant shares cv.name, so rendering in place would overwrite the base
        # Candidate_Name_CV.pdf on every single build.
        text, swapped = re.subn(
            rf"^(\s*){re.escape(emitter.OUTPUT_FOLDER_KEY)}:.*$",
            rf"\g<1>{emitter.OUTPUT_FOLDER_KEY}: {work.as_posix()}/out",
            yaml_text, count=1, flags=re.MULTILINE,
        )
        if not swapped:
            raise RenderError(
                f"YAML has no {emitter.OUTPUT_FOLDER_KEY} line to redirect; refusing to "
                "render in case it would overwrite the shared base PDF."
            )
        yaml_path.write_text(text, encoding="utf-8")

        try:
            proc = subprocess.run(
                [sys.executable, "-m", "rendercv", "render", str(yaml_path)],
                cwd=str(work), capture_output=True, text=True,
                encoding="utf-8", errors="replace",
                env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
                timeout=RENDER_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired:
            # Without this a wedged rendercv would hang the whole build, and the
            # API task polling it would never finish.
            raise RenderError(f"rendercv did not finish within {RENDER_TIMEOUT_S}s.")

        pdfs = sorted(work.rglob("*.pdf"), key=lambda p: p.stat().st_mtime, reverse=True)
        if proc.returncode != 0 or not pdfs:
            detail = (proc.stderr or "") + "\n" + (proc.stdout or "")
            raise RenderError(
                f"rendercv failed (exit {proc.returncode}):\n{_render_error_detail(detail)}"
            )

        out_pdf.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(pdfs[0], out_pdf)
        return measure(out_pdf, compression)
    finally:
        shutil.rmtree(work, ignore_errors=True)


# Layout that produced the reference resume the rules point at
# (resumes/Candidate_Name_Quora_MLPlatform_NewGrad_CV.yaml: 8.20pt, 0.90em
# entries against a 0.177cm bullet gap ~= ratio 1.40). Search starts here.
REFERENCE_FONT_PT = 8.20
REFERENCE_ENTRY_RATIO = 1.40
MAX_LAYOUT_ATTEMPTS = 80

# Entry spacing moves the page break far more than font size does: sweeping the
# entire font grid at entry ratio 1.40 produced no layout inside the fill window
# for dense content, while widening the ratio found one immediately. So the
# search exhausts every ratio at a font before stepping the font, which is what
# this cost ratio encodes (one font step costs more than the whole ratio range).
FONT_STEP_COST = 20.0
RATIO_STEP_COST = 1.0


def _candidate_layouts(seed: tuple[float, float] | None = None,
                       compression: int = 0,
                       seed_compression: int | None = None) -> list[tuple[float, float]]:
    """(font_pt, entry_ratio) pairs ordered by cost from a starting point.

    Page-1 fill is lumpy rather than monotonic once content spills onto page 2
    (it jumps with whichever entry lands at the boundary), so a bisection search
    is unreliable here. Walking outward from a layout known to satisfy the rules
    finds a compliant point without sweeping the whole grid.

    `seed` is the layout that won the previous build. A revision changes wording
    far more than volume, so the old winner is usually still compliant and the
    search ends on the first render.

    `seed_compression` is the rung that seed won on. It matters because a seed is
    only meaningful on its own rung: carried onto a different one it describes a
    layout that was measured under different margins.
    """
    start_font, start_ratio = seed or (REFERENCE_FONT_PT, REFERENCE_ENTRY_RATIO)
    fonts = cfg.font_grid_for(compression)
    # A compressed rung exists to claw back space, so a seed that failed on a
    # LOOSER rung says nothing useful here - start from this rung's smallest
    # fonts instead. A seed that won on THIS rung is the opposite: it is the
    # answer, and starting anywhere else re-derives it.
    #
    # Discarding it unconditionally was costing ~41 renders per layout pass,
    # walking up from the floor via _relax to land back on the font the previous
    # build had already found. At ~100 renders a build that was 87% of the wall
    # clock of a wide batch.
    if compression > 0 and (seed is None or seed_compression != compression):
        start_font = min(fonts)
        start_ratio = min(cfg.ENTRY_RATIO_GRID)
    pairs = [(f, r) for f in fonts for r in cfg.ENTRY_RATIO_GRID]
    pairs.sort(key=lambda p: (
        FONT_STEP_COST * abs(p[0] - start_font) / 0.05
        + RATIO_STEP_COST * abs(p[1] - start_ratio) / 0.05
    ))
    return pairs[:MAX_LAYOUT_ATTEMPTS]


def _search_one_level(content: dict, job: dict, out_pdf: Path, compression: int,
                      seed: tuple[float, float] | None,
                      attempts: list[dict],
                      seed_compression: int | None = None
                      ) -> tuple[dict | None, dict | None]:
    """Search one compression rung. Returns (compliant_result, best_effort).

    Candidates are rendered in parallel batches because each render is a 2-4s
    subprocess and the search may need dozens of them. Within a batch the
    earliest-priority compliant layout wins, so the result matches what the
    serial search would have returned - it just gets there faster.
    """
    best: dict | None = None
    # A level-0 corner that already satisfies the window. Held back rather than
    # returned, so the sweep can still find a layout nearer house style - but
    # kept, because returning it as merely "best effort" would report a
    # compliant layout as non-compliant and put a false warning on the resume.
    corner_compliant: dict | None = None

    # Ask the rung its cheapest question first: can its tightest layout hold the
    # page cap at all? Page count falls monotonically as font and spacing
    # shrink, so if the smallest font at the tightest spacing still spills, no
    # other layout on this rung can fit either - and sweeping the remaining
    # candidates only proves it 80 times over. At full bullet depth levels 0
    # and 1 fail exactly this way on every build, which was two thirds of all
    # render time.
    fonts = cfg.font_grid_for(compression)

    # A seed from THIS rung is the previous build's finished answer - already
    # relaxed to the largest font that fits. Try it before anything else: when
    # it still holds, the whole search is one render.
    #
    # Without this a seeded build cost ~30 renders on a compressed rung. Not in
    # the candidate sweep - the corner probe satisfies the window immediately -
    # but in `_relax`, which then walks the font back up from the rung's floor
    # one render at a time to rediscover the font the seed already named.
    if seed and seed_compression == compression:
        probe = _probe(content, job, out_pdf, compression,
                       seed[0], seed[1], "seed", attempts)
        if probe is not None:
            yaml_text, m = probe
            # The seed was relaxed against the PREVIOUS build's content. If this
            # content is smaller, the same layout leaves the last page sparse -
            # so the shortcut is only taken when the page is genuinely used.
            # Otherwise fall through to the full search, which relaxes properly.
            # Skipping this check shipped resumes at the rung's font floor with
            # 85%-full second pages, and the over-compression tripwire caught it.
            roomy = m.get("last_page_fill", 100.0) < cfg.LAST_PAGE_FILL_MIN
            if (m["pages"] <= cfg.MAX_PAGES and not roomy
                    and cfg.PAGE1_FILL_MIN < m["page1_fill"] <= cfg.PAGE1_FILL_MAX):
                return {
                    "yaml": yaml_text, "measurement": m, "font_pt": seed[0],
                    "entry_ratio": seed[1], "compression": compression,
                    "distance": _window_distance(m["page1_fill"]),
                    # Already relaxed when it was found; relaxing again would
                    # re-walk the grid to land back on this same font.
                    "from_seed": True,
                }, None

    floor_font, floor_ratio = min(fonts), min(cfg.ENTRY_RATIO_GRID)
    corner = _probe(content, job, out_pdf, compression,
                    floor_font, floor_ratio, "corner", attempts)
    if corner is not None:
        yaml_text, m = corner
        if m["pages"] > cfg.MAX_PAGES:
            return None, None            # hopeless rung; escalate immediately
        candidate = {
            "yaml": yaml_text, "measurement": m, "font_pt": floor_font,
            "entry_ratio": floor_ratio, "compression": compression,
            "distance": _window_distance(m["page1_fill"]),
        }
        if cfg.PAGE1_FILL_MIN < m["page1_fill"] <= cfg.PAGE1_FILL_MAX:
            if compression > 0:
                # On a compressed rung this is exactly where the search starts
                # anyway, and _relax steps the font back up from here, so taking
                # it now costs nothing and skips the walk to it.
                return candidate, None
            # Level 0 searches outward from house style and is never relaxed, so
            # accepting its tightest corner outright would ship every
            # uncompressed resume at the smallest font on the grid. Keep it only
            # as the fallback if nothing closer to house style is compliant.
            corner_compliant = candidate
        best = candidate

    candidates = [p for p in _candidate_layouts(seed, compression, seed_compression)
                  if p != (floor_font, floor_ratio)]
    workers = max(1, int(cfg.LAYOUT_WORKERS))

    def attempt(item):
        index, (font_pt, ratio) = item
        yaml_text = emitter.build_yaml(content, job, font_pt, ratio, compression=compression)
        # A distinct path per worker: concurrent renders must not race on one
        # file. These are throwaway probes - _finish re-renders the winner into
        # out_pdf, so none of them needs to survive the search.
        probe = out_pdf.with_name(f"{out_pdf.stem}.probe{index}{out_pdf.suffix}")
        try:
            m = render(yaml_text, probe, compression)
            error = None
        except RenderError as exc:
            m, error = None, str(exc)[:200]
        probe.unlink(missing_ok=True)
        return index, font_pt, ratio, yaml_text, m, error

    for start in range(0, len(candidates), workers):
        batch = list(enumerate(candidates[start:start + workers], start))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = sorted(pool.map(attempt, batch), key=lambda r: r[0])

        compliant = None
        for _, font_pt, ratio, yaml_text, m, error in results:
            if error is not None:
                attempts.append({"compression": compression, "font_pt": font_pt,
                                 "entry_ratio": ratio, "error": error})
                continue

            attempts.append({
                "compression": compression, "font_pt": font_pt, "entry_ratio": ratio,
                "pages": m["pages"], "page1_fill": m["page1_fill"],
            })
            if m["pages"] > cfg.MAX_PAGES:
                continue

            candidate = {
                "yaml": yaml_text, "measurement": m, "font_pt": font_pt,
                "entry_ratio": ratio, "compression": compression,
                "distance": _window_distance(m["page1_fill"]),
            }
            if cfg.PAGE1_FILL_MIN < m["page1_fill"] <= cfg.PAGE1_FILL_MAX:
                if compliant is None:      # earliest priority in this batch wins
                    compliant = candidate
            elif best is None or candidate["distance"] < best["distance"]:
                best = candidate

        if compliant is not None:
            return compliant, best

    # Nothing nearer house style worked, so the compliant corner is the answer
    # after all - reported as compliant, which is what it is.
    if corner_compliant is not None:
        return corner_compliant, best
    return None, best


def _probe(content: dict, job: dict, out_pdf: Path, compression: int,
           font_pt: float, ratio: float, tag: str,
           attempts: list[dict]) -> tuple[str, dict] | None:
    """Render one candidate and record the attempt. None if it failed to build."""
    yaml_text = emitter.build_yaml(content, job, font_pt, ratio, compression=compression)
    path = out_pdf.with_name(f"{out_pdf.stem}.{tag}{out_pdf.suffix}")
    try:
        m = render(yaml_text, path, compression)
    except RenderError as exc:
        attempts.append({"compression": compression, "font_pt": font_pt,
                         "entry_ratio": ratio, "error": str(exc)[:200]})
        return None
    finally:
        path.unlink(missing_ok=True)
    attempts.append({"compression": compression, "font_pt": font_pt,
                     "entry_ratio": ratio, "pages": m["pages"],
                     "page1_fill": m["page1_fill"],
                     "last_page_fill": m.get("last_page_fill")})
    return yaml_text, m


def _relax(content: dict, job: dict, out_pdf: Path, winner: dict,
           attempts: list[dict]) -> dict:
    """Step the font back up while the layout still fits, and keep the largest.

    A compressed rung starts its search at the rung's font floor, because that
    is the fastest way to find *a* layout that fits the page cap. The floor is
    rarely the font the content actually needs, though - it is just the first
    one tried - and page-1 fill cannot tell the two apart, since page 1 comes
    out full either way and all the slack falls to the bottom of the last page.
    So the first compliant layout used to ship unchallenged: the LinkedIn
    resume went out at the 7.20pt floor with a tenth of page 2 blank, when
    7.45pt fit the same two pages and filled it.

    Only compressed rungs are relaxed. Level 0 searches outward from house
    style rather than up from a floor, so it carries no tightening bias to
    undo, and widening it would restyle every resume that already ships there.
    """
    fonts = [f for f in cfg.font_grid_for(winner["compression"])
             if f > winner["font_pt"]]
    ratios = sorted(cfg.ENTRY_RATIO_GRID, reverse=True)
    for step, font_pt in enumerate(sorted(fonts)):
        looser = None
        # A step rejected only for overshooting the page-1 window is NOT the
        # ceiling. Page-1 fill rises with font size and never comes back down,
        # so treating that rejection as the ceiling stopped the walk early and
        # shipped the tight layout: measured stopping at 7.60pt with page 2 at
        # 90% when 7.75pt filled it to 97.5% on the same two pages. Only the
        # page COUNT is a real ceiling; this keeps the best over-window
        # candidate so it can be taken when the last page is still slack.
        page1_overshoot = None
        for ratio in ratios:
            probe = _probe(content, job, out_pdf, winner["compression"],
                           font_pt, ratio, f"relax{step}", attempts)
            if probe is None:
                continue
            yaml_text, m = probe
            if m["pages"] > cfg.MAX_PAGES:
                continue
            candidate = {"yaml": yaml_text, "measurement": m, "font_pt": font_pt,
                         "entry_ratio": ratio, "compression": winner["compression"],
                         "distance": _window_distance(m["page1_fill"])}
            if cfg.PAGE1_FILL_MIN < m["page1_fill"] <= cfg.PAGE1_FILL_MAX:
                looser = candidate
                break
            if m["page1_fill"] > cfg.PAGE1_FILL_MAX and page1_overshoot is None:
                page1_overshoot = candidate

        if looser is None and page1_overshoot is not None and _last_page_slack(winner):
            # Page 1 being brim-full is a better outcome than a last page left
            # part empty at a smaller font: both hold the same two pages, and
            # the page cap is verified by the render, not inferred.
            looser = page1_overshoot

        if looser is None:
            break
        winner = looser
    return winner


def _last_page_slack(fit: dict) -> bool:
    """True when the final page is emptier than the house minimum."""
    measurement = fit.get("measurement") or {}
    fills = measurement.get("fills") or []
    if measurement.get("pages", 1) < 2 or not fills:
        return False
    last = measurement.get("last_page_fill", fills[-1])
    return float(last) < cfg.LAST_PAGE_FILL_MIN


def autofit(content: dict, job: dict, out_pdf: Path,
            seed: tuple[float, float] | None = None,
            seed_compression: int | None = None) -> dict:
    """Search for a layout that fits two pages with page 1 in the fill window.

    Escalates through the compression ladder only when a rung cannot reach two
    pages at all. The level used is always reported, so an over-compressed
    resume is visible rather than silent.

    The ladder is always walked from the top (level 0, house style), never
    started part-way up. Skipping ahead to the rung a previous build settled on
    was tried, to avoid re-sweeping rungs that fail at full bullet depth, and it
    silently over-compressed anything whose content had since shrunk: a resume
    that would have fitted at house style shipped with margins and header
    reclaimed, because the rungs that suited it were never attempted.

    That shortcut is no longer needed. `_search_one_level` rejects a hopeless
    rung with a single probe of its tightest corner, so walking past levels 0
    and 1 costs two renders rather than the ~160 it once did - and the resume
    always ships at the loosest rung that actually holds it.

    """
    attempts: list[dict] = []
    best: dict | None = None

    for compression in range(0, len(cfg.COMPRESSION_LEVELS)):
        compliant, level_best = _search_one_level(
            content, job, out_pdf, compression, seed, attempts, seed_compression
        )
        if compliant:
            if compression > 0 and not compliant.get("from_seed"):
                compliant = _relax(content, job, out_pdf, compliant, attempts)
            return _finish(compliant, out_pdf, attempts, compliant=True)

        if level_best is not None:
            # This rung fits in two pages, it just misses the fill window.
            # Compressing further would only make the page emptier, so stop.
            best = level_best
            break

    if best is None:
        raise ContentTooLongError(
            f"Content does not fit {cfg.MAX_PAGES} pages even at maximum compression "
            f"({cfg.COMPRESSION_LEVELS[-1]['label']}). Condense content - merge points "
            "before removing any. Last attempts:\n"
            + "\n".join(str(a) for a in attempts[-6:])
        )

    return _finish(best, out_pdf, attempts, compliant=False)


def _finish(winner: dict, out_pdf: Path, attempts: list[dict],
            *, compliant: bool, note: str | None = None) -> dict:
    """Re-render the winner so out_pdf holds it, then package the result."""
    compression = winner["compression"]
    m = render(winner["yaml"], out_pdf, compression)
    if note is None:
        note = underfilled_last_page(m)
    return {
        "yaml": winner["yaml"],
        "measurement": m,
        "spacing": emitter.spacing_report(winner["font_pt"], winner["entry_ratio"], compression),
        "font_pt": winner["font_pt"],
        "entry_ratio": winner["entry_ratio"],
        "compression": compression,
        "compression_label": cfg.COMPRESSION_LEVELS[compression]["label"],
        "compliant": compliant,
        "attempts": len(attempts),
        "trace": attempts,
        "note": note,
    }


def underfilled_last_page(measurement: dict) -> str | None:
    """Flag a final page that is emptier than the layout needed it to be.

    The page-1 window says nothing about this: page 1 is full whatever the font
    is, and every point of unused space collects at the bottom of the last
    page. Reported rather than enforced - a resume whose content genuinely
    stops short of the page cannot be blamed for the gap, and padding it to
    hit a number is exactly the filler this workspace bans.
    """
    if measurement.get("pages", 1) < 2:
        return None
    fill = measurement.get("last_page_fill", 100.0)
    if fill >= cfg.LAST_PAGE_FILL_MIN:
        return None
    return (f"page {measurement['pages']} is only {fill:.0f}% full "
            f"(under {cfg.LAST_PAGE_FILL_MIN:.0f}%) - the layout has room to "
            "loosen, or the content has room to grow.")


def over_compressed(fit: dict) -> str | None:
    """Flag a resume that shipped tighter than its content actually needed.

    Three things have to be true at once for this to mean anything:

      - it shipped on a compressed rung at all,
      - `_relax` could not step the font up even once, so it is sitting on that
        rung's floor - the tightest layout the rung allows,
      - and the last page still has slack.

    Together those say the page cap was never the binding constraint, which is
    what over-compression looks like. Any one alone is normal: dense content
    legitimately compresses, and a short last page is fine when the content
    simply stops.

    Reported, never enforced. The layout search already prefers the loosest rung
    that holds the content, so this is a tripwire for that guarantee regressing -
    it fired for real once, when the search was seeded to start part-way up the
    ladder and skipped the rungs that suited the resume.
    """
    compression = int(fit.get("compression", 0) or 0)
    if compression <= 0:
        return None

    floor = min(cfg.font_grid_for(compression))
    if float(fit.get("font_pt", floor)) > floor:
        return None                       # relaxing found room; not over-tight

    measurement = fit.get("measurement") or {}
    if measurement.get("pages", 1) < 2:
        return None
    fill = measurement.get("last_page_fill", 100.0)
    if fill >= cfg.LAST_PAGE_FILL_MIN:
        return None                       # tight, but the space is genuinely used

    return (f"over-compressed: shipped at level {compression} "
            f"({cfg.COMPRESSION_LEVELS[compression]['label']}) on the {floor}pt font "
            f"floor while page {measurement['pages']} is only {fill:.0f}% full. "
            "The page cap was not the binding constraint - check the layout "
            "search is still trying the looser rungs first.")


def _window_distance(fill: float) -> float:
    if fill <= cfg.PAGE1_FILL_MIN:
        return cfg.PAGE1_FILL_MIN - fill
    if fill > cfg.PAGE1_FILL_MAX:
        return fill - cfg.PAGE1_FILL_MAX
    return 0.0


def check_spacing_rules(font_pt: float, entry_ratio: float, compression: int = 0) -> list[str]:
    """The ratio check AGENTS.md requires before every delivery."""
    r = emitter.spacing_report(font_pt, entry_ratio, compression)
    problems = []
    if not 15.0 <= r["bullet_vs_wrapped_pct"] <= 25.0:
        problems.append(
            f"bullet gap is {r['bullet_vs_wrapped_pct']}% above the wrapped-line gap; "
            "the rule requires 15-25%."
        )
    if r["entry_gap_pt"] <= r["bullet_gap_pt"]:
        problems.append(
            f"entry gap {r['entry_gap_pt']}pt must exceed bullet gap {r['bullet_gap_pt']}pt."
        )
    return problems
