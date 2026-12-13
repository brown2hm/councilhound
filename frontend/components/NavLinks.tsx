"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import AccountLink from "@/components/AccountLink";
import SearchBox from "@/components/SearchBox";
import { electionAheadNow, electionInNewsNow } from "@/lib/election";
import { jurisdiction } from "@/lib/jurisdiction";

// the map of recent project changes is the home page; the briefing has its own page
const NAV = [
  { href: "/", label: "Map" },
  { href: "/nearby", label: "Near me" },
  { href: "/topics", label: "Projects" },
  { href: "/meetings", label: "Meetings" },
  { href: "/briefing", label: "Briefing" },
  { href: "/members", label: "Members" },
  { href: "/election", label: "Election" },
  { href: "/ask", label: "Ask" },
];

// "Election" while it is ahead, "Results" until the new terms begin. Where
// the project pages have no change feed (the County) the home page is the
// briefing, so "/" is labelled Briefing and /briefing drops out.
const nav = () => {
  const mapHome = jurisdiction()?.features.project_changes === true;
  return NAV.filter((n) => n.href !== "/election" || electionInNewsNow())
    .filter((n) => mapHome || n.href !== "/briefing")
    .map((n) => (n.href === "/" && !mapHome ? { ...n, label: "Briefing" } : n))
    .map((n) => (n.href === "/election" && !electionAheadNow() ? { ...n, label: "Results" } : n));
};

// the project pages live under /development; they belong to the directory
function isActive(href: string, pathname: string) {
  if (href === "/") return pathname === "/" || pathname.startsWith("/map");
  if (href === "/topics")
    return (
      pathname.startsWith("/topics") ||
      pathname.startsWith("/development") ||
      pathname.startsWith("/civic")
    );
  return pathname.startsWith(href);
}

function linkClasses(href: string, pathname: string, mobile = false) {
  const active = isActive(href, pathname);
  const isAsk = href === "/ask";
  const shape = mobile ? "block rounded-xl px-4 py-3 text-[15px]" : "whitespace-nowrap rounded-full px-3 py-2 text-sm min-[1440px]:px-3.5";
  if (isAsk) return `${shape} font-semibold text-hound ${active ? "bg-card" : "hover:bg-soft"}`;
  if (active) return `${shape} bg-card font-medium text-ink`;
  return `${shape} font-medium text-muted hover:text-ink`;
}

export default function NavLinks() {
  const pathname = usePathname();
  const [open, setOpen] = useState(false);

  // navigating away always closes the menu
  useEffect(() => setOpen(false), [pathname]);

  return (
    <>
      {/* the full row needs about 1,260px with the logo and switcher; below
          that it clipped ("ear me"), so narrower windows get the menu button */}
      <div className="hidden min-w-0 flex-1 items-center justify-end gap-3 xl:flex">
        {/* the links never shrink; the search box gives up width first, so a
            1280px page column in a wide window doesn't clip "Map" and "Near me" */}
        <nav className="flex shrink-0 gap-1">
          {nav().map((n) => (
            <Link key={n.href} href={n.href} className={linkClasses(n.href, pathname)}>
              {n.label}
            </Link>
          ))}
        </nav>
        {pathname !== "/search" && <SearchBox className="w-[150px] min-w-[150px] max-w-[300px] flex-1" />}
        <AccountLink />
      </div>

      <button
        type="button"
        aria-label={open ? "Close menu" : "Open menu"}
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className="flex h-10 w-10 items-center justify-center rounded-xl border border-hairline xl:hidden"
      >
        <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true">
          {open ? (
            <path d="M3 3l12 12M15 3L3 15" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
          ) : (
            <path d="M2 4h14M2 9h14M2 14h14" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
          )}
        </svg>
      </button>

      {open && (
        <nav className="absolute inset-x-0 top-16 z-20 border-b border-hairline bg-canvas px-4 pb-4 pt-2 shadow-lg xl:hidden">
          <SearchBox className="mb-2" />
          {nav().map((n) => (
            <Link key={n.href} href={n.href} className={linkClasses(n.href, pathname, true)}>
              {n.label}
            </Link>
          ))}
          <AccountLink mobile />
        </nav>
      )}
    </>
  );
}
