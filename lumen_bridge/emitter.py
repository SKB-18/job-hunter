"""Assemble a rules-compliant RenderCV YAML from model-supplied content.

The output is emitted as text (not yaml.dump) so it matches the hand-written
house format byte-for-byte in the ways the existing workspace tooling depends
on:

  * `check_technically_sound.py` scans for `^\\s{4}(professional experience|
    projects):$` and bullets shaped `^\\s+- "..."$`
  * `sort_projects_by_date.py` splits on `^      - name:` and expects the
    projects block to be followed by `\\n    skills:` or `\\n    achievements:`

Emitting through yaml.dump would break both.
"""
from __future__ import annotations

import textwrap
from typing import Any

from . import base_profile as bp
from . import config as cfg

SECTION_ORDER = [
    "Summary",
    "education",
    "skills",
    "professional experience",
    "projects",
    "achievements",
]


def q(text: str) -> str:
    """Double-quoted YAML scalar."""
    s = str(text).replace("\\", "\\\\").replace('"', '\\"')
    s = s.replace("\n", " ").replace("\r", " ")
    while "  " in s:
        s = s.replace("  ", " ")
    return f'"{s.strip()}"'


def jd_header(job: dict) -> str:
    """The full job description as YAML comments above `cv:` (mandatory)."""
    lines: list[str] = []
    meta = [
        ("Role", job.get("title", "")),
        ("Company", job.get("company", "")),
        ("Location", job.get("location", "")),
        ("Source", job.get("url", "")),
    ]
    for label, value in meta:
        if value:
            lines.append(f"# {label}: {value}")
    lines.append("#")
    lines.append("# ── Job description (verbatim) ──")
    description = (job.get("description") or "").strip()
    for para in description.splitlines():
        para = para.rstrip()
        if not para:
            lines.append("#")
            continue
        for wrapped in textwrap.wrap(para, width=76) or [""]:
            lines.append(f"# {wrapped}")
    return "\n".join(lines)


def _design_block(font_pt: float, entry_ratio: float, compression: int = 0) -> str:
    """Design block with the spacing hierarchy satisfied by construction.

    wrapped-line gap = leading * font_pt
    bullet gap       = BULLET_RATIO * wrapped-line gap   (15-25% larger)
    entry gap        = entry_ratio * bullet gap          (larger than bullet)

    `compression` selects a rung of the overflow ladder (margins, then header
    spacing, then font floor). The ratios above hold at every rung, so a
    compressed resume is tighter but never inconsistent.
    """
    level = cfg.COMPRESSION_LEVELS[compression]
    leading = level["leading_em"]
    wrapped_pt = leading * font_pt
    bullet_pt = cfg.BULLET_RATIO * wrapped_pt
    bullet_cm = bullet_pt / cfg.PT_PER_CM
    entry_em = (entry_ratio * bullet_pt) / font_pt

    d = cfg.DESIGN_FIXED
    p, c, h, s, e, hl = (
        d["page"], d["colors"], d["header"],
        d["section_titles"], d["entries"], d["highlights"],
    )
    return f"""design:
  theme: {d["theme"]}
  page:
    size: {p["size"]}
    top_margin: {level["top_margin"]}
    bottom_margin: {level["bottom_margin"]}
    left_margin: {level["left_margin"]}
    right_margin: {level["right_margin"]}
    show_last_updated_date: false
  colors:
    text: {c["text"]}
    name: {c["name"]}
    connections: {c["connections"]}
    section_titles: {c["section_titles"]}
    links: {c["links"]}
    last_updated_date_and_page_numbering: {c["last_updated_date_and_page_numbering"]}
  text:
    font_family: {d["text"]["font_family"]}
    font_size: {font_pt:.2f}pt
    leading: {leading:.3f}em
    alignment: {d["text"]["alignment"]}
    date_and_location_column_alignment: {d["text"]["date_and_location_column_alignment"]}
  header:
    alignment: {h["alignment"]}
    name_font_family: {h["name_font_family"]}
    name_font_size: {h["name_font_size"]}
    name_bold: true
    connections_font_family: {h["connections_font_family"]}
    use_icons_for_connections: false
    use_urls_as_placeholders_for_connections: false
    separator_between_connections: "{h["separator_between_connections"]}"
    horizontal_space_between_connections: {h["horizontal_space_between_connections"]}
    vertical_space_between_name_and_connections: {level["name_to_connections"]}
    vertical_space_between_connections_and_first_section: {level["connections_to_first_section"]}
  section_titles:
    type: {s["type"]}
    font_family: {s["font_family"]}
    font_size: {s["font_size"]}
    bold: true
    line_thickness: {s["line_thickness"]}
    vertical_space_above: {level["section_space_above"]}
    vertical_space_below: {level["section_space_below"]}
  links:
    underline: false
    use_external_link_icon: false
  entries:
    date_and_location_width: {e["date_and_location_width"]}
    left_and_right_margin: {e["left_and_right_margin"]}
    horizontal_space_between_columns: {e["horizontal_space_between_columns"]}
    vertical_space_between_entries: {entry_em:.3f}em
    allow_page_break_in_entries: true
    short_second_row: false
  highlights:
    bullet: "{hl["bullet"]}"
    left_margin: {hl["left_margin"]}
    top_margin: {level["highlights_top_margin"]}
    vertical_space_between_highlights: {bullet_cm:.4f}cm
    horizontal_space_between_bullet_and_highlight: {hl["horizontal_space_between_bullet_and_highlight"]}
    summary_left_margin: {hl["summary_left_margin"]}
  entry_types:
    education_entry:
      degree_column_template: null
      main_column_first_row_template: "**DEGREE** - **INSTITUTION**\\n\\nAREA | LOCATION"
      main_column_second_row_template: "HIGHLIGHTS"
      date_and_location_column_template: "DATE"
"""


def _locale_block() -> str:
    lo = bp.LOCALE
    months = ", ".join(lo["abbreviations_for_months"])
    return f"""locale:
  language: {lo["language"]}
  present: "{lo["present"]}"
  date_template: "{lo["date_template"]}"
  to: "{lo["to"]}"
  abbreviations_for_months: [{months}]
"""


def spacing_report(font_pt: float, entry_ratio: float, compression: int = 0) -> dict:
    """The mandatory pre-delivery spacing math, in points."""
    level = cfg.COMPRESSION_LEVELS[compression]
    wrapped = level["leading_em"] * font_pt
    bullet = cfg.BULLET_RATIO * wrapped
    entry = entry_ratio * bullet
    title = float(level["section_space_above"].rstrip("cm"))
    return {
        "font_pt": font_pt,
        "compression": compression,
        "compression_label": level["label"],
        "wrapped_line_gap_pt": round(wrapped, 4),
        "bullet_gap_pt": round(bullet, 4),
        "bullet_vs_wrapped_pct": round((bullet / wrapped - 1) * 100, 2),
        "entry_gap_pt": round(entry, 4),
        "entry_vs_bullet_pct": round((entry / bullet - 1) * 100, 2),
        "section_title_gap_pt": round(title * cfg.PT_PER_CM, 4),
    }


OUTPUT_FOLDER_KEY = "output_folder_name"
DEFAULT_OUTPUT_FOLDER = "rendercv_output/resumes"

# A resume must still render when the model's content is incomplete, so the
# caller can see the rendered result alongside the reported rule violations
# rather than a KeyError traceback.
_PLACEHOLDER_SUMMARY = "Engineer."
_PLACEHOLDER_SKILL = {"label": "AI Tooling", "details": "Claude Code, Cursor"}


def build_yaml(content: dict[str, Any], job: dict,
               font_pt: float, entry_ratio: float,
               output_folder: str = DEFAULT_OUTPUT_FOLDER,
               compression: int = 0) -> str:
    """content -> full YAML document text."""
    content = {
        "summary": content.get("summary") or _PLACEHOLDER_SUMMARY,
        "education_highlights": content.get("education_highlights") or {},
        "skills": content.get("skills") or [_PLACEHOLDER_SKILL],
        "experience": content.get("experience") or [],
        "projects": content.get("projects") or [],
        "achievements": content.get("achievements") or [],
    }
    out: list[str] = [jd_header(job), "", "cv:"]

    c = bp.CONTACT
    out.append(f"  name: {c['name']}")
    out.append(f"  location: {c['location']}")
    out.append(f"  email: {c['email']}")
    out.append(f"  phone: {q(c['phone'])}")
    out.append("  social_networks:")
    for sn in c["social_networks"]:
        out.append(f"    - network: {sn['network']}")
        out.append(f"      username: {sn['username']}")
    out.append("")
    out.append("  sections:")

    # ── Summary ─────────────────────────────────────────────────────
    out.append("    Summary:")
    out.append(f"      - {q(content['summary'])}")
    out.append("")

    # ── education (fixed institutions/dates) ────────────────────────
    out.append("    education:")
    edu_highlights = content.get("education_highlights") or {}
    for entry in bp.EDUCATION:
        out.append(f"      - institution: {entry['institution']}")
        out.append(f"        area: {q(entry['area'])}")
        out.append(f"        degree: {entry['degree']}")
        out.append(f"        start_date: {entry['start_date']}")
        out.append(f"        end_date: {entry['end_date']}")
        out.append(f"        location: {entry['location']}")
        hl = edu_highlights.get(entry["institution"]) or entry["default_highlight"]
        out.append("        highlights:")
        out.append(f"          - {q(hl)}")
    out.append("")

    # ── skills ──────────────────────────────────────────────────────
    out.append("    skills:")
    for row in content["skills"]:
        # Quoted: a label or details containing ": " would otherwise be parsed
        # as a nested mapping and break the document.
        out.append(f"      - label: {q(row.get('label') or 'Skills')}")
        out.append(f"        details: {q(row.get('details', ''))}")
    out.append("")

    # ── professional experience (fixed companies/dates/order) ───────
    out.append("    professional experience:")
    supplied = {
        e["company"]: e for e in content["experience"]
        if isinstance(e, dict) and e.get("company")
    }
    for i, frame in enumerate(bp.EXPERIENCE):
        given = supplied.get(frame["company"], {})
        position = given.get("position") or frame["default_position"]
        out.append(f"      - company: {frame['company']}")
        out.append(f"        position: {q(position)}")
        out.append(f"        start_date: {frame['start_date']}")
        out.append(f"        end_date: {frame['end_date']}")
        out.append(f"        location: {frame['location']}")
        out.append("        highlights:")
        for h in given.get("highlights", []):
            out.append(f"          - {q(h)}")
        if i < len(bp.EXPERIENCE) - 1:
            out.append("")
    out.append("")

    # ── projects ────────────────────────────────────────────────────
    out.append("    projects:")
    projects = content["projects"]
    for i, proj in enumerate(projects):
        out.append(f"      - name: {q(proj.get('name', 'Project'))}")
        out.append(f"        start_date: {proj.get('start_date', '2025-01')}")
        out.append(f"        end_date: {proj.get('end_date', '2025-06')}")
        out.append(f"        location: {q(proj.get('location', 'Graduate project'))}")
        out.append("        highlights:")
        for h in proj.get("highlights") or []:
            out.append(f"          - {q(h)}")
        if i < len(projects) - 1:
            out.append("")
    out.append("")

    # ── achievements (role-specific first, verbatim two last) ───────
    out.append("    achievements:")
    for a in content.get("achievements", []):
        out.append(f"      - bullet: {q(a)}")
    for a in bp.ACHIEVEMENTS_VERBATIM:
        out.append(f"      - bullet: {q(a)}")
    out.append("")

    out.append(_locale_block())
    out.append(_design_block(font_pt, entry_ratio, compression))
    out.append("rendercv_settings:")
    out.append("  render_command:")
    out.append(f"    {OUTPUT_FOLDER_KEY}: {output_folder}")
    out.append("")

    return "\n".join(out)
