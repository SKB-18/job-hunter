"use client";

import { useEffect, useMemo, useState } from "react";
import { ChevronDown, ChevronRight, Loader2, Save, CheckCircle2 } from "lucide-react";
import {
  getCategories,
  saveCategories,
  type Category,
  type CategoryResolution,
} from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Card, CardHeader, CardTitle, CardContent } from "@/components/ui/card";

/**
 * Category picker.
 *
 * Selecting a category pulls every subcategory under it; ticking individual
 * subcategories narrows that. The same taxonomy drives the search queries sent
 * to job boards AND the title filter, so what you pick here is what you get.
 */
export function JobCategories({
  onSaved,
}: {
  onSaved?: (message: string, ok: boolean) => void;
}) {
  const [catalog, setCatalog] = useState<Category[]>([]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [subs, setSubs] = useState<Set<string>>(new Set());
  const [resolved, setResolved] = useState<CategoryResolution | null>(null);
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    getCategories()
      .then((data) => {
        setCatalog(data.catalog);
        setSelected(new Set(data.selected_categories));
        setSubs(new Set(data.selected_subcategories));
        setResolved(data.resolved);
      })
      .catch(() => onSaved?.("Could not load job categories", false))
      .finally(() => setLoading(false));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const allSelected = selected.size === 0 && subs.size === 0;

  // What the current picks actually resolve to, computed locally so the
  // counts move as you click instead of waiting on a round trip.
  const preview = useMemo(() => {
    const activeCats = selected.size
      ? catalog.filter((c) => selected.has(c.key))
      : catalog;
    let subCount = 0;
    const search = new Set<string>();
    const titles = new Set<string>();
    for (const cat of activeCats) {
      for (const sub of cat.subcategories) {
        if (subs.size && !subs.has(sub.key)) continue;
        subCount += 1;
        sub.search.forEach((s) => search.add(s));
        sub.titles.forEach((t) => titles.add(t));
      }
    }
    return { subCount, search: search.size, titles: titles.size };
  }, [catalog, selected, subs]);

  function toggleCategory(key: string) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(key)) {
        next.delete(key);
        // Dropping a category drops any subcategory picks beneath it.
        const cat = catalog.find((c) => c.key === key);
        if (cat) {
          setSubs((s) => {
            const n = new Set(s);
            cat.subcategories.forEach((sub) => n.delete(sub.key));
            return n;
          });
        }
      } else {
        next.add(key);
      }
      return next;
    });
  }

  function toggleSub(catKey: string, subKey: string) {
    setSelected((prev) => (prev.has(catKey) ? prev : new Set(prev).add(catKey)));
    setSubs((prev) => {
      const next = new Set(prev);
      next.has(subKey) ? next.delete(subKey) : next.add(subKey);
      return next;
    });
  }

  async function save() {
    setSaving(true);
    try {
      const res = await saveCategories({
        job_categories: [...selected],
        job_subcategories: [...subs],
        extra_title_keywords: [],
      });
      setResolved(res.resolved);
      onSaved?.(
        `Saved — ${res.resolved.subcategory_count} subcategories, ` +
          `${res.resolved.search_keyword_count} search queries`,
        true,
      );
    } catch (err) {
      onSaved?.(err instanceof Error ? err.message : "Failed to save", false);
    } finally {
      setSaving(false);
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Job Categories</CardTitle>
      </CardHeader>
      <CardContent className="space-y-4">
        <p className="text-xs text-text-muted">
          Pick the kinds of jobs to pull. Selecting a category pulls{" "}
          <strong>every subcategory under it</strong> — tick individual
          subcategories only if you want to narrow it. The same selection drives
          both the search queries sent to job boards and the title filter, so
          nothing gets fetched and then silently dropped.
        </p>

        {loading && (
          <div className="flex items-center gap-2 text-sm text-text-muted">
            <Loader2 className="h-4 w-4 animate-spin" />
            Loading taxonomy…
          </div>
        )}

        {!loading && (
          <>
            <div className="rounded-lg border border-slate-200/60 px-3 py-2 text-xs">
              {allSelected ? (
                <span className="text-text-muted">
                  Nothing selected — <strong>all categories</strong> will be pulled.
                </span>
              ) : (
                <span className="text-text-muted">
                  <strong className="text-text-primary">{preview.subCount}</strong>{" "}
                  subcategories →{" "}
                  <strong className="text-text-primary">{preview.search}</strong>{" "}
                  search queries,{" "}
                  <strong className="text-text-primary">{preview.titles}</strong>{" "}
                  title fragments
                </span>
              )}
            </div>

            <div className="space-y-1.5">
              {catalog.map((cat) => {
                const isOn = selected.has(cat.key);
                const isOpen = expanded.has(cat.key);
                const picked = cat.subcategories.filter((s) => subs.has(s.key)).length;
                return (
                  <div
                    key={cat.key}
                    className={`rounded-xl border transition-colors ${
                      isOn ? "border-primary/50 bg-primary/5" : "border-slate-200/60"
                    }`}
                  >
                    <div className="flex items-center gap-2 px-3 py-2.5">
                      <input
                        type="checkbox"
                        checked={isOn}
                        onChange={() => toggleCategory(cat.key)}
                        className="h-4 w-4 shrink-0 accent-indigo-600"
                        id={`cat-${cat.key}`}
                      />
                      <label
                        htmlFor={`cat-${cat.key}`}
                        className="flex-1 cursor-pointer text-sm font-medium"
                      >
                        {cat.label}
                        <span className="ml-2 font-normal text-text-muted">
                          {picked > 0
                            ? `${picked} of ${cat.subcategories.length} subcategories`
                            : `${cat.subcategories.length} subcategories`}
                        </span>
                      </label>
                      <button
                        type="button"
                        onClick={() =>
                          setExpanded((prev) => {
                            const next = new Set(prev);
                            next.has(cat.key) ? next.delete(cat.key) : next.add(cat.key);
                            return next;
                          })
                        }
                        className="text-text-muted hover:text-text-primary"
                        aria-label={isOpen ? "Collapse" : "Expand"}
                      >
                        {isOpen ? (
                          <ChevronDown className="h-4 w-4" />
                        ) : (
                          <ChevronRight className="h-4 w-4" />
                        )}
                      </button>
                    </div>

                    {isOpen && (
                      <div className="border-t border-slate-200/60 px-3 py-2 space-y-1.5">
                        {cat.subcategories.map((sub) => (
                          <div key={sub.key} className="flex items-start gap-2">
                            <input
                              type="checkbox"
                              checked={subs.has(sub.key)}
                              onChange={() => toggleSub(cat.key, sub.key)}
                              className="mt-0.5 h-3.5 w-3.5 shrink-0 accent-indigo-600"
                              id={`sub-${sub.key}`}
                            />
                            <label htmlFor={`sub-${sub.key}`} className="cursor-pointer text-xs">
                              <span className="font-medium">{sub.label}</span>
                              <span className="ml-2 text-text-muted">
                                {sub.titles.slice(0, 4).join(", ")}
                                {sub.titles.length > 4 ? "…" : ""}
                              </span>
                            </label>
                          </div>
                        ))}
                        <p className="pt-1 text-[10px] text-text-muted">
                          Leave all unticked to pull every subcategory in{" "}
                          {cat.label}.
                        </p>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>

            <div className="flex items-center gap-3">
              <Button variant="primary" onClick={save} disabled={saving}>
                {saving ? (
                  <>
                    <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                    Saving…
                  </>
                ) : (
                  <>
                    <Save className="mr-2 h-4 w-4" />
                    Save Categories
                  </>
                )}
              </Button>
              {resolved && (
                <span className="flex items-center gap-1.5 text-xs text-text-muted">
                  <CheckCircle2 className="h-3.5 w-3.5 text-emerald-500" />
                  Active: {resolved.subcategory_count} subcategories,{" "}
                  {resolved.title_keyword_count} title fragments
                </span>
              )}
            </div>
            <p className="text-[11px] text-text-muted">
              Changes apply on the next pipeline run — no restart needed.
            </p>
          </>
        )}
      </CardContent>
    </Card>
  );
}
