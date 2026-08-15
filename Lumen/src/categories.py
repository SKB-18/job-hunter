"""Job category taxonomy: one source of truth for fetching and filtering.

Before this module, `config.yaml` held the search `keywords` used to fetch jobs
while `filter_jobs.py` carried its own hardcoded `TITLE_KEYWORDS` list. The two
never referenced each other, so adding a keyword fetched the jobs and then threw
them away at the filter - selecting a new category silently did nothing.

Now `job_categories.yaml` defines categories, each with subcategories that carry
both the search queries AND the title fragments. Selecting a category selects
every subcategory under it, and both halves of the pipeline read the same thing.
"""
from __future__ import annotations

import os
from functools import lru_cache

import yaml

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TAXONOMY_PATH = os.path.join(BASE_DIR, "job_categories.yaml")
CONFIG_PATH = os.path.join(BASE_DIR, "config.yaml")


@lru_cache(maxsize=1)
def _taxonomy() -> dict:
    if not os.path.exists(TAXONOMY_PATH):
        return {"categories": {}, "always_allow_titles": []}
    with open(TAXONOMY_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def reload() -> None:
    """Forget the cached taxonomy (used after the UI edits selections)."""
    _taxonomy.cache_clear()


def all_categories() -> dict:
    return _taxonomy().get("categories", {}) or {}


def catalog() -> list[dict]:
    """The taxonomy as a UI-friendly list."""
    out = []
    for key, cat in all_categories().items():
        out.append({
            "key": key,
            "label": cat.get("label", key),
            "subcategories": [
                {
                    "key": sub_key,
                    "label": sub.get("label", sub_key),
                    "search": list(sub.get("search") or []),
                    "titles": list(sub.get("titles") or []),
                }
                for sub_key, sub in (cat.get("subcategories") or {}).items()
            ],
        })
    return out


def _load_config() -> dict:
    if not os.path.exists(CONFIG_PATH):
        return {}
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def selected_subcategories(config: dict | None = None) -> list[tuple[str, str, dict]]:
    """Resolve the selection into (category_key, subcategory_key, subcategory).

    Selecting a category expands to every subcategory beneath it, which is the
    behaviour the taxonomy exists for. `job_subcategories` narrows further.
    Selecting nothing means everything.
    """
    config = config if config is not None else _load_config()
    categories = all_categories()

    wanted_cats = [str(c).strip() for c in (config.get("job_categories") or []) if str(c).strip()]
    wanted_subs = {str(s).strip() for s in (config.get("job_subcategories") or []) if str(s).strip()}

    if not wanted_cats and not wanted_subs:
        wanted_cats = list(categories)

    resolved: list[tuple[str, str, dict]] = []
    seen: set[tuple[str, str]] = set()

    for cat_key in wanted_cats:
        cat = categories.get(cat_key)
        if not cat:
            continue
        for sub_key, sub in (cat.get("subcategories") or {}).items():
            if wanted_subs and sub_key not in wanted_subs:
                continue
            if (cat_key, sub_key) not in seen:
                seen.add((cat_key, sub_key))
                resolved.append((cat_key, sub_key, sub))

    # Subcategories named directly, even when their parent was not selected.
    for sub_name in wanted_subs:
        for cat_key, cat in categories.items():
            sub = (cat.get("subcategories") or {}).get(sub_name)
            if sub and (cat_key, sub_name) not in seen:
                seen.add((cat_key, sub_name))
                resolved.append((cat_key, sub_name, sub))

    return resolved


def search_keywords(config: dict | None = None) -> list[str]:
    """Search queries for the selected categories, plus any manual keywords."""
    config = config if config is not None else _load_config()
    out: list[str] = []
    for _, _, sub in selected_subcategories(config):
        out.extend(sub.get("search") or [])
    # Hand-written keywords in config.yaml still apply, on top of the taxonomy.
    out.extend(config.get("keywords") or [])

    deduped, seen = [], set()
    for kw in out:
        key = str(kw).strip().lower()
        if key and key not in seen:
            seen.add(key)
            deduped.append(str(kw).strip())
    return deduped


def broad_search_keywords(config: dict | None = None, limit: int = 12) -> list[str]:
    """A small, deliberately diverse subset of `search_keywords`.

    Keyword-driven sources (LinkedIn, Adzuna) cost one network round trip per
    query, so feeding them all ~123 taxonomy phrases is what turned a fetch into
    a two-hour job. The board APIs do not have this problem - they return a whole
    company's postings in one call and match titles locally - so only these two
    need a cap.

    Taking the first N of `search_keywords` would take them all from whichever
    category happens to sort first, so this walks the selected subcategories
    round-robin and takes their broadest (first) query before anyone's second.
    A `security` selection therefore still reaches LinkedIn even when
    `software_engineering` contributes 40 phrases ahead of it.
    """
    config = config if config is not None else _load_config()
    per_sub: list[list[str]] = []
    for _, _, sub in selected_subcategories(config):
        queries = [str(q).strip() for q in (sub.get("search") or []) if str(q).strip()]
        if queries:
            per_sub.append(queries)

    out: list[str] = []
    seen: set[str] = set()
    depth = 0
    while per_sub and len(out) < limit:
        progressed = False
        for queries in per_sub:
            if depth >= len(queries):
                continue
            progressed = True
            kw = queries[depth]
            if kw.lower() not in seen:
                seen.add(kw.lower())
                out.append(kw)
                if len(out) >= limit:
                    break
        if not progressed:
            break
        depth += 1

    # Hand-written keywords are explicit intent, so they are never capped away.
    for kw in (config.get("keywords") or []):
        kw = str(kw).strip()
        if kw and kw.lower() not in seen:
            seen.add(kw.lower())
            out.append(kw)

    return out


def title_keywords(config: dict | None = None) -> list[str]:
    """Title fragments a job must contain to survive filtering."""
    config = config if config is not None else _load_config()
    out: list[str] = []
    for _, _, sub in selected_subcategories(config):
        out.extend(sub.get("titles") or [])
    out.extend(_taxonomy().get("always_allow_titles") or [])
    out.extend(config.get("extra_title_keywords") or [])

    deduped, seen = [], set()
    for kw in out:
        key = str(kw).strip().lower()
        if key and key not in seen:
            seen.add(key)
            deduped.append(key)
    return deduped


def summary(config: dict | None = None) -> dict:
    """What the current selection resolves to - shown in the UI and CLI."""
    config = config if config is not None else _load_config()
    resolved = selected_subcategories(config)
    by_category: dict[str, list[str]] = {}
    for cat_key, sub_key, _ in resolved:
        by_category.setdefault(cat_key, []).append(sub_key)
    return {
        "selected_categories": sorted(by_category),
        "subcategories_expanded": by_category,
        "subcategory_count": len(resolved),
        "search_keyword_count": len(search_keywords(config)),
        "title_keyword_count": len(title_keywords(config)),
    }


if __name__ == "__main__":
    import json
    print(json.dumps(summary(), indent=2))
    print("\nsearch queries:")
    for kw in search_keywords():
        print("  ", kw)
    print("\ntitle fragments:")
    for kw in title_keywords():
        print("  ", kw)
