"""The review packet is what you paste into Claude Code to write the assessment."""
from __future__ import annotations

import pytest

from lumen_bridge import config as cfg
from lumen_bridge import emitter, review_packet, store
from lumen_bridge.tests import fixtures as fx

SLUG = "PyTest_PacketProbe"


@pytest.fixture
def built(tmp_path):
    yaml_path = tmp_path / "resume.yaml"
    yaml_path.write_text(emitter.build_yaml(fx.VALID_CONTENT, fx.JOB, 8.2, 1.4), encoding="utf-8")
    store.save_resume(
        SLUG, fx.JOB,
        yaml_path=yaml_path, pdf_path=tmp_path / "resume.pdf",
        content=fx.VALID_CONTENT, match_score=93.0,
        assessment={
            "overall_match": 93,
            "required": [{"item": "Python, Go or C++", "verdict": "met", "evidence": "Skills"},
                         {"item": "Kubernetes", "verdict": "missing", "evidence": "nothing"}],
            "preferred": [], "strengths": [], "gaps": [],
            "unsubstantiated_claims": [], "hedge_phrases": [],
        },
        layout={"pages": 2, "page1_fill": 97.4, "font_pt": 8.2},
    )
    yield
    c = store.conn()
    try:
        c.execute("DELETE FROM resumes WHERE slug = ?", (SLUG,))
        c.execute("DELETE FROM revisions WHERE slug = ?", (SLUG,))
        c.commit()
    finally:
        c.close()


def test_unknown_slug_raises(built):
    with pytest.raises(review_packet.UnknownResume):
        review_packet.build("PyTest_NeverBuilt")


def test_packet_carries_the_job_description(built):
    assert fx.JOB["description"].splitlines()[0] in review_packet.build(SLUG)


def test_packet_carries_the_resume_body(built):
    packet = review_packet.build(SLUG)
    assert "TritonKernels" in packet
    assert "professional experience:" in packet


def test_packet_carries_the_machine_assessment(built):
    packet = review_packet.build(SLUG)
    assert "Kubernetes" in packet and "[missing]" in packet


def test_packet_states_the_thresholds_and_layout(built):
    """The reviewer must know a build lands at ~85% and their review lifts it.

    Otherwise an 83% packet reads as a failure and invites "cut it down"
    feedback, when the whole point of the assessment is to raise the score.
    """
    packet = review_packet.build(SLUG)
    assert "93%" in packet
    assert f"{cfg.BUILD_TARGET:.0f}%" in packet
    assert f"{cfg.MATCH_FLOOR:.0f}% shipping floor" in packet
    assert f"target {cfg.MATCH_TARGET:.0f}%" in packet
    assert "97.4%" in packet


def test_job_description_appears_once_not_twice(built):
    """The JD is already a comment header in the YAML; the packet strips it."""
    first_line = fx.JOB["description"].splitlines()[0]
    assert review_packet.build(SLUG).count(first_line) == 1


def test_packet_explains_what_will_be_refused(built):
    packet = review_packet.build(SLUG)
    assert "refused with a reason" in packet
    assert "achievements section" in packet


def test_packet_includes_revision_history_when_present(built):
    store.log_revision(SLUG, 1, "tighten Employer B", ["led with the p95 result"],
                       [{"suggestion": "drop achievements", "reason": "mandatory"}], 88.0, 93.0)
    packet = review_packet.build(SLUG)
    assert "Revision history" in packet
    assert "led with the p95 result" in packet
    assert "refused: drop achievements" in packet


def test_packet_omits_history_section_when_there_is_none(built):
    assert "Revision history" not in review_packet.build(SLUG)


def test_packet_survives_a_missing_yaml_file(built, tmp_path):
    (tmp_path / "resume.yaml").unlink()
    assert "(missing)" in review_packet.build(SLUG)
