"use client";

import { usePathname } from "next/navigation";
import { useEffect, useId, useRef, useState } from "react";
import { useJurisdiction } from "@/components/JurisdictionProvider";
import type { JurisdictionSite } from "@/lib/jurisdiction";

// Each jurisdiction is its own site (councilhound.net, fairfaxcounty.
// councilhound.net), so switching is a link to the other host. Sections every
// site has keep their place; anything naming a record (a topic, a meeting, a
// member) starts over at the other site's section or home page, since the
// two records share no ids.
const SHARED_SECTIONS = ["/meetings", "/members", "/topics", "/briefing", "/ask", "/glossary", "/search"];

function sectionOf(pathname: string): string {
  const section = SHARED_SECTIONS.find((s) => pathname === s || pathname.startsWith(`${s}/`));
  return section ?? "";
}

export default function JurisdictionSwitcher() {
  const j = useJurisdiction();
  const pathname = usePathname() ?? "/";
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const menuId = useId();
  const sites = j.siblings ?? [];

  // close on a click outside or Escape; navigating always closes it
  useEffect(() => setOpen(false), [pathname]);
  useEffect(() => {
    if (!open) return;
    const onDown = (e: PointerEvent) => {
      if (root.current && !root.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("pointerdown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  if (sites.length < 2) return null;
  const current = sites.find((s) => s.current);
  const href = (s: JurisdictionSite) => `${s.site_base_url}${sectionOf(pathname)}`;

  return (
    <div ref={root} className="relative">
      <button
        type="button"
        aria-haspopup="true"
        aria-expanded={open}
        aria-controls={menuId}
        onClick={() => setOpen((v) => !v)}
        className="flex h-9 items-center gap-1.5 rounded-full border border-hairline bg-canvas px-3 text-[13px] font-semibold text-body hover:border-ink hover:text-ink"
      >
        <span className="sr-only">Jurisdiction: </span>
        <span className="max-w-[9.5rem] truncate">{current?.short_name ?? j.identity.short_name}</span>
        <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true" className={open ? "rotate-180" : ""}>
          <path d="M1.5 3.5L5 7l3.5-3.5" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      </button>
      {open && (
        <div
          id={menuId}
          className="absolute left-0 top-11 z-30 w-64 rounded-xl border border-hairline bg-canvas p-1.5 shadow-lg"
        >
          <p className="px-3 pb-1 pt-1.5 text-[11px] font-semibold uppercase tracking-[0.08em] text-muted">
            Switch jurisdiction
          </p>
          <ul>
            {sites.map((s) => (
              <li key={s.slug}>
                <a
                  href={href(s)}
                  aria-current={s.current ? "page" : undefined}
                  onClick={s.current ? (e) => (e.preventDefault(), setOpen(false)) : undefined}
                  className={`flex items-center justify-between gap-3 rounded-lg px-3 py-2 text-[14px] ${
                    s.current ? "bg-card font-semibold text-ink" : "text-body hover:bg-soft hover:text-ink"
                  }`}
                >
                  <span>
                    {s.short_name}, {s.state_abbr}
                  </span>
                  {s.current && (
                    <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true" className="text-forest">
                      <path d="M2.5 7.5l3 3 6-7" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
                    </svg>
                  )}
                </a>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
