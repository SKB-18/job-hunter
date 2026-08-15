import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

export function scoreColor(score: number | null | undefined) {
  if (!score) return "muted";
  if (score >= 8) return "success";
  if (score >= 6) return "warning";
  return "danger";
}

export function formatDate(dateStr: string | null | undefined): string {
  if (!dateStr) return "N/A";
  return dateStr.slice(0, 10);
}

/** The calendar day a timestamp falls on, as YYYY-MM-DD.
 *
 *  Both timestamps this groups by are written with `datetime.now().isoformat()`
 *  — local time, no zone suffix. Slicing the string keeps them on the day they
 *  were actually written; parsing them as dates would have the browser read
 *  them as UTC and shift a late-evening build onto tomorrow.
 */
export function dayKey(dateStr: string | null | undefined): string {
  return dateStr ? dateStr.slice(0, 10) : "";
}

/** "Today" / "Yesterday" / "Mon, Aug 11 2026" for a YYYY-MM-DD key. */
export function dayLabel(key: string): string {
  if (!key) return "Undated";

  const today = new Date();
  const local = (d: Date) =>
    `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(
      d.getDate(),
    ).padStart(2, "0")}`;
  if (key === local(today)) return "Today";
  const yesterday = new Date(today);
  yesterday.setDate(today.getDate() - 1);
  if (key === local(yesterday)) return "Yesterday";

  const [y, m, d] = key.split("-").map(Number);
  return new Date(y, m - 1, d).toLocaleDateString(undefined, {
    weekday: "short",
    month: "short",
    day: "numeric",
    year: "numeric",
  });
}

/** Group rows into date buckets, newest day first, order preserved within a day. */
export function groupByDay<T>(
  rows: T[],
  stamp: (row: T) => string | null | undefined,
): Array<{ key: string; label: string; rows: T[] }> {
  const buckets = new Map<string, T[]>();
  for (const row of rows) {
    const key = dayKey(stamp(row));
    const existing = buckets.get(key);
    if (existing) existing.push(row);
    else buckets.set(key, [row]);
  }
  return [...buckets.entries()]
    .sort((a, b) => (a[0] < b[0] ? 1 : a[0] > b[0] ? -1 : 0))
    .map(([key, rows]) => ({ key, label: dayLabel(key), rows }));
}
