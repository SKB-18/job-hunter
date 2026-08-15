"""PhD-titled and non-full-time postings must never reach the board.

Both leaked in production. The PhD title check existed but was unreachable, and
there was no employment-type check of any kind.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import filter_jobs as F  # noqa: E402


# ── the title decides, whatever the body hedges ──────────────────────
def test_phd_in_title_is_barred_even_when_the_body_hedges():
    """The exact bug: a hedge in the body rescued a PhD-titled role.

    _PHD_SOFTENED matched "MS or PhD preferred" further down the posting and
    returned False before the title was ever consulted, so all four PhD-titled
    rows in the store evaluated as reachable.
    """
    body = (
        "About the role. We work on large models.\n"
        "Qualifications:\n"
        "- MS or PhD preferred in a related field\n"
    )
    assert F.requires_phd_only("PhD Machine Learning/AI Researcher", body)
    assert F.requires_phd_only("Systems PhD - Software Engineer", body)


def test_postdoc_title_is_barred():
    # A postdoc follows a doctorate by definition, and the title never says PhD.
    assert F.requires_phd_only(
        "Postdoctoral Researcher, Real-Time Generative AI", "Join our team."
    )


# ── the body is read from the required section only ──────────────────
def test_phd_in_a_founder_biography_is_not_a_requirement():
    # MeshyAI's posting was flagged on its founder's CV.
    body = (
        "Requirements:\n- 2+ years building backend services\n"
        "About us: Founder and CEO Ethan earned his Ph.D. in graphics from MIT."
    )
    assert not F.requires_phd_only("AI Infrastructure Engineer", body)


def test_phd_under_a_preferred_heading_is_reachable():
    body = (
        "Required Qualifications\n- BS in Computer Science\n"
        "The Extras That Set You Apart\n"
        "- Ph.D. in Computer Science, Engineering, or a related field\n"
    )
    assert not F.requires_phd_only("Robotics AI Engineer", body)


def test_phd_required_in_the_required_section_is_barred():
    body = "Required Qualifications\n- A PhD in machine learning is required.\n"
    assert F.requires_phd_only("Research Engineer", body)


def test_bachelors_or_phd_stays_reachable():
    # The floor rule: the lowest acceptable degree is what gates the posting.
    body = "REQUIREMENTS\n- Bachelor's, Master's, or Ph.D in a technical field\n"
    assert not F.requires_phd_only("AI Inference Engineer", body)


# ── employment type ──────────────────────────────────────────────────
def test_interns_and_part_time_are_dropped():
    assert F.is_not_full_time("Software Engineering Intern", "")
    assert F.is_not_full_time("Data Science Co-Op", "")
    assert F.is_not_full_time(
        "Part-Time Student Worker - Hardware Software Integration Engineer", ""
    )
    assert F.is_not_full_time("Student Contract Worker - Data Analyst (Part-time)", "")


def test_contract_roles_are_kept():
    """Contract is full-time work and a real route in - it is not the bar."""
    assert not F.is_not_full_time("Service Reliability Engineer I (Contract)", "")
    assert not F.is_not_full_time("AWS Cloud Engineer - W2 Only", "")
    assert not F.is_not_full_time(
        "Information Security Engineer (W2 Contract only/ No 3rd Parties)", ""
    )


def test_an_explicit_full_time_marker_beats_student_phrasing():
    assert not F.is_not_full_time(
        "Student Contract Worker System Test Engineer (Full-time)", ""
    )


def test_a_declared_part_time_body_is_dropped():
    assert F.is_not_full_time(
        "Software Engineer", "Employment Type: Part-time\nHours: 20 hours per week"
    )


def test_a_company_mentioning_its_internship_programme_is_kept():
    """Body mentions need an explicit declaration, not a passing reference."""
    body = (
        "Full-time role on the platform team.\n"
        "We also run a summer internship programme for students."
    )
    assert not F.is_not_full_time("Backend Engineer", body)
