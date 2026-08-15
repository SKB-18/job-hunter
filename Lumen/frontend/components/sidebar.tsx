"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  LayoutDashboard,
  Briefcase,
  CheckCircle,
  FileText,
  Files,
  Rocket,
  Settings,
  Menu,
  X,
} from "lucide-react";
import { cn } from "@/lib/utils";

const navItems = [
  { href: "/", label: "Dashboard", icon: LayoutDashboard },
  { href: "/jobs", label: "All Jobs", icon: Briefcase },
  { href: "/applied", label: "Applied", icon: CheckCircle },
  { href: "/generate", label: "Generate Resume", icon: FileText },
  { href: "/resumes", label: "Resumes", icon: Files },
  { href: "/auto-apply", label: "Auto Apply", icon: Rocket },
  { href: "/settings", label: "Settings", icon: Settings },
];

/**
 * The sidebar was `fixed w-64` at EVERY viewport width, and the main content
 * carried a matching `pl-64` unconditionally. There was no breakpoint anywhere
 * in the layout, so narrowing the window did not reflow it - the sidebar kept
 * its full 256px and the content kept being pushed behind it, which is why
 * resizing produced overlapping, unreadable pages rather than a smaller layout.
 *
 * Below `lg` it now slides off-canvas behind a toggle; from `lg` up it is the
 * permanent rail it always was, so the desktop layout is unchanged.
 */
export function Sidebar() {
  const pathname = usePathname();
  const [open, setOpen] = useState(false);

  // Navigating on a phone must close the drawer, or the destination page opens
  // underneath a panel still covering it.
  useEffect(() => {
    setOpen(false);
  }, [pathname]);

  // A drawer that survives a resize into desktop leaves the backdrop stuck over
  // a layout that no longer has anything to dismiss.
  useEffect(() => {
    const mq = window.matchMedia("(min-width: 1024px)");
    const sync = (e: MediaQueryListEvent | MediaQueryList) => {
      if (e.matches) setOpen(false);
    };
    sync(mq);
    mq.addEventListener("change", sync);
    return () => mq.removeEventListener("change", sync);
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  return (
    <>
      {/* Toggle. Hidden from lg up, where the rail is always visible. */}
      <button
        type="button"
        onClick={() => setOpen(true)}
        aria-label="Open navigation"
        aria-expanded={open}
        aria-controls="app-sidebar"
        // Hidden while the drawer is open: the drawer covers this corner and
        // carries its own close button, so leaving it here stacks two controls
        // on the same pixels.
        className={cn(
          "fixed left-3 top-3 z-50 h-10 w-10 items-center justify-center rounded-lg border border-slate-200 bg-white text-text-secondary shadow-sm transition-colors hover:text-text-primary lg:hidden",
          open ? "hidden" : "inline-flex"
        )}
      >
        <Menu size={18} />
      </button>

      {/* Backdrop, mobile only. */}
      {open && (
        <div
          onClick={() => setOpen(false)}
          aria-hidden="true"
          className="fixed inset-0 z-40 bg-slate-900/40 lg:hidden"
        />
      )}

      <aside
        id="app-sidebar"
        className={cn(
          "fixed inset-y-0 left-0 z-40 flex w-64 max-w-[85vw] flex-col border-r border-slate-200 bg-white",
          "transition-transform duration-200 ease-out",
          // Off-canvas by default, on-canvas from lg up. The lg: rule is
          // unconditional so the desktop rail can never inherit a stale
          // translated state from the mobile drawer.
          open ? "translate-x-0" : "-translate-x-full",
          "lg:translate-x-0"
        )}
      >
        {/* Header. Extra right padding on mobile so the title clears the
            toggle button sitting above it. */}
        <div className="flex items-start justify-between gap-2 px-6 pb-6 pt-8 pl-16 lg:pl-6">
          <div className="flex flex-col gap-1">
            <h1 className="text-xl font-bold gradient-text">Job Hunter</h1>
            <p className="text-xs text-text-muted">AI-powered job pipeline</p>
          </div>
          <button
            type="button"
            onClick={() => setOpen(false)}
            aria-label="Close navigation"
            className="-mr-2 rounded-lg p-2 text-text-muted transition-colors hover:text-text-primary lg:hidden"
          >
            <X size={18} />
          </button>
        </div>

        {/* Navigation. Scrolls independently so a short viewport cannot crush
            the footer into the links. */}
        <nav className="flex flex-1 flex-col gap-1 overflow-y-auto px-3">
          {navItems.map((item) => {
            const isActive =
              item.href === "/"
                ? pathname === "/"
                : pathname.startsWith(item.href);

            return (
              <Link
                key={item.href}
                href={item.href}
                className={cn(
                  "flex items-center gap-3 rounded-lg px-3 py-2.5 text-sm font-medium transition-all duration-200",
                  isActive
                    ? "bg-indigo-50 text-primary-light border-l-2 border-primary"
                    : "text-text-secondary hover:text-text-primary hover:bg-slate-50 border-l-2 border-transparent"
                )}
              >
                <item.icon size={18} className="shrink-0" />
                <span className="truncate">{item.label}</span>
              </Link>
            );
          })}
        </nav>

        {/* Footer */}
        <div className="border-t border-slate-200 px-6 py-4">
          <div className="flex items-center gap-2 text-xs text-text-muted">
            <span className="status-dot" />
            <span>System online</span>
          </div>
          <p className="mt-1 text-[10px] text-text-muted/60">v1.0.0</p>
        </div>
      </aside>
    </>
  );
}
