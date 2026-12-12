"use client";

import { usePathname } from "next/navigation";
import type { ReactNode } from "react";

// The header row lines up with the page under it. Most pages sit in a centred
// 1280px column, so the header does too. The home page is full-bleed (strip
// and map run edge to edge), so there the header spans the window with the
// strip's own side padding and the logo starts in the top-left corner.
const FULL_BLEED = new Set(["/"]);

export default function HeaderFrame({ children }: { children: ReactNode }) {
  const fullBleed = FULL_BLEED.has(usePathname() ?? "");
  return (
    <div
      className={`relative mx-auto flex h-16 items-center justify-between gap-4 px-4 ${
        fullBleed ? "max-w-none sm:px-6" : "max-w-[1280px] sm:px-8"
      }`}
    >
      {children}
    </div>
  );
}
