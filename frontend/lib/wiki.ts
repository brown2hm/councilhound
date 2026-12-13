// Helpers for rendering OKF wiki markdown (see councilhound.okf): resolve
// {{metric:...}} markers against the live evaluation so wiki prose never
// carries stale numbers, and rewrite bundle-internal links for whatever page
// is hosting the content.
import type { ImpactMetric } from "@/lib/api";
import { fmtScalar } from "@/lib/format";

/** Same normalization as councilhound.okf.bundle.slugify — metric marker
 * keys are the slugified metric name on both sides. */
export function slugify(name: string): string {
  return name
    .toLowerCase()
    .replace(/[^a-z0-9]/g, "-")
    .replace(/-+/g, "-")
    .replace(/^-|-$/g, "");
}

export function metricsByKey(metrics: ImpactMetric[]): Map<string, ImpactMetric> {
  return new Map(metrics.map((m) => [slugify(m.name), m]));
}

export function fmtMetric(m: ImpactMetric): string {
  const fmt = (x: number) => fmtScalar(x, m.unit);
  let out = `**${m.name}: ${fmt(m.value)}**`;
  if (m.low != null && m.high != null && !(m.low === m.value && m.high === m.value)) {
    out += ` _(range ${fmt(m.low)} – ${fmt(m.high)})_`;
  }
  return out;
}

/** Resolve wiki source into renderable markdown. `wikiBase` is where the
 * wiki's own pages live relative to the hosting page: "" on the wiki tab
 * itself (in-page anchors), "/development/<slug>" when embedding a single
 * page elsewhere. `pageHrefs` overrides the target for specific bundle pages
 * that live on their own route (e.g. documents → the Documents tab). */
export function resolveBody(
  body: string,
  metrics: Map<string, ImpactMetric>,
  entitySlug: string,
  officialSlug: string | null,
  wikiBase = "",
  pageHrefs: Record<string, string> = {},
): string {
  return body
    .replace(/<!--[\s\S]*?-->/g, "") // ownership notes are for editors, not readers
    // a bullet citing a metric the pipeline retired goes, not just its number
    .replace(/^.*\{\{metric:(?:net-annual-fiscal-impact-naive-per-capita-method|annual-service-cost-naive-per-capita-method|net-annual-fiscal-impact-range-across-both-cost-methods)\}\}.*\n?/gm, "")
    .replace(/\{\{metric:([a-z0-9-]+)\}\}/g, (_all, key: string) => {
      const m = metrics.get(key);
      return m ? fmtMetric(m) : `_metric ${key} unavailable_`;
    })
    .replace(/\{\{map:([a-z0-9-]+)\}\}/g, (_all, key: string) =>
      // meeting-derived projects have no analysis page to link to
      officialSlug
        ? `[maps on the analysis page](/development/${officialSlug}/analysis)`
        : `_map ${key} unavailable_`,
    )
    .replace(
      new RegExp(`\\]\\(/projects/${entitySlug}/([a-z0-9-]+)\\.md\\)`, "g"),
      (_all, page: string) => `](${pageHrefs[page] ?? `${wikiBase}#${page}`})`,
    );
}

/** Drop one "## Heading" section (through the next h2 or EOF) — used to
 * strip the overview's bundle-navigation section where the hosting page
 * provides its own links. */
export function stripSection(body: string, heading: string): string {
  const re = new RegExp(`^## ${heading}\\s*$[\\s\\S]*?(?=^## |(?![\\s\\S]))`, "m");
  return body.replace(re, "").trim();
}

/** The bundle's history page is a chronological log, oldest meeting first.
 * A reader opening it wants what just happened, so the page shows the
 * newest meeting first. Only the order of the dated "## YYYY-MM-DD — …"
 * sections changes; meetings on one date keep their order, and a body with
 * any other h2 is left exactly as written. */
export function newestFirst(body: string): string {
  const parts = body.split(/^(?=## )/m);
  const preamble = parts[0].startsWith("## ") ? "" : parts.shift() ?? "";
  const dated = /^## (\d{4}-\d{2}-\d{2})\b/;
  if (parts.length < 2 || !parts.every((part) => dated.test(part))) return body;
  const sections = parts
    .map((text, i) => ({ text: text.endsWith("\n") ? text : text + "\n", date: dated.exec(text)![1], i }))
    .sort((a, b) => (a.date === b.date ? a.i - b.i : a.date < b.date ? 1 : -1));
  return preamble + sections.map((x) => (x.text.endsWith("\n\n") ? x.text : x.text + "\n")).join("");
}

/** Split a newest-first meeting history after its first `keep` dated entries,
 * so a long record opens on what happened lately and folds the rest away.
 * A history that isn't a run of dated sections comes back whole. */
export function foldHistory(body: string, keep = 4): { head: string; rest: string; count: number; since: string | null } {
  const parts = body.split(/^(?=## )/m);
  const preamble = parts[0].startsWith("## ") ? "" : parts.shift() ?? "";
  const dated = /^## (\d{4})-\d{2}-\d{2}\b/;
  if (parts.length <= keep + 1 || !parts.every((part) => dated.test(part))) return { head: body, rest: "", count: 0, since: null };
  const rest = parts.slice(keep);
  return {
    head: preamble + parts.slice(0, keep).join(""),
    rest: rest.join(""),
    count: rest.length,
    since: dated.exec(rest[rest.length - 1])?.[1] ?? null,
  };
}

export const WIKI_PAGE_LABELS: Record<string, string> = {
  overview: "Overview",
  history: "Meeting history",
  positions: "Positions & open questions",
  impact: "Impact analysis",
  documents: "Documents",
};
