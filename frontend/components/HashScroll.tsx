"use client";

import { useEffect } from "react";

/**
 * Scroll to the URL hash once the page has rendered. A streamed page's
 * anchor (a dated heading deep inside a wiki history) is not in the document
 * when the browser does its own hash scroll on load, so the jump from a
 * meeting page to "this meeting in the wiki" would land at the top. The
 * target may also sit in a folded <details> (the older meetings): open it
 * first, on load and whenever the hash changes.
 */
export default function HashScroll() {
  useEffect(() => {
    const go = () => {
      const id = decodeURIComponent(window.location.hash.slice(1));
      if (!id) return;
      const el = document.getElementById(id);
      if (!el) return;
      for (let d = el.closest("details"); d; d = d.parentElement?.closest("details") ?? null) d.open = true;
      el.scrollIntoView({ block: "start" });
    };
    go();
    window.addEventListener("hashchange", go);
    return () => window.removeEventListener("hashchange", go);
  }, []);
  return null;
}
