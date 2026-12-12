"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

/** Tab bar for the development project page. The Wiki tab always exists;
 * Impact analysis and Documents appear only when there is something behind
 * them, and a missing analysis carries its editorial reason instead. */
export default function ProjectTabs({
  slug,
  hasAnalysis,
  hasDocuments,
  noAnalysisReason,
}: {
  slug: string;
  hasAnalysis: boolean;
  hasDocuments: boolean;
  noAnalysisReason?: string | null;
}) {
  const pathname = usePathname();
  const base = `/development/${slug}`;
  const tabs = [
    { href: base, label: "Wiki", exact: true },
    ...(hasAnalysis ? [{ href: `${base}/analysis`, label: "Impact analysis", exact: false }] : []),
    ...(hasDocuments ? [{ href: `${base}/documents`, label: "Documents", exact: false }] : []),
  ];
  return (
    <nav className="mb-8 flex flex-wrap items-end gap-x-6 gap-y-2 border-b-2 border-ink">
      {tabs.map((t) => {
        const active = t.exact ? pathname === t.href : pathname.startsWith(t.href);
        return (
          <Link
            key={t.href}
            href={t.href}
            aria-current={active ? "page" : undefined}
            className={`-mb-px border-b-2 pb-2.5 pt-1 text-[14px] font-semibold ${
              active ? "border-forest text-ink" : "border-transparent text-muted hover:border-hairline hover:text-ink"
            }`}
          >
            {t.label}
          </Link>
        );
      })}
      {!hasAnalysis && noAnalysisReason && (
        <span className="pb-2.5 text-[12px] leading-snug text-muted-soft">
          no impact analysis — {noAnalysisReason}
        </span>
      )}
    </nav>
  );
}
