"""Targeted edits against an existing resume.

A revision must FIX the resume that already exists, not rewrite it. Asking the
model for a fresh content object made every bullet a candidate for silent drift:
wording the reviewer never mentioned would come back subtly changed, and there
was no way to tell an intentional fix from an accidental rewrite.

So the model returns edit operations instead, and Python applies them. Anything
the reviewer did not touch stays byte-identical, and the caller gets a real diff
of what changed.

Operations are refused - never silently dropped - when they would break the
rulebook: removing a core project, taking projects below six, or emptying a
section the rules require.
"""
from __future__ import annotations

import copy
from typing import Any

from . import config as cfg

OPS = {
    "replace_summary",
    "replace_position",
    "replace_experience_bullet",
    "add_experience_bullet",
    "replace_project_bullet",
    "add_project_bullet",
    "replace_project",
    "replace_skill_row",
    "add_skill_row",
    "remove_skill_row",
    "replace_achievement",
    "add_achievement",
    "replace_education_highlight",
}

# Role-specific achievements only; the Academic/Sports pair is appended by the
# emitter and never lives in the content object.
MAX_ACHIEVEMENTS = 3


class Refusal(Exception):
    """An edit that would break the rulebook."""


def _find_project(content: dict, name: str) -> int:
    """Index of the project whose name best matches `name`."""
    wanted = str(name or "").strip().lower()
    if not wanted:
        raise Refusal("no project name given")
    projects = content.get("projects") or []
    for i, p in enumerate(projects):
        if str(p.get("name", "")).strip().lower() == wanted:
            return i
    for i, p in enumerate(projects):                       # fall back to prefix
        if wanted in str(p.get("name", "")).strip().lower():
            return i
    raise Refusal(f"no project named {name!r} in this resume")


def _find_experience(content: dict, company: str) -> int:
    wanted = str(company or "").strip().lower()
    for i, e in enumerate(content.get("experience") or []):
        if str(e.get("company", "")).strip().lower() == wanted:
            return i
    raise Refusal(f"no experience entry for {company!r}")


def _is_core(name: str) -> bool:
    return any(c.lower() in str(name).lower() for c in cfg.CORE_PROJECTS)


def _bullets_bounds(project_name: str) -> tuple[int, int]:
    return cfg.CORE_BULLETS if _is_core(project_name) else cfg.ALIGNED_BULLETS


def apply_edits(content: dict, edits: list[dict]) -> tuple[dict, list[str], list[dict]]:
    """Apply `edits` to a copy of `content`.

    Returns (new_content, changes, refusals) where `changes` describes what
    actually moved and `refusals` records operations that were rejected.
    """
    out = copy.deepcopy(content)
    changes: list[str] = []
    refusals: list[dict] = []

    for raw in edits or []:
        if not isinstance(raw, dict):
            refusals.append({"edit": str(raw)[:120], "reason": "not an object"})
            continue
        op = str(raw.get("op", "")).strip()
        if op not in OPS:
            refusals.append({"edit": op or str(raw)[:80],
                             "reason": f"unknown operation; expected one of {sorted(OPS)}"})
            continue
        try:
            changes.append(_apply_one(out, op, raw))
        except Refusal as exc:
            refusals.append({"edit": _describe(op, raw), "reason": str(exc)})

    return out, [c for c in changes if c], refusals


def _describe(op: str, edit: dict) -> str:
    target = edit.get("project") or edit.get("company") or edit.get("label") or ""
    index = edit.get("index")
    suffix = f" [{target}]" if target else ""
    suffix += f" #{index}" if index is not None else ""
    return f"{op}{suffix}"


def _text(edit: dict, key: str = "value") -> str:
    value = edit.get(key)
    if not isinstance(value, str) or not value.strip():
        raise Refusal(f"{key!r} must be a non-empty string")
    return value.strip()


def _apply_one(content: dict, op: str, edit: dict) -> str:
    # ── summary ─────────────────────────────────────────────────────
    if op == "replace_summary":
        content["summary"] = _text(edit)
        return "Summary rewritten"

    # ── experience ──────────────────────────────────────────────────
    if op == "replace_position":
        i = _find_experience(content, edit.get("company"))
        value = _text(edit)
        company = content["experience"][i]["company"]
        if company == "Pennsylvania State University" and "Research Assistant" not in value:
            raise Refusal("Employer A's title must keep 'Research Assistant'")
        if company == "Perspect AI" and "Intern" not in value:
            raise Refusal("Perspect AI's title must retain 'Intern'")
        content["experience"][i]["position"] = value
        return f"{company}: title -> {value!r}"

    if op in ("replace_experience_bullet", "add_experience_bullet"):
        i = _find_experience(content, edit.get("company"))
        entry = content["experience"][i]
        bullets = entry.setdefault("highlights", [])
        value = _text(edit)
        lo, hi = cfg.EXPERIENCE_BULLETS
        if op == "add_experience_bullet":
            if len(bullets) >= hi:
                raise Refusal(
                    f"{entry['company']} already has {len(bullets)} bullets; the cap is {hi}. "
                    "Replace one instead of adding."
                )
            bullets.append(value)
            return f"{entry['company']}: bullet added"
        idx = _index(edit, len(bullets), f"{entry['company']} bullets")
        bullets[idx] = value
        return f"{entry['company']}: bullet {idx + 1} rewritten"

    # ── projects ────────────────────────────────────────────────────
    if op in ("replace_project_bullet", "add_project_bullet"):
        i = _find_project(content, edit.get("project"))
        project = content["projects"][i]
        bullets = project.setdefault("highlights", [])
        value = _text(edit)
        lo, hi = _bullets_bounds(project.get("name", ""))
        if op == "add_project_bullet":
            if len(bullets) >= hi:
                raise Refusal(
                    f"{project['name']} already has {len(bullets)} bullets; the cap is {hi}."
                )
            bullets.append(value)
            return f"{project['name']}: bullet added"
        idx = _index(edit, len(bullets), f"{project['name']} bullets")
        if idx == 0:
            # The opener explains what the project is; it may be improved but a
            # replacement that drops the project name is not an improvement.
            stem = str(project.get("name", "")).split()[0].strip("-:")
            if stem and stem.lower() not in value.lower():
                raise Refusal(
                    f"the first bullet must still name and explain {project['name']}"
                )
        bullets[idx] = value
        return f"{project['name']}: bullet {idx + 1} rewritten"

    if op == "replace_project":
        i = _find_project(content, edit.get("project"))
        old = content["projects"][i]
        new = edit.get("value")
        if not isinstance(new, dict):
            raise Refusal("'value' must be a full project object")
        if _is_core(old.get("name", "")) and not _is_core(new.get("name", "")):
            raise Refusal(
                f"{old['name']} is a core project and can never be replaced or dropped"
            )
        merged = {**old, **{k: v for k, v in new.items() if v}}
        content["projects"][i] = merged
        return f"{old['name']} replaced with {merged.get('name', '?')}"

    # ── skills ──────────────────────────────────────────────────────
    if op == "replace_skill_row":
        label = str(edit.get("label", "")).strip().lower()
        for row in content.get("skills") or []:
            if str(row.get("label", "")).strip().lower() == label:
                if "details" in edit:
                    row["details"] = _text(edit, "details")
                if edit.get("new_label"):
                    row["label"] = str(edit["new_label"]).strip()
                return f"Skills row {row['label']!r} updated"
        raise Refusal(f"no skills row labelled {edit.get('label')!r}")

    if op == "add_skill_row":
        rows = content.setdefault("skills", [])
        if len(rows) >= 8:
            raise Refusal("skills already has 8 rows; replace one instead of adding")
        rows.append({"label": str(edit.get("label", "")).strip() or "Skills",
                     "details": _text(edit, "details")})
        return f"Skills row {rows[-1]['label']!r} added"

    if op == "remove_skill_row":
        rows = content.get("skills") or []
        label = str(edit.get("label", "")).strip().lower()
        if "ai tool" in label:
            raise Refusal("the AI tooling row is mandatory on every resume")
        if len(rows) <= 4:
            raise Refusal("skills would drop below the 4-row minimum")
        for i, row in enumerate(rows):
            if str(row.get("label", "")).strip().lower() == label:
                rows.pop(i)
                return f"Skills row {edit.get('label')!r} removed"
        raise Refusal(f"no skills row labelled {edit.get('label')!r}")

    # ── achievements / education ────────────────────────────────────
    if op == "replace_achievement":
        items = content.setdefault("achievements", [])
        if not items:
            raise Refusal(
                "this resume has no role-specific achievements yet; "
                "use add_achievement instead of replace_achievement"
            )
        idx = _index(edit, len(items), "achievements")
        items[idx] = _text(edit)
        return f"Achievement {idx + 1} rewritten"

    if op == "add_achievement":
        items = content.setdefault("achievements", [])
        if len(items) >= MAX_ACHIEVEMENTS:
            raise Refusal(
                f"achievements already has {len(items)} role-specific bullets; "
                f"the cap is {MAX_ACHIEVEMENTS}. Replace one instead of adding."
            )
        items.append(_text(edit))
        return f"Achievement {len(items)} added"

    if op == "replace_education_highlight":
        institution = str(edit.get("institution", "")).strip()
        if not institution:
            raise Refusal("'institution' is required")
        content.setdefault("education_highlights", {})[institution] = _text(edit)
        return f"{institution}: coursework line updated"

    raise Refusal(f"operation {op!r} is not implemented")


def _index(edit: dict, length: int, what: str) -> int:
    """1-based index from the model, validated against the real list length."""
    raw = edit.get("index")
    if raw is None:
        raise Refusal(f"'index' is required when replacing one of the {what}")
    try:
        idx = int(raw) - 1
    except (TypeError, ValueError):
        raise Refusal(f"'index' must be a number, got {raw!r}")
    if not 0 <= idx < length:
        hint = ""
        if str(raw).strip() == "0":
            # A 0 means the model numbered from the JSON array, which is 0-based.
            hint = " -- `index` is 1-based, so the first item is index 1, not 0"
        raise Refusal(
            f"index {raw} is out of range; {what} has {length} item(s){hint}"
        )
    return idx


def diff_summary(before: dict, after: dict) -> dict:
    """What actually changed between two content objects.

    Used to prove a revision was surgical: anything the reviewer did not raise
    should show up as untouched.
    """
    changed: list[str] = []
    untouched = 0

    if before.get("summary") != after.get("summary"):
        changed.append("summary")

    for i, (b, a) in enumerate(zip(before.get("experience") or [],
                                   after.get("experience") or [])):
        company = a.get("company", f"experience {i}")
        if b.get("position") != a.get("position"):
            changed.append(f"{company}: position")
        for j, (bb, ab) in enumerate(zip(b.get("highlights") or [], a.get("highlights") or []), 1):
            if bb != ab:
                changed.append(f"{company}: bullet {j}")
            else:
                untouched += 1

    before_projects = {p.get("name"): p for p in before.get("projects") or []}
    for a in after.get("projects") or []:
        b = before_projects.get(a.get("name"))
        if b is None:
            changed.append(f"project {a.get('name')}: new")
            continue
        for j, (bb, ab) in enumerate(zip(b.get("highlights") or [], a.get("highlights") or []), 1):
            if bb != ab:
                changed.append(f"{a.get('name')}: bullet {j}")
            else:
                untouched += 1

    before_skills = {r.get("label"): r.get("details") for r in before.get("skills") or []}
    for row in after.get("skills") or []:
        if before_skills.get(row.get("label")) != row.get("details"):
            changed.append(f"skills: {row.get('label')}")

    for i, (b, a) in enumerate(zip(before.get("achievements") or [],
                                   after.get("achievements") or []), 1):
        if b != a:
            changed.append(f"achievement {i}")

    return {"changed": changed, "bullets_untouched": untouched}
