"""Persistence: resume records, revision history, isolation from Lumen's DB."""
from __future__ import annotations

import pytest

from lumen_bridge import store
from lumen_bridge.tests import fixtures as fx

SLUG = "PyTest_StoreProbe"


@pytest.fixture(autouse=True)
def clean():
    _wipe()
    yield
    _wipe()


def _wipe():
    c = store.conn()
    try:
        c.execute("DELETE FROM resumes WHERE slug LIKE 'PyTest_%'")
        c.execute("DELETE FROM revisions WHERE slug LIKE 'PyTest_%'")
        c.commit()
    finally:
        c.close()


def _save(slug=SLUG, score=91.0, revision=0):
    store.save_resume(
        slug, fx.JOB,
        yaml_path=f"/tmp/{slug}.yaml", pdf_path=f"/tmp/{slug}.pdf",
        content=fx.VALID_CONTENT, match_score=score,
        assessment={"overall_match": score, "required": []},
        layout={"pages": 2, "page1_fill": 97.1}, revision=revision,
    )


def test_round_trip():
    _save()
    rec = store.get_resume(SLUG)
    assert rec["company"] == fx.JOB["company"]
    assert rec["title"] == fx.JOB["title"]
    assert rec["match_score"] == 91.0
    assert rec["content"]["projects"][0]["name"].startswith("Healthonyx")
    assert rec["layout"]["page1_fill"] == 97.1


def test_unknown_slug_returns_none():
    assert store.get_resume("PyTest_DoesNotExist") is None


def test_resave_updates_in_place_and_keeps_created_at():
    _save(score=88.0)
    created = store.get_resume(SLUG)["created_at"]
    _save(score=96.0, revision=1)
    rec = store.get_resume(SLUG)
    assert rec["match_score"] == 96.0
    assert rec["revision"] == 1
    assert rec["created_at"] == created
    assert len([r for r in store.list_resumes(200) if r["slug"] == SLUG]) == 1


def test_revision_history_is_ordered_and_typed():
    _save()
    store.log_revision(SLUG, 1, "first review", ["fixed summary"],
                       [{"suggestion": "drop achievements", "reason": "mandatory"}], 88.0, 92.0)
    store.log_revision(SLUG, 2, "second review", ["added k8s evidence"], [], 92.0, 96.0)

    history = store.revision_history(SLUG)
    assert [h["revision"] for h in history] == [1, 2]
    assert history[0]["applied"] == ["fixed summary"]
    assert history[0]["rejected"][0]["reason"] == "mandatory"
    assert (history[1]["match_before"], history[1]["match_after"]) == (92.0, 96.0)


def test_assessment_text_is_preserved_verbatim():
    _save()
    text = "- Line one\n- Line two with \"quotes\" and a colon: value"
    store.log_revision(SLUG, 1, text, [], [], 90.0, 91.0)
    assert store.revision_history(SLUG)[0]["assessment"] == text


def test_listing_is_newest_first():
    _save(slug="PyTest_Older")
    _save(slug="PyTest_Newer")
    slugs = [r["slug"] for r in store.list_resumes(200) if r["slug"].startswith("PyTest_")]
    assert slugs.index("PyTest_Newer") <= slugs.index("PyTest_Older")


def test_store_is_isolated_from_lumens_own_database():
    from lumen_bridge import config as cfg
    assert cfg.DB_PATH.name == "lumen_resumes.db"
    assert "Lumen" not in cfg.DB_PATH.parts


def test_corrupt_json_column_does_not_crash_reads():
    _save()
    c = store.conn()
    try:
        c.execute("UPDATE resumes SET layout_json = ? WHERE slug = ?", ("{broken", SLUG))
        c.commit()
    finally:
        c.close()
    assert store.get_resume(SLUG)["layout"] == {}
