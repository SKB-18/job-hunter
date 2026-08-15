"""SQLite record of every resume Lumen generates, plus its revision history.

Lumen's own db/jobs.db stays untouched; this is a separate file so the bridge
can be dropped in or removed without migrating Lumen's schema.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime

from . import config as cfg

SCHEMA = """
CREATE TABLE IF NOT EXISTS resumes (
    slug           TEXT PRIMARY KEY,
    company        TEXT,
    title          TEXT,
    location       TEXT,
    url            TEXT,
    description    TEXT,
    yaml_path      TEXT,
    pdf_path       TEXT,
    content_json   TEXT,          -- last model content object
    match_score    REAL,
    assessment_json TEXT,         -- last machine match assessment
    layout_json    TEXT,          -- font/spacing/page-fill of the shipped PDF
    revision       INTEGER DEFAULT 0,
    created_at     TEXT,
    updated_at     TEXT
);

CREATE TABLE IF NOT EXISTS settings (
    key            TEXT PRIMARY KEY,
    value          TEXT
);

CREATE TABLE IF NOT EXISTS revisions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    slug           TEXT,
    revision       INTEGER,
    assessment     TEXT,          -- the senior recruiter assessment text
    applied_json   TEXT,          -- what the model changed
    rejected_json  TEXT,          -- suggestions refused, with reasons
    match_before   REAL,
    match_after    REAL,
    created_at     TEXT
);
"""


def conn() -> sqlite3.Connection:
    # A fresh connection per call, so concurrent builds each get their own.
    # The busy timeout matters once batches run in parallel: without it a
    # simultaneous write raises "database is locked" and loses a finished
    # resume that took minutes to produce.
    c = sqlite3.connect(str(cfg.DB_PATH), timeout=30.0)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA busy_timeout = 30000")
    # WAL, so a reader is never blocked by a write in progress.
    #
    # The busy timeout above only makes a blocked caller WAIT; in the default
    # rollback journal a write transaction locks readers out entirely for its
    # duration. With a build saving resumes continuously, that is what made the
    # dashboard return "database is locked" rather than a slow page. WAL is a
    # persistent property of the file, so this needs to succeed only once.
    c.execute("PRAGMA journal_mode = WAL")
    c.executescript(SCHEMA)
    return c


def save_resume(slug: str, job: dict, *, yaml_path, pdf_path, content: dict,
                match_score: float | None, assessment: dict | None,
                layout: dict | None, revision: int = 0) -> None:
    now = datetime.now().isoformat(timespec="seconds")
    c = conn()
    try:
        existing = c.execute("SELECT created_at FROM resumes WHERE slug = ?", (slug,)).fetchone()
        created = existing["created_at"] if existing else now
        c.execute(
            """
            INSERT INTO resumes (slug, company, title, location, url, description,
                                 yaml_path, pdf_path, content_json, match_score,
                                 assessment_json, layout_json, revision,
                                 created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(slug) DO UPDATE SET
                company=excluded.company, title=excluded.title,
                location=excluded.location, url=excluded.url,
                description=excluded.description, yaml_path=excluded.yaml_path,
                pdf_path=excluded.pdf_path, content_json=excluded.content_json,
                match_score=excluded.match_score,
                assessment_json=excluded.assessment_json,
                layout_json=excluded.layout_json, revision=excluded.revision,
                updated_at=excluded.updated_at
            """,
            (
                slug, job.get("company", ""), job.get("title", ""),
                job.get("location", ""), job.get("url", ""), job.get("description", ""),
                str(yaml_path), str(pdf_path), json.dumps(content, ensure_ascii=False),
                match_score, json.dumps(assessment or {}, ensure_ascii=False),
                json.dumps(layout or {}, ensure_ascii=False), revision, created, now,
            ),
        )
        c.commit()
    finally:
        c.close()


def log_revision(slug: str, revision: int, assessment: str, applied: list,
                 rejected: list, match_before, match_after) -> None:
    c = conn()
    try:
        c.execute(
            """INSERT INTO revisions (slug, revision, assessment, applied_json,
                                      rejected_json, match_before, match_after, created_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (slug, revision, assessment,
             json.dumps(applied, ensure_ascii=False),
             json.dumps(rejected, ensure_ascii=False),
             match_before, match_after,
             datetime.now().isoformat(timespec="seconds")),
        )
        c.commit()
    finally:
        c.close()


LAST_GOOD_LAYOUT = "last_good_layout"


def set_last_good_layout(font_pt: float, entry_ratio: float,
                         compression: int = 0) -> None:
    """Remember the most recent layout that satisfied the page-fill window.

    Content volume barely varies between these resumes (four experiences at 4-5
    bullets, six projects at 5-6), so the layout that worked for the last build
    is the best starting point for the next one - including the first build of a
    company that has never been generated before.

    The compression level is stored alongside as a record of what the last build
    needed. It is deliberately NOT used to skip rungs any more: doing that
    over-compressed any resume whose content had since shrunk, because the
    looser rungs were never tried. autofit walks the ladder from house style
    every time and rejects a hopeless rung in a single render.
    """
    c = conn()
    try:
        c.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (LAST_GOOD_LAYOUT, json.dumps([font_pt, entry_ratio, compression])),
        )
        c.commit()
    finally:
        c.close()


def get_last_good_layout() -> tuple[float, float] | None:
    """(font_pt, entry_ratio) of the last compliant layout, or None."""
    value = _last_good_layout_row()
    return (value[0], value[1]) if value else None


def _last_good_layout_row() -> tuple[float, float, int] | None:
    c = conn()
    try:
        row = c.execute("SELECT value FROM settings WHERE key = ?", (LAST_GOOD_LAYOUT,)).fetchone()
        if not row:
            return None
        parsed = json.loads(row["value"])
        # Rows written before compression was tracked hold two values.
        font, ratio = float(parsed[0]), float(parsed[1])
        return (font, ratio, int(parsed[2]) if len(parsed) > 2 else 0)
    except (json.JSONDecodeError, TypeError, ValueError, IndexError):
        return None
    finally:
        c.close()


def get_resume(slug: str) -> dict | None:
    c = conn()
    try:
        row = c.execute("SELECT * FROM resumes WHERE slug = ?", (slug,)).fetchone()
        if not row:
            return None
        d = dict(row)
        for key in ("content_json", "assessment_json", "layout_json"):
            try:
                d[key.replace("_json", "")] = json.loads(d.pop(key) or "{}")
            except json.JSONDecodeError:
                d[key.replace("_json", "")] = {}
        return d
    finally:
        c.close()


def list_resumes(limit: int = 100) -> list[dict]:
    c = conn()
    try:
        # updated_at has second precision, so two saves in the same second tie.
        # rowid breaks the tie by insertion order, keeping "newest first" stable.
        rows = c.execute(
            """SELECT slug, company, title, location, url, pdf_path, yaml_path,
                      match_score, revision, created_at, updated_at
               FROM resumes ORDER BY updated_at DESC, rowid DESC LIMIT ?""",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        c.close()


def slug_for_job(url: str = "", title: str = "", company: str = "") -> str | None:
    """Find the resume built for a posting, by URL first and then title+company.

    Lumen's applied_jobs rows carry the posting's URL, not a resume slug, so the
    applied view has no way back to the PDF without this lookup. The title+company
    fallback covers postings whose URL picked up tracking parameters between the
    build and the apply click.
    """
    c = conn()
    try:
        if url:
            row = c.execute(
                "SELECT slug FROM resumes WHERE url = ? ORDER BY updated_at DESC LIMIT 1",
                (url,),
            ).fetchone()
            if row:
                return row["slug"]
        if title and company:
            row = c.execute(
                "SELECT slug FROM resumes WHERE lower(title) = lower(?) "
                "AND lower(company) = lower(?) ORDER BY updated_at DESC LIMIT 1",
                (title, company),
            ).fetchone()
            if row:
                return row["slug"]
        return None
    finally:
        c.close()


def revision_history(slug: str) -> list[dict]:
    c = conn()
    try:
        rows = c.execute(
            "SELECT * FROM revisions WHERE slug = ? ORDER BY revision ASC", (slug,)
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            for key in ("applied_json", "rejected_json"):
                try:
                    d[key.replace("_json", "")] = json.loads(d.pop(key) or "[]")
                except json.JSONDecodeError:
                    d[key.replace("_json", "")] = []
            out.append(d)
        return out
    finally:
        c.close()
