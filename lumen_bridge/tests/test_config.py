"""Paths and credential detection."""
from __future__ import annotations

import pytest

from lumen_bridge import config as cfg


# ── paths point at the workspace, not at Lumen ──────────────────────
def test_yaml_output_is_the_workspace_resumes_folder():
    assert cfg.RESUMES_DIR == cfg.WORKSPACE / "resumes"


def test_pdf_output_is_the_workspace_rendercv_folder():
    assert cfg.PDF_DIR == cfg.WORKSPACE / "rendercv_output" / "resumes"


def test_naming_matches_the_hand_built_convention():
    assert cfg.YAML_NAME.format(slug="Quora_MLPlatform") == "Candidate_Name_Quora_MLPlatform_CV.yaml"
    assert cfg.PDF_NAME.format(slug="Quora_MLPlatform") == "Candidate_Name_Quora_MLPlatform_CV.pdf"


def test_workspace_tooling_is_where_we_expect():
    assert cfg.SOUNDNESS_CHECKER.name == "check_technically_sound.py"
    assert cfg.PROJECT_SORTER.name == "sort_projects_by_date.py"
    assert cfg.SOUNDNESS_CHECKER.exists() and cfg.PROJECT_SORTER.exists()


def test_lumen_is_a_subfolder_of_the_workspace():
    assert cfg.LUMEN_DIR == cfg.WORKSPACE / "Lumen"


# ── gate values match AGENTS.md ─────────────────────────────────────
def test_gate_thresholds():
    assert (cfg.PAGE1_FILL_MIN, cfg.PAGE1_FILL_MAX) == (90.0, 99.0)
    assert cfg.MAX_PAGES == 2
    assert cfg.MATCH_FLOOR == 90.0 and cfg.MATCH_TARGET == 95.0
    assert cfg.PROJECT_COUNT == 6
    assert cfg.CORE_PROJECTS == ("Healthonyx", "Causica")
    assert cfg.EXPERIENCE_BULLETS == (4, 5)
    # House standard is 6 bullets on every project; 5 is a floor, not a target.
    assert cfg.PROJECT_BULLET_TARGET == 6
    assert cfg.CORE_BULLETS == (5, 6)
    assert cfg.ALIGNED_BULLETS == (5, 6)
    assert cfg.SYNTHETIC_DATE_CEILING == "2026-01"


def test_design_is_locked_to_full_black():
    for key in ("text", "name", "connections", "section_titles", "links"):
        assert cfg.DESIGN_FIXED["colors"][key] == "rgb(0, 0, 0)"


# ── placeholder credentials count as unset ──────────────────────────
@pytest.mark.parametrize("value", [
    None, "", "   ", "YOUR_DEPLOYMENT_NAME",
    "https://YOUR_RESOURCE.openai.azure.com",
])
def test_placeholders_are_not_treated_as_configured(value):
    assert cfg._real(value) is None


@pytest.mark.parametrize("value", [
    "gpt-4o", "https://real-resource.openai.azure.com", "abc123key",
])
def test_real_values_pass_through(value):
    assert cfg._real(value) == value


def test_azure_settings_reports_placeholders_as_missing(monkeypatch, tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(
        "azure_openai:\n"
        "  endpoint: https://YOUR_RESOURCE.openai.azure.com\n"
        "  deployment: YOUR_DEPLOYMENT_NAME\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(cfg, "LUMEN_CONFIG", config)
    monkeypatch.setattr(cfg, "LUMEN_ENV", tmp_path / ".env")
    monkeypatch.delenv("AZURE_OPENAI_API_KEY", raising=False)

    settings = cfg.azure_settings()
    assert settings["endpoint"] is None
    assert settings["deployment"] is None
    assert settings["api_key"] is None


def test_azure_settings_reads_real_values(monkeypatch, tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(
        "azure_openai:\n"
        "  endpoint: https://real.openai.azure.com\n"
        "  deployment: gpt-4o\n"
        "  api_version: 2025-03-01-preview\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(cfg, "LUMEN_CONFIG", config)
    monkeypatch.setattr(cfg, "LUMEN_ENV", tmp_path / ".env")
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "sk-test")

    settings = cfg.azure_settings()
    assert settings["endpoint"] == "https://real.openai.azure.com"
    assert settings["deployment"] == "gpt-4o"
    assert settings["api_key"] == "sk-test"
    assert settings["api_version"] == "2025-03-01-preview"


def test_azure_settings_survives_a_missing_config(monkeypatch, tmp_path):
    monkeypatch.setattr(cfg, "LUMEN_CONFIG", tmp_path / "nope.yaml")
    monkeypatch.setattr(cfg, "LUMEN_ENV", tmp_path / ".env")
    assert cfg.azure_settings()["endpoint"] is None


# ── the rendercv theme patch this workspace depends on ──────────────
def test_doctor_detects_an_unpatched_engineeringclassic_theme(tmp_path, monkeypatch):
    """rendercv ships a Typst comparison that breaks every render.

    The working install was hand-patched; a pip reinstall reverts it and the
    failure surfaces as a misleading "content does not fit 2 pages".
    """
    from lumen_bridge import cli

    theme = tmp_path / "Preamble.j2.typ"
    theme.write_text(f"  if {cli.THEME_BROKEN} {{\n", encoding="utf-8")
    monkeypatch.setattr(cli, "_engineeringclassic_preamble", lambda: theme)

    ok, detail = cli._engineeringclassic_theme_status()
    assert ok is False
    assert cli.THEME_FIXED in detail, "the message must state the fix"


def test_doctor_accepts_the_patched_theme(tmp_path, monkeypatch):
    from lumen_bridge import cli

    theme = tmp_path / "Preamble.j2.typ"
    theme.write_text(f"  if {cli.THEME_FIXED} {{\n", encoding="utf-8")
    monkeypatch.setattr(cli, "_engineeringclassic_preamble", lambda: theme)

    ok, _ = cli._engineeringclassic_theme_status()
    assert ok is True


def test_the_installed_theme_is_actually_patched():
    """Guards the real install: if this fails, rendering is broken right now."""
    from lumen_bridge import cli

    path = cli._engineeringclassic_preamble()
    if path is None:
        pytest.skip("rendercv not installed")
    assert cli.THEME_BROKEN not in path.read_text(encoding="utf-8", errors="replace")
