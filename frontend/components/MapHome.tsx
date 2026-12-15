"use client";

import "maplibre-gl/dist/maplibre-gl.css";
import type { GeoJSONSource, LngLatBoundsLike, Map as MLMap, Marker, Popup } from "maplibre-gl";
import Link from "next/link";
import { useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import ImpactHeat, { HeatContext } from "@/components/ImpactHeat";
import { useJurisdiction } from "@/components/JurisdictionProvider";
import type { DistrictMap, DistrictSeat, ProjectChangeItem } from "@/lib/api";
import corridorData from "@/lib/corridors.json";
import { bodyLabel, jurisdiction, legislativeBody } from "@/lib/jurisdiction";
import { paintPaper } from "@/lib/mapPaper";
import { stripMarkers } from "@/lib/markers";
import tokens from "@/lib/tokens.json";

const C = tokens.color;

// OpenFreeMap: OpenStreetMap vector tiles, no key, building heights for the
// 3D extrusions. Three looks:
//   paper    — Positron recolored to the site's own palette (default)
//   positron — OpenFreeMap's light grey style as published
//   dark     — OpenFreeMap's dark style (the first design pass)
// Pick one with NEXT_PUBLIC_MAP_THEME, or ?map=<theme> to compare. A
// MapTiler or self-hosted Protomaps style can replace the tiles through
// NEXT_PUBLIC_MAP_STYLE_URL.
type MapTheme = "paper" | "positron" | "dark";
const THEMES: Record<MapTheme, { style: string; ui: "light" | "dark" }> = {
  paper: { style: "https://tiles.openfreemap.org/styles/positron", ui: "light" },
  positron: { style: "https://tiles.openfreemap.org/styles/positron", ui: "light" },
  dark: { style: "https://tiles.openfreemap.org/styles/dark", ui: "dark" },
};
const isTheme = (v: string | null | undefined): v is MapTheme => !!v && v in THEMES;
const DEFAULT_THEME: MapTheme = isTheme(process.env.NEXT_PUBLIC_MAP_THEME) ? process.env.NEXT_PUBLIC_MAP_THEME : "paper";

// A tilted camera over a whole county shows the horizon (Winchester,
// Gaithersburg) more than the county; past a few miles across, look straight down.
const WIDE_EXTENT_DEG = 0.12;
function tilt(bounds: LngLatBoundsLike): { pitch: number; bearing: number } {
  const [[w, s], [e, n]] = bounds as [[number, number], [number, number]];
  return Math.max(e - w, n - s) > WIDE_EXTENT_DEG ? { pitch: 0, bearing: 0 } : { pitch: 35, bearing: -15 };
}
const noun = () => jurisdiction()?.identity.noun ?? "city";
const kindName = (kind: "city" | "private") =>
  jurisdiction()?.display.map_feed?.kind_labels?.[kind] ?? (kind === "city" ? "City project" : "Private development");
const Noun = () => noun().charAt(0).toUpperCase() + noun().slice(1);
const TOUR_STEP_MS = 7000;
// a long feed (the County's) tours and lists its newest changes first
const TOUR_STOPS = 10;
const FEED_FOLD = 10;
// the pulse marks this week's changes; in a quiet week, the newest one
const PULSE_DAYS = 7;

type Range = 30 | 90;
type Kind = "all" | "city" | "private";
type Corridor = { extent: string; coordinates: [number, number][] };
const CORRIDORS = corridorData as unknown as Record<string, Corridor>;

// routes that come with the feed (the County's road and trail projects),
// beside the City corridors drawn by hand in corridors.json
const ROUTES = new Map<string, Corridor>();
function registerRoutes(items: ProjectChangeItem[]) {
  for (const c of items) {
    if (c.path && c.path.length > 1 && !ROUTES.has(c.slug)) ROUTES.set(c.slug, { extent: "", coordinates: c.path });
  }
}

const corridorOf = (slug: string): Corridor | undefined =>
  slug.startsWith("_") ? undefined : CORRIDORS[slug] ?? ROUTES.get(slug);

function daysAgo(iso: string): number {
  const then = new Date(`${iso}T12:00:00`);
  return Math.floor((Date.now() - then.getTime()) / 86_400_000);
}

function formatDay(iso: string): string {
  return new Date(`${iso}T12:00:00`).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
}

/** Section headings like "Project" or "Project Updates" say nothing on their own. */
function headlineOf(h: string): string {
  return /^project(?: (?:updates?|status))?$/i.test(h.trim()) ? `Update on the ${Noun()}'s page` : h;
}

function dateLabel(c: ProjectChangeItem): string {
  if (c.change_kind === "standing") return c.official_status ?? c.stage ?? "";
  if (c.upcoming && c.event_date) return `Starts ${formatDay(c.event_date)}`;
  // a status move is dated by the record (the County sets "Approved" a day
  // or weeks after the Board votes), so don't let it read as the vote's date
  if (c.change_kind === "status") return `Record updated ${formatDay(c.event_date ?? c.date)}`;
  return formatDay(c.event_date && !c.upcoming ? c.event_date : c.date);
}

/** The same words, give or take spacing and case: the feed often carries one
 * text as the summary, the timeline note and the description. */
function sameText(a?: string | null, b?: string | null): boolean {
  const norm = (t?: string | null) => (t ?? "").replace(/\s+/g, " ").trim().toLowerCase();
  return !!a && norm(a) === norm(b);
}

function prefersReducedMotion(): boolean {
  return typeof window !== "undefined" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

/** Room for the overlays: the title card and the floating change cards (wide
 * screens, where the map runs under them) and the legend row. */
function cameraPadding() {
  const wide = typeof window !== "undefined" && window.matchMedia("(min-width: 1024px)").matches;
  if (!wide) return { top: 50, right: 50, bottom: 130, left: 50 };
  const mapWidth = document.querySelector('[aria-label="Map of recent project changes"]')?.clientWidth ?? window.innerWidth;
  const feedWidth = document.querySelector('aside[aria-label="Recent changes"]')?.clientWidth ?? 460;
  // the title card shows from 1280px up (it sat on the pins below that); clear
  // its whole width there, else keep a small margin. Past the card column by a
  // pin's width and some air, so no pin touches the cards.
  const intro = document.querySelector<HTMLElement>("[data-map-intro]");
  const introShown = !!intro && intro.offsetWidth > 0;
  const left = introShown ? Math.min(intro!.offsetWidth + 16 + 36, Math.round((mapWidth - feedWidth) / 2)) : 50;
  return { top: 70, right: feedWidth + 76, bottom: 110, left };
}

/** The pin's shape: a diamond for a city project, a circle for private development. */
function PinBadge({ kind, number, size = 22 }: { kind: "city" | "private"; number: number; size?: number }) {
  return (
    <span aria-hidden="true" className={`ch-badge ch-badge--${kind}`} style={{ width: size, height: size }}>
      <span>{number}</span>
    </span>
  );
}

function ProcessTracker({ process }: { process: ProjectChangeItem["process"] }) {
  return (
    <ol className="flex gap-1.5" aria-label="Where the project stands">
      {process.steps.map((label, i) => {
        const done = i < process.at;
        const here = i === process.at;
        const denied = here && (process.outcome === "denied" || process.outcome === "withdrawn");
        return (
          <li key={label} className="flex flex-1 flex-col gap-1.5 text-[11px] leading-tight" aria-current={here ? "step" : undefined}>
            <span
              className={`h-1 rounded-full ${denied ? "bg-hound" : here ? "bg-sky" : done ? "bg-ink" : "bg-strong"}`}
            />
            <span className={here ? `font-semibold ${denied ? "text-hound" : "text-ink"}` : done ? "text-body" : "text-muted"}>
              {label}
            </span>
          </li>
        );
      })}
    </ol>
  );
}

const PUBLIC_API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

/** The popup for a clicked district: its name and who sits for it, each
 * linking to their member page. Built as DOM, not HTML, so names stay text. */
function districtCard(name: string, seats: DistrictSeat[], label: string): HTMLElement {
  const box = document.createElement("div");
  box.className = "text-[13px] leading-snug text-ink";
  const head = document.createElement("p");
  head.className = "mb-1 text-[11px] font-semibold uppercase tracking-[0.08em] text-muted";
  head.textContent = label;
  const title = document.createElement("p");
  title.className = "mb-1.5 text-[16px] font-semibold";
  title.textContent = `${name} District`;
  box.append(head, title);
  for (const s of seats) {
    const row = document.createElement("p");
    row.textContent = `${s.title === "Supervisor" ? "" : `${s.body_label} `}${s.title}: `;
    const who = document.createElement(s.slug ? "a" : "span");
    who.textContent = s.name;
    who.className = "font-semibold" + (s.slug ? " underline underline-offset-2" : "");
    if (s.slug) (who as HTMLAnchorElement).href = `/members/${s.slug}`;
    row.append(who);
    box.append(row);
  }
  return box;
}

// what the open card fetches when a project is picked: the full City record
// and, when the tracker knows the project, its meeting history
interface ProjectRecord {
  requests: string | null;
  applicant: string | null;
  planner_name: string | null;
  planner_email: string | null;
  division: string | null;
  documents: { label: string; url: string }[];
  official_timeline: string[];
  has_evaluation?: boolean;
  council_decision?: { status: "approved" | "denied"; date: string; meeting_id: number } | null;
}
interface MeetingMention {
  date: string;
  meeting_id: number;
  meeting_title: string;
  body: string;
  agenda_item_title: string | null;
  update_text: string;
  watch_url: string | null;
}
interface EntityRecord {
  // set when this entity's page is a project's (a companion case)
  project_home?: string;
  timeline: MeetingMention[];
  upcoming: { event_id: string; title: string; starts_at: string | null }[];
}

const bodyName = (b: string) => {
  const label = bodyLabel(b);
  return label !== b ? label : b.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
};

function useProjectRecord(slug: string, entitySlug: string | null) {
  const [record, setRecord] = useState<ProjectRecord | null>(null);
  const [entity, setEntity] = useState<EntityRecord | null>(null);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let live = true;
    const get = <T,>(path: string) =>
      fetch(`${PUBLIC_API}${path}`)
        .then((r) => (r.ok ? (r.json() as Promise<T>) : null))
        .catch(() => null);
    Promise.all([
      get<ProjectRecord>(`/development/${encodeURIComponent(slug)}`),
      entitySlug
        ? get<EntityRecord>(`/entities/${encodeURIComponent(entitySlug)}`).then((e) =>
            e?.project_home ? get<EntityRecord>(`/entities/${encodeURIComponent(e.project_home)}`) : e,
          )
        : Promise.resolve(null),
    ]).then(([r, e]) => {
      if (!live) return;
      setRecord(r);
      setEntity(e);
      setLoading(false);
    });
    return () => {
      live = false;
    };
  }, [slug, entitySlug]);
  return { record, entity, loading };
}

function DetailSection({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="flex flex-col gap-1.5">
      <h4 className="text-[12px] font-semibold uppercase tracking-[0.06em] text-muted">{title}</h4>
      {children}
    </section>
  );
}

// the applicant, short: "Glorious Child Care LLC", not the co-applicants or
// the a/k/a ("T5 Properties (GA), LLC a/k/a T5 Properties, LLC" reads
// "T5 Properties, LLC")
const applicantOf = (c: ProjectChangeItem) => {
  const a = c.applicant;
  if (!a) return null;
  return a
    .split(/\s+and\s+|;|\s+a\/k\/a\s+/i)[0]
    .replace(/\s*\(.*?\)/g, "")
    .replace(/\s+,/g, ",")
    .replace(/\s{2,}/g, " ")
    .trim();
};

/** The selected project, opened up: everything the record holds about it. */
function ProjectDetail({ change, onClose }: { change: ProjectChangeItem; onClose: () => void }) {
  const { record, entity, loading } = useProjectRecord(change.slug, change.entity_slug);
  const [moreAbout, setMoreAbout] = useState(false);
  const heat = useContext(HeatContext);
  const heatOn = !!heat?.picked.includes(change.slug);
  const corridor = corridorOf(change.slug);
  const docs = record?.documents ?? [];
  const meetings = (entity?.timeline ?? []).slice(0, 4);
  const nextUp = (entity?.upcoming ?? []).slice(0, 2);
  const longAbout = (change.description ?? "").length > 320;
  return (
    <div id={`change-detail-${change.slug}`} className="mt-3 flex flex-col gap-4 border-t border-hairline-soft pt-3.5">
      {/* phones: picking a pin scrolls down to this card, so offer the way back up */}
      <button
        type="button"
        onClick={() =>
          document
            .querySelector('[aria-label="Map of recent project changes"]')
            ?.scrollIntoView({ behavior: prefersReducedMotion() ? "auto" : "smooth", block: "start" })
        }
        className="-mt-1 self-start py-1 text-[13px] font-semibold text-ink underline underline-offset-2 lg:hidden"
      >
        ↑ See it on the map
      </button>
      <div className="rounded-2xl bg-soft p-3.5">
        <p className="text-[12px] font-semibold uppercase tracking-[0.06em] text-muted">
          {change.change_kind === "standing" ? "Where it stands" : <>What changed · {dateLabel(change)}</>}
        </p>
        <p className="mt-1 text-[15px] font-semibold text-ink">
          {headlineOf(change.headline)}
          {change.case && change.case !== change.name && <span className="font-normal text-muted"> · {change.case}</span>}
        </p>
        {change.summary && <p className="mt-1 text-[14px] leading-[1.5] text-body">{change.summary}</p>}
        {(change.history ?? []).length > 0 && (
          <ul className="mt-2.5 flex flex-col gap-2 border-t border-hairline pt-2.5">
            {change.history!.map((h, i) => (
              <li key={i} className="text-[13px] leading-snug text-body">
                <span className="font-semibold text-ink">{formatDay(h.date)}</span> · {h.case ? `${h.case}: ` : ""}
                {headlineOf(h.headline)}
                {h.before && h.after ? `: ${h.before} → ${h.after}` : ""}
                {h.summary && !sameText(h.summary, change.summary) && <span className="block text-muted">{h.summary}</span>}
              </li>
            ))}
          </ul>
        )}
      </div>

      <ProcessTracker process={change.process} />
      <dl className="grid grid-cols-2 gap-x-4 gap-y-2 text-[13px] sm:grid-cols-3">
        {[
          [`${Noun()} status`, change.official_status ?? (change.kind === "city" ? "Capital project" : "Not given")],
          ["Type", change.project_type ?? (change.kind === "city" ? "City project" : "Private development")],
          ...(change.address ? [["Address", change.address.replace(/,\s*Fairfax,?\s*VA\s*\d{5}.*$/, "")]] : []),
          ...change.key_numbers.map((k) => [k.label, k.value]),
          ...(record?.applicant ? [["Applicant", record.applicant]] : []),
        ]
          .filter((pair, i, all) => all.findIndex((p) => p[0] === pair[0]) === i)
          .map(([label, value]) => (
            <div key={label} className="flex min-w-0 flex-col gap-0.5">
              <dt className="text-[11px] text-muted">{label}</dt>
              <dd className="break-words font-semibold text-ink">{value}</dd>
            </div>
          ))}
      </dl>

      {record?.council_decision && (
        <p className={`rounded-xl px-3 py-2 text-[13px] font-semibold ${record.council_decision.status === "denied" ? "bg-tint-rust text-tint-rust-text" : "bg-tint-sage text-tint-sage-text"}`}>
          {legislativeBody()?.label ?? "City Council"} {record.council_decision.status} it on {formatDay(record.council_decision.date)} ·{" "}
          <Link href={`/meetings/${record.council_decision.meeting_id}`} className="underline underline-offset-2">
            the meeting
          </Link>
        </p>
      )}

      {(change.companions ?? []).length > 0 && (
        <DetailSection title={`Filed as ${change.companions!.length + 1} cases`}>
          <ul className="flex flex-col gap-1.5 text-[13px] leading-snug">
            {[
              { slug: change.slug, name: change.name, project_type: change.project_type, official_status: change.official_status },
              ...change.companions!,
            ].map((c) => (
              <li key={c.slug}>
                <Link href={`/development/${c.slug}`} className="font-semibold text-ink underline-offset-2 hover:underline">
                  {c.name}
                </Link>
                <span className="text-muted">
                  {c.project_type && <> · {c.project_type}</>}
                  {c.official_status && <> · {c.official_status}</>}
                </span>
              </li>
            ))}
          </ul>
        </DetailSection>
      )}

      {change.description && !sameText(change.description, change.summary) && (
        <DetailSection title="About the project">
          <p className={`text-[14px] leading-[1.55] text-body ${longAbout && !moreAbout ? "line-clamp-5" : ""}`}>{change.description}</p>
          {longAbout && (
            <button type="button" onClick={() => setMoreAbout((v) => !v)} className="self-start py-1 text-[13px] font-semibold text-ink underline underline-offset-2">
              {moreAbout ? "Show less" : "Read all of it"}
            </button>
          )}
        </DetailSection>
      )}
      {record?.requests && (
        <DetailSection title="What's being requested">
          <p className="text-[14px] leading-[1.55] text-body">{record.requests}</p>
        </DetailSection>
      )}
      {corridor && (
        <DetailSection title="Where">
          <p className="text-[14px] text-body">
            {corridor.extent ? <>Along {corridor.extent}, drawn on the map.</> : <>Its route is drawn on the map.</>}
          </p>
        </DetailSection>
      )}

      {(record?.official_timeline ?? []).length > 0 && (
        <DetailSection title={`The ${Noun()}'s timeline`}>
          <ul className="flex flex-col gap-1.5 border-l-2 border-hairline pl-3 text-[13px] leading-snug text-body">
            {record!.official_timeline.slice(0, 6).map((t, i) => (
              <li key={i}>{t}</li>
            ))}
          </ul>
        </DetailSection>
      )}

      {(meetings.length > 0 || nextUp.length > 0) && (
        <DetailSection title="In public meetings">
          <ul className="flex flex-col gap-2 text-[13px] leading-snug">
            {nextUp.map((u) => (
              <li key={u.event_id}>
                <span className="mr-1.5 rounded-full bg-tint-ochre px-1.5 py-px text-[10px] font-semibold uppercase tracking-[0.5px] text-tint-ochre-text">
                  next
                </span>
                <Link href={`/meetings/upcoming/${encodeURIComponent(u.event_id)}`} className="font-semibold text-ink underline underline-offset-2">
                  {u.title}
                </Link>
                {u.starts_at && <span className="text-muted"> · {formatDay(u.starts_at.slice(0, 10))}</span>}
              </li>
            ))}
            {meetings.map((m) => (
              <li key={`${m.meeting_id}-${m.date}`}>
                <Link href={`/meetings/${m.meeting_id}`} className="font-semibold text-ink underline-offset-2 hover:underline">
                  {formatDay(m.date)} · {bodyName(m.body)}
                </Link>
                {m.agenda_item_title && <span className="text-muted"> · {m.agenda_item_title}</span>}
                {m.update_text && <span className="mt-0.5 block text-body line-clamp-2">{stripMarkers(m.update_text)}</span>}
              </li>
            ))}
          </ul>
          {change.entity_slug && (entity?.timeline.length ?? 0) > meetings.length && (
            <Link href={`/topics/${change.entity_slug}`} className="text-[13px] font-semibold text-ink underline underline-offset-2">
              All {entity!.timeline.length} mentions
            </Link>
          )}
        </DetailSection>
      )}

      {docs.length > 0 && (
        <DetailSection title={`Documents (${docs.length})`}>
          <ul className="flex flex-col gap-1 text-[13px]">
            {docs.slice(0, 5).map((d) => (
              <li key={d.url} className="truncate">
                <a href={d.url} className="text-sky underline underline-offset-2 hover:text-ink">{d.label}</a>
              </li>
            ))}
          </ul>
          {docs.length > 5 && (
            <a href={change.detail_url} className="text-[13px] font-semibold text-ink underline underline-offset-2">
              {docs.length - 5} more on the {Noun()}&apos;s page
            </a>
          )}
        </DetailSection>
      )}

      {record?.planner_name && (
        <p className="text-[13px] text-muted">
          {Noun()} contact: {record.planner_name}
          {record.planner_email && <> · {record.planner_email}</>}
        </p>
      )}
      {loading && <p className="text-[13px] text-muted">Loading the full record…</p>}

      <div className="flex flex-wrap gap-x-5 gap-y-1 border-t border-hairline-soft pt-3 text-[14px] font-semibold">
        {/* a project whose layer gives no page links to the layer itself: no link */}
        {!/\/FeatureServer\//.test(change.detail_url) && (
        <a href={change.detail_url} className="py-1.5 text-sky underline underline-offset-2 hover:text-ink">
          {change.kind === "private" && jurisdiction()?.display.map_feed?.record_link
            ? jurisdiction()!.display.map_feed!.record_link
            : <>Open the {noun()}&apos;s project page</>}
        </a>
        )}
        <Link href={`/development/${change.slug}`} className="py-1.5 text-ink underline underline-offset-2 hover:text-body">
          CouncilHound record
        </Link>
        <Link href={`/ask?q=${encodeURIComponent(`What's the latest on ${change.name}?`)}`} className="py-1.5 text-ink underline underline-offset-2 hover:text-body">
          Ask about it
        </Link>
        {heat && record?.has_evaluation && (
          <button
            type="button"
            aria-pressed={heatOn}
            onClick={() => (heatOn ? heat.hide() : heat.show(change.slug))}
            className="py-1.5 text-ink underline underline-offset-2 hover:text-body"
          >
            {heatOn ? "Hide spending heat" : "Show spending heat"}
          </button>
        )}
        <button type="button" onClick={onClose} className="ml-auto py-1.5 text-muted underline underline-offset-2 hover:text-ink">
          Close
        </button>
      </div>
    </div>
  );
}

function ChangeCard({
  change,
  number,
  open,
  onPick,
  cardRef,
}: {
  change: ProjectChangeItem;
  number: number;
  open: boolean;
  onPick: () => void;
  cardRef: (el: HTMLElement | null) => void;
}) {
  const feed = jurisdiction()?.display.map_feed;
  const splitKinds = feed?.kinds ?? true;
  // the County names its kinds itself and its project types say more
  // ("Road project", "Rezoning"); the City keeps City project / Private
  const kindLabel = !splitKinds || feed?.kind_labels
    ? change.project_type ?? kindName(change.kind)
    : kindName(change.kind);
  const picture = change.image_url ? (
    // the city's own picture of the project (its page's social-sharing image)
    // eslint-disable-next-line @next/next/no-img-element
    <img
      src={change.image_url}
      alt=""
      loading="lazy"
      className={open ? "h-[170px] w-full rounded-xl bg-card object-cover" : "aspect-[4/3] w-[104px] shrink-0 rounded-xl bg-card object-cover"}
    />
  ) : open || jurisdiction()?.display.map_feed?.no_photo === "" ? null : (
    <span className="flex aspect-[4/3] w-[104px] shrink-0 items-center justify-center rounded-xl bg-card text-center text-[11px] text-muted">
      {jurisdiction()?.display.map_feed?.no_photo ?? "No city photo"}
    </span>
  );
  return (
    <article
      ref={cardRef}
      id={`change-${change.slug}`}
      className={`ch-float scroll-mt-20 lg:scroll-mt-4 rounded-3xl p-3.5 ${open ? "ch-float--open" : "ch-float--card"}`}
    >
      {open && picture && <div className="mb-3">{picture}</div>}
      <div className="flex items-start gap-3.5">
        {!open && picture}
        <button
          type="button"
          onClick={onPick}
          aria-expanded={open}
          aria-controls={`change-detail-${change.slug}`}
          className={`flex min-w-0 flex-1 flex-col gap-1.5 text-left ${open ? "" : "min-h-[78px]"}`}
        >
          <span className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[12px] text-muted">
            <PinBadge kind={change.kind} number={number} size={20} />
            <span>{kindLabel}</span>
            <span aria-hidden="true">·</span>
            <span className={change.upcoming ? "font-semibold text-body" : undefined}>{dateLabel(change)}</span>
          </span>
          <span className={`${open ? "text-[21px]" : "text-[17px]"} font-semibold leading-snug tracking-[-0.2px] text-ink`}>
            {change.title ?? change.name}
          </span>
          {change.title && (
            <span className="text-[12px] text-muted">
              {change.name}
              {(change.companions ?? []).length > 0 && <> + {change.companions!.length} companion {change.companions!.length === 1 ? "case" : "cases"}</>}
              {applicantOf(change) && <> · {applicantOf(change)}</>}
            </span>
          )}
          {!open && (
            <>
              {change.change_kind !== "standing" && (
                <span className="text-[12px] font-semibold uppercase tracking-[0.06em] text-muted">{headlineOf(change.headline)}</span>
              )}
              {change.summary && <span className="text-[14px] leading-[1.45] text-body line-clamp-4">{change.summary}</span>}
            </>
          )}
        </button>
      </div>
      {open && <ProjectDetail change={change} onClose={onPick} />}
    </article>
  );
}

function Chip({ on, onClick, children }: { on: boolean; onClick: () => void; children: React.ReactNode }) {
  return (
    <button
      type="button"
      aria-pressed={on}
      onClick={onClick}
      className={`min-h-[40px] rounded-full border px-3.5 text-[14px] font-medium ${
        on ? "border-ink bg-ink text-canvas" : "border-hairline bg-white text-ink hover:border-ink"
      }`}
    >
      {children}
    </button>
  );
}

export default function MapHome({
  changes,
  standing = [],
  unavailable,
}: {
  changes: ProjectChangeItem[];
  standing?: ProjectChangeItem[];
  unavailable: boolean;
}) {
  const j = useJurisdiction();
  // map_bounds is [[south, west], [north, east]] in the config
  const homeBounds = useMemo<LngLatBoundsLike>(() => {
    const [[south, west], [north, east]] = j.display.map_bounds;
    return [
      [west, south],
      [east, north],
    ];
  }, [j]);
  const feedCopy = j.display.map_feed ?? {};
  const splitKinds = feedCopy.kinds ?? true;
  const [range, setRange] = useState<Range>(30);
  const [kind, setKind] = useState<Kind>("all");
  registerRoutes(changes);
  registerRoutes(standing);
  // the County's road and building projects carry no dates: picking them
  // shows every active one by stage instead of by change date
  const stageView = kind === "city" && standing.length > 0;
  const stages = useMemo(() => standing.map((c) => c.stage ?? "").filter((s, i, all) => s && all.indexOf(s) === i), [standing]);
  const [stage, setStage] = useState<string>("all");
  const [selected, setSelected] = useState<string | null>(null);
  const [touring, setTouring] = useState(false);
  const [showAll, setShowAll] = useState(false);
  const arrived = useRef(false);
  // the intro card steps aside once the reader takes hold of the map
  const [explored, setExplored] = useState(false);
  const [ready, setReady] = useState(false);
  const [theme, setTheme] = useState<MapTheme>(DEFAULT_THEME);
  const ui = THEMES[theme].ui;
  const [mapFailed, setMapFailed] = useState(false);
  // supervisor districts, drawn on request: who represents each part of the map
  const [showDistricts, setShowDistricts] = useState(false);
  const [districtMap, setDistrictMap] = useState<DistrictMap | null>(null);
  const [districtsFailed, setDistrictsFailed] = useState(false);
  // spending heat from the impact analyses: one project, or several added together
  const [heatOpen, setHeatOpen] = useState(false);
  const [heatPicked, setHeatPicked] = useState<string[]>([]);
  const heatControls = useMemo(
    () =>
      j.features.impact
        ? {
            picked: heatOpen ? heatPicked : [],
            show: (slug: string) => {
              setHeatPicked([slug]);
              setHeatOpen(true);
            },
            hide: () => setHeatOpen(false),
          }
        : null,
    [j.features.impact, heatOpen, heatPicked],
  );
  const districtPopup = useRef<Popup | null>(null);
  const districtsRef = useRef<DistrictMap | null>(null);
  districtsRef.current = districtMap;

  const container = useRef<HTMLDivElement>(null);
  const mapRef = useRef<MLMap | null>(null);
  const libRef = useRef<typeof import("maplibre-gl") | null>(null);
  const selectedRef = useRef<string | null>(null);
  selectedRef.current = selected;
  const markers = useRef<Map<string, { marker: Marker; el: HTMLButtonElement }>>(new Map());
  const cards = useRef<Map<string, HTMLElement>>(new Map());
  const feedRef = useRef<HTMLElement>(null);
  const pickRef = useRef<(slug: string) => void>(() => {});

  // a 30-day view that would be empty opens at 90 days instead
  useEffect(() => {
    if (!changes.some((c) => daysAgo(c.date) <= 30) && changes.length) setRange(90);
  }, [changes]);

  const visible = useMemo(
    () =>
      stageView
        ? standing.filter((c) => stage === "all" || c.stage === stage)
        : changes.filter((c) => daysAgo(c.date) <= range && (kind === "all" || c.kind === kind)),
    [changes, standing, stageView, stage, range, kind],
  );
  const numberOf = useMemo(() => new Map(visible.map((c, i) => [c.slug, i + 1])), [visible]);
  // which pins pulse: this week's changes, or the single newest in a quiet week
  const pulsing = useMemo(() => {
    const dated = visible.filter((c) => c.change_kind !== "standing");
    const recent = dated.filter((c) => daysAgo(c.date) <= PULSE_DAYS);
    const newest = dated.reduce<ProjectChangeItem | null>((a, c) => (!a || c.date > a.date ? c : a), null);
    return new Set((recent.length ? recent : newest ? [newest] : []).map((c) => c.slug));
  }, [visible]);
  const dense = visible.length > 14;
  const tourStops = useMemo(() => visible.slice(0, TOUR_STOPS), [visible]);
  const folded = !showAll && visible.length > FEED_FOLD + 2;
  const listed = folded ? visible.slice(0, FEED_FOLD) : visible;
  const current = visible.find((c) => c.slug === selected) ?? null;

  const pick = useCallback((slug: string, fromTour = false) => {
    if (!fromTour) setTouring(false);
    setSelected((prev) => (prev === slug && !fromTour ? null : slug));
  }, []);
  pickRef.current = (slug) => pick(slug);

  // ---- map setup -------------------------------------------------------
  useEffect(() => {
    let cancelled = false;
    let map: MLMap | null = null;
    (async () => {
      try {
        const maplibre = (await import("maplibre-gl")).default;
        if (cancelled || !container.current) return;
        libRef.current = maplibre;
        map = new maplibre.Map({
          container: container.current,
          style: process.env.NEXT_PUBLIC_MAP_STYLE_URL ?? THEMES[theme].style,
          // open on the jurisdiction itself, clear of the title card
          bounds: homeBounds,
          fitBoundsOptions: { padding: cameraPadding() },
          ...tilt(homeBounds),
          attributionControl: { compact: true },
          cooperativeGestures: false,
        });
        map.addControl(new maplibre.NavigationControl({ visualizePitch: true }), "top-right");
        map.on("error", (e) => {
          // a missing glyph or tile is noise; a failed style is not
          if (String(e?.error?.message ?? "").includes("style")) setMapFailed(true);
        });
        map.on("load", () => {
          if (!map) return;
          // phones: the credits open as two lines over the map's buttons;
          // start them folded behind their (i), as MapLibre does after a drag
          if (!window.matchMedia("(min-width: 640px)").matches) {
            container.current?.querySelector(".maplibregl-compact-show")?.classList.remove("maplibregl-compact-show");
          }
          if (theme === "paper") paintPaper(map);
          const light = THEMES[theme].ui === "light";
          const firstSymbol = map.getStyle().layers.find((l) => l.type === "symbol")?.id;
          const vectorSource = Object.entries(map.getStyle().sources).find(([, s]) => s.type === "vector")?.[0];
          if (vectorSource) {
            map.addLayer(
              {
                id: "ch-buildings-3d",
                type: "fill-extrusion",
                source: vectorSource,
                "source-layer": "building",
                minzoom: 13,
                paint: {
                  "fill-extrusion-color": light ? C.strong : C["map-panel"],
                  "fill-extrusion-height": ["coalesce", ["get", "render_height"], 6],
                  "fill-extrusion-base": ["coalesce", ["get", "render_min_height"], 0],
                  "fill-extrusion-opacity": 0.85,
                },
              },
              firstSymbol,
            );
          }
          // the jurisdiction's outline (public/boundaries/<slug>.geojson, from
          // the Census and the City's own boundary layer), so the record's
          // edge reads at a glance; a missing file just draws nothing
          map.addSource("ch-boundary", { type: "geojson", data: `/boundaries/${j.slug}.geojson` });
          map.addLayer(
            {
              id: "ch-boundary",
              type: "line",
              source: "ch-boundary",
              layout: { "line-join": "round" },
              paint: {
                "line-color": light ? C.ink : C["map-city"],
                "line-opacity": light ? 0.7 : 0.8,
                "line-width": ["interpolate", ["linear"], ["zoom"], 9, 2.2, 14, 3],
                "line-dasharray": [3, 2],
              },
            },
            firstSymbol,
          );
          map.addSource("ch-corridors", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
          map.addLayer({
            id: "ch-corridor-casing",
            type: "line",
            source: "ch-corridors",
            layout: { "line-cap": "round", "line-join": "round" },
            paint: {
              "line-color": light ? C.canvas : C["map-ground"],
              "line-width": ["case", ["get", "selected"], 13, 9],
            },
          });
          map.addLayer({
            id: "ch-corridor",
            type: "line",
            source: "ch-corridors",
            layout: { "line-cap": "round", "line-join": "round" },
            paint: {
              "line-color": light
                ? ["match", ["get", "kind"], "city", C.sky, C.hound]
                : ["match", ["get", "kind"], "city", C["map-city"], C["map-private"]],
              "line-width": ["case", ["get", "selected"], 7, 4.5],
            },
          });
          map.on("dragstart", () => setExplored(true));
          map.on("wheel", () => setExplored(true));
          map.on("click", "ch-corridor", (e) => {
            const slug = e.features?.[0]?.properties?.slug;
            if (slug) pickRef.current(String(slug));
          });
          map.on("mouseenter", "ch-corridor", () => map && (map.getCanvas().style.cursor = "pointer"));
          map.on("mouseleave", "ch-corridor", () => map && (map.getCanvas().style.cursor = ""));
          // the arrival: start higher and flat; the first fit below eases down
          // into the tilted view (skipped for reduced motion)
          if (!prefersReducedMotion()) map.jumpTo({ zoom: map.getZoom() - 1.3, pitch: 0, bearing: 0 });
          mapRef.current = map;
          setReady(true);
        });
      } catch {
        setMapFailed(true);
      }
    })();
    return () => {
      cancelled = true;
      markers.current.forEach(({ marker }) => marker.remove());
      markers.current.clear();
      map?.remove();
      mapRef.current = null;
      setReady(false);
    };
  }, [theme]);

  // ?map=paper|positron|dark, to compare the looks side by side
  useEffect(() => {
    const asked = new URLSearchParams(window.location.search).get("map");
    if (isTheme(asked)) setTheme(asked);
  }, []);

  // ---- district outlines: fetched the first time they're switched on -----
  useEffect(() => {
    if (!showDistricts || districtMap || !j.districts) return;
    let cancelled = false;
    fetch(`${PUBLIC_API}/districts/`)
      .then((r) => (r.ok ? r.json() : Promise.reject(r.status)))
      .then((d: DistrictMap) => !cancelled && setDistrictMap(d))
      .catch(() => !cancelled && setDistrictsFailed(true));
    return () => {
      cancelled = true;
    };
  }, [showDistricts, districtMap, j.districts]);

  useEffect(() => {
    const map = mapRef.current;
    const maplibre = libRef.current;
    if (!ready || !map || !maplibre) return;
    const light = THEMES[theme].ui === "light";
    if (!map.getSource("ch-districts")) {
      map.addSource("ch-districts", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
      // under the project corridors and pins, over the base map
      const below = map.getLayer("ch-corridor-casing") ? "ch-corridor-casing" : undefined;
      map.addLayer(
        { id: "ch-district-fill", type: "fill", source: "ch-districts", paint: { "fill-color": light ? C.plum : C["map-city"], "fill-opacity": 0.04 } },
        below,
      );
      map.addLayer(
        {
          id: "ch-district-line",
          type: "line",
          source: "ch-districts",
          layout: { "line-join": "round" },
          paint: { "line-color": light ? C.plum : C["map-city"], "line-width": 2, "line-opacity": 0.75, "line-dasharray": [3, 2] },
        },
        below,
      );
      // label with the base style's own font, so the glyphs exist
      const font = map
        .getStyle()
        .layers.map((l) => (l.type === "symbol" ? (l.layout?.["text-font"] as string[] | undefined) : undefined))
        .find((f) => Array.isArray(f));
      if (font) {
        map.addLayer({
          id: "ch-district-label",
          type: "symbol",
          source: "ch-districts",
          maxzoom: 13,
          layout: { "text-field": ["get", "label"], "text-font": font, "text-size": 13, "text-letter-spacing": 0.08, "text-transform": "uppercase" },
          paint: {
            "text-color": light ? C.plum : C["map-city"],
            "text-halo-color": light ? C.canvas : C["map-ground"],
            "text-halo-width": 1.5,
          },
        });
      }
      map.on("click", "ch-district-fill", (e) => {
        const name = e.features?.[0]?.properties?.name;
        const feature = districtsRef.current?.features.find((f) => f.properties.name === name);
        if (!feature) return;
        districtPopup.current?.remove();
        districtPopup.current = new maplibre.Popup({ closeButton: true, maxWidth: "280px", className: "ch-district-popup" })
          .setLngLat(e.lngLat)
          .setDOMContent(districtCard(feature.properties.name, feature.properties.seats, districtsRef.current?.label ?? "District"))
          .addTo(map);
      });
    }
    const source = map.getSource("ch-districts") as GeoJSONSource | undefined;
    source?.setData({
      type: "FeatureCollection",
      features:
        showDistricts && districtMap
          ? districtMap.features.map((f) => ({
              type: "Feature" as const,
              geometry: f.geometry as GeoJSON.Geometry,
              properties: { name: f.properties.name, label: f.properties.name },
            }))
          : [],
    });
    if (!showDistricts) districtPopup.current?.remove();
  }, [ready, theme, showDistricts, districtMap]);
  // ---- pins and corridor lines follow the filters ------------------------
  useEffect(() => {
    const map = mapRef.current;
    const maplibre = libRef.current;
    if (!ready || !map || !maplibre) return;
    {
      markers.current.forEach(({ marker }) => marker.remove());
      markers.current.clear();
      const stacked = new Map<string, number>(); // the city lists some sites twice
      for (const c of visible) {
        if (c.lat == null || c.lng == null) continue;
        const n = numberOf.get(c.slug)!;
        const spot = `${c.lat.toFixed(5)},${c.lng.toFixed(5)}`;
        const below = stacked.get(spot) ?? 0;
        stacked.set(spot, below + 1);
        const el = document.createElement("button");
        el.type = "button";
        const on = c.slug === selectedRef.current;
        el.className = `ch-pin ch-pin--${c.kind}${pulsing.has(c.slug) ? " ch-pin--fresh" : ""}${dense ? " ch-pin--dense" : ""}${on ? " ch-pin--selected" : ""}`;
        el.setAttribute("aria-pressed", on ? "true" : "false");
        el.setAttribute("aria-label", `${n}. ${c.title ?? c.name}, ${(c.project_type ?? kindName(c.kind)).toLowerCase()}`);
        el.innerHTML = `<span class="ch-pin__shape"><span class="ch-pin__num">${n}</span></span><span class="ch-pin__label"></span>`;
        (el.querySelector(".ch-pin__label") as HTMLElement).textContent = c.title ?? c.name;
        el.addEventListener("click", (ev) => {
          ev.stopPropagation();
          pickRef.current(c.slug);
        });
        const marker = new maplibre.Marker({ element: el, offset: [below * 30, below * -6] })
          .setLngLat([c.lng, c.lat])
          .addTo(map);
        markers.current.set(c.slug, { marker, el });
      }
      const source = map.getSource("ch-corridors") as GeoJSONSource | undefined;
      source?.setData({
        type: "FeatureCollection",
        features: visible
          .filter((c) => corridorOf(c.slug))
          .map((c) => ({
            type: "Feature" as const,
            properties: { slug: c.slug, kind: c.kind, selected: false },
            geometry: { type: "LineString" as const, coordinates: corridorOf(c.slug)!.coordinates },
          })),
      });
    }
  }, [ready, visible, numberOf, pulsing, dense]);

  // ---- selection: pin state, corridor emphasis, camera, feed scroll ------
  const wholeCity = useCallback(() => {
    const map = mapRef.current;
    if (!map) return;
    const pts = visible.flatMap((c) => [
      ...(c.lat != null && c.lng != null ? [[c.lng, c.lat] as [number, number]] : []),
      ...(corridorOf(c.slug)?.coordinates ?? []),
    ]);
    if (!pts.length) {
      map.fitBounds(homeBounds, { padding: cameraPadding(), ...tilt(homeBounds) });
      return;
    }
    const lngs = pts.map((p) => p[0]);
    const lats = pts.map((p) => p[1]);
    const bounds: LngLatBoundsLike = [
      [Math.min(...lngs), Math.min(...lats)],
      [Math.max(...lngs), Math.max(...lats)],
    ];
    const first = !arrived.current;
    arrived.current = true;
    map.fitBounds(bounds, {
      padding: cameraPadding(),
      maxZoom: 15,
      ...tilt(bounds),
      duration: first ? 2600 : 1400,
      ...(first ? { easing: (t: number) => 1 - Math.pow(1 - t, 3) } : {}),
    });
  }, [visible, homeBounds]);

  useEffect(() => {
    const map = mapRef.current;
    markers.current.forEach(({ el }, slug) => {
      const on = slug === selected;
      el.classList.toggle("ch-pin--selected", on);
      el.setAttribute("aria-pressed", on ? "true" : "false");
      el.style.zIndex = on ? "5" : "";
    });
    if (!ready || !map) return;
    const source = map.getSource("ch-corridors") as GeoJSONSource | undefined;
    source?.setData({
      type: "FeatureCollection",
      features: visible
        .filter((c) => corridorOf(c.slug))
        .map((c) => ({
          type: "Feature" as const,
          properties: { slug: c.slug, kind: c.kind, selected: c.slug === selected },
          geometry: { type: "LineString" as const, coordinates: corridorOf(c.slug)!.coordinates },
        })),
    });

    if (!current) {
      wholeCity();
      return;
    }
    const corridor = corridorOf(current.slug);
    if (corridor) {
      const lngs = corridor.coordinates.map((p) => p[0]);
      const lats = corridor.coordinates.map((p) => p[1]);
      map.fitBounds(
        [
          [Math.min(...lngs), Math.min(...lats)],
          [Math.max(...lngs), Math.max(...lats)],
        ],
        { padding: cameraPadding(), pitch: 50, bearing: -30, maxZoom: 16, duration: 2200 },
      );
    } else if (current.lat != null && current.lng != null) {
      map.flyTo({
        center: [current.lng, current.lat],
        zoom: 16.4,
        pitch: 58,
        bearing: -25,
        speed: 0.9,
        curve: 1.5,
        // offset, not padding: flyTo's padding would stick to the map and
        // stack onto every later fitBounds
        offset: (() => {
          const p = cameraPadding();
          return [(p.left - p.right) / 2, (p.top - p.bottom) / 2] as [number, number];
        })(),
      });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selected, ready, visible]);

  useEffect(() => {
    if (!selected) return;
    const card = cards.current.get(selected);
    const feed = feedRef.current;
    if (!card || !feed) return;
    const behavior = prefersReducedMotion() ? "auto" : "smooth";
    if (feed.scrollHeight > feed.clientHeight + 1 && getComputedStyle(feed).overflowY === "auto") {
      // wide screens: scroll the feed column only, never the page under the map
      const top = card.getBoundingClientRect().top - feed.getBoundingClientRect().top + feed.scrollTop - 16;
      const bottom = top + card.offsetHeight + 32;
      if (top < feed.scrollTop || bottom > feed.scrollTop + feed.clientHeight) {
        const tall = bottom - top > feed.clientHeight;
        feed.scrollTo({ top: tall || top < feed.scrollTop ? top : bottom - feed.clientHeight, behavior });
      }
    } else {
      card.scrollIntoView({ behavior, block: "nearest" });
    }
  }, [selected, showAll]);

  // a pin picked past the fold opens the rest of the list, so its card exists
  useEffect(() => {
    if (selected && !showAll && visible.findIndex((c) => c.slug === selected) >= FEED_FOLD) setShowAll(true);
  }, [selected, showAll, visible]);

  // a selection the filters hide is dropped
  useEffect(() => {
    if (selected && !visible.some((c) => c.slug === selected)) setSelected(null);
  }, [visible, selected]);

  // ---- the tour: the newest changes in order, map and feed together -----
  const tourTo = useCallback(
    (step: number) => {
      const at = tourStops.findIndex((c) => c.slug === selectedRef.current);
      const next = tourStops[(at === -1 ? 0 : at + step + tourStops.length) % tourStops.length];
      if (next) pick(next.slug, true);
    },
    [tourStops, pick],
  );
  useEffect(() => {
    if (!touring) return;
    if (!tourStops.length) {
      setTouring(false);
      return;
    }
    const at = tourStops.findIndex((c) => c.slug === selected);
    if (at === -1) {
      pick(tourStops[0].slug, true);
      return;
    }
    const timer = window.setTimeout(() => {
      if (at + 1 >= tourStops.length) {
        setTouring(false);
        setSelected(null);
      } else {
        pick(tourStops[at + 1].slug, true);
      }
    }, TOUR_STEP_MS);
    return () => window.clearTimeout(timer);
  }, [touring, selected, tourStops, pick]);

  const toggleTour = () => {
    if (touring) {
      setTouring(false);
      return;
    }
    setSelected(null);
    setTouring(true);
  };

  const n = visible.length;
  const tourPosition = touring && current ? `${numberOf.get(current.slug)} of ${tourStops.length}` : null;
  const tourLabel = n > tourStops.length ? `Tour the ${tourStops.length} newest` : "Tour the changes";

  return (
    <HeatContext.Provider value={heatControls}>
    <div data-map-ui={ui} data-map-home className="relative flex flex-col lg:block lg:min-h-0 lg:flex-1">
      {/* wide screens: the map fills the page and the changes float over its right side */}
      <section aria-label="Map of recent project changes" className="relative scroll-mt-16 h-[62vh] min-h-[420px] bg-[var(--ch-ground)] lg:absolute lg:inset-0 lg:h-auto lg:min-h-0">
        {/* inline: maplibre's own .maplibregl-map class sets position: relative */}
        <div ref={container} style={{ position: "absolute", inset: 0 }} />
        {mapFailed && (
          <p className="absolute inset-x-6 top-1/2 -translate-y-1/2 text-center text-[14px] text-[color:var(--ch-panel-text)]">
            The map didn&apos;t load. The changes are listed beside it.
          </p>
        )}

        {/* the intro steps aside once a change is picked: on a narrow map it sat on top of the selected pin */}
        <div data-map-intro className={`pointer-events-none absolute left-4 top-4 hidden max-w-[340px] rounded-3xl border border-[color:var(--ch-panel-border)] bg-[var(--ch-panel-bg)] p-5 transition-opacity duration-300 xl:block ${selected || explored || heatOpen ? "opacity-0" : "opacity-100"}`} aria-hidden={selected || explored || heatOpen ? true : undefined}>
          <p className="text-[12px] font-semibold uppercase tracking-[0.08em] text-[color:var(--ch-panel-text)]">{j.name}</p>
          <h1 className="mt-1.5 font-display text-[30px] font-medium leading-[1.1] text-[color:var(--ch-panel-strong)]">
            See what changed, where it changed
          </h1>
          <p className="mt-2 text-[14px] leading-normal text-[color:var(--ch-panel-text)]">
            {feedCopy.intro ?? <>Updates from the city&apos;s project pages, pinned to the street they affect. Pick a change to fly there.</>}
          </p>
        </div>

        {heatOpen && (
          <ImpactHeat mapRef={mapRef} ready={ready} picked={heatPicked} onPick={setHeatPicked} onClose={() => setHeatOpen(false)} />
        )}

        <div className="pointer-events-none absolute inset-x-4 bottom-9 flex flex-wrap items-end justify-between gap-3 lg:right-[456px] xl:right-[516px]">
          <div className="pointer-events-auto flex flex-wrap items-center gap-x-4 gap-y-2 rounded-2xl border border-[color:var(--ch-panel-border)] bg-[var(--ch-panel-bg)] px-3 py-2 text-[12px] text-[color:var(--ch-panel-text)] sm:px-4 sm:py-3 sm:text-[13px]">
            {splitKinds ? (
              <>
                <span className="flex items-center gap-2">
                  <span aria-hidden="true" className="h-[11px] w-[11px] rotate-45 rounded-sm bg-[var(--ch-city)]" />
                  {kindName("city")}
                </span>
                <span className="flex items-center gap-2">
                  <span aria-hidden="true" className="h-[13px] w-[13px] rounded-full bg-[var(--ch-private)]" />
                  {kindName("private")}
                </span>
              </>
            ) : (
              <span className="flex items-center gap-2">
                <span aria-hidden="true" className="h-[13px] w-[13px] rounded-full bg-[var(--ch-private)]" />
                Zoning case
              </span>
            )}
            <span className="hidden items-center gap-2 sm:flex">
              <span aria-hidden="true" className="h-[12px] w-[12px] rounded-full border-2 border-[color:var(--ch-panel-text)]" />
              Pulsing: newest changes
            </span>
          </div>
          {/* phones: one row that scrolls sideways, so the buttons keep off the map */}
          <div className="pointer-events-auto -mx-4 flex gap-2 overflow-x-auto px-4 [scrollbar-width:none] sm:mx-0 sm:flex-wrap sm:overflow-visible sm:px-0 [&::-webkit-scrollbar]:hidden">
            <button
              type="button"
              onClick={toggleTour}
              aria-pressed={touring}
              disabled={!n}
              className="flex min-h-[40px] shrink-0 items-center gap-2 rounded-2xl bg-[var(--ch-tour-bg)] px-3.5 text-[13px] sm:min-h-[46px] sm:gap-2.5 sm:px-4 sm:text-[14px] font-semibold text-[color:var(--ch-tour-text)] disabled:opacity-60"
            >
              <svg aria-hidden="true" width="14" height="14" viewBox="0 0 14 14">
                {touring ? <path d="M3 2 H6 V12 H3 Z M8 2 H11 V12 H8 Z" fill="currentColor" /> : <path d="M3 1.5 L12 7 L3 12.5 Z" fill="currentColor" />}
              </svg>
              {touring ? (
                `Pause tour${tourPosition ? ` (${tourPosition})` : ""}`
              ) : (
                <>
                  <span className="sm:hidden">Tour</span>
                  <span className="hidden sm:inline">{tourLabel}</span>
                </>
              )}
            </button>
            {touring && tourStops.length > 1 && (
              <span className="flex shrink-0 overflow-hidden rounded-2xl border border-[color:var(--ch-panel-border)] bg-[var(--ch-panel-bg)] text-[color:var(--ch-panel-strong)]">
                <button type="button" onClick={() => tourTo(-1)} aria-label="Previous stop" className="min-h-[40px] px-3.5 text-[18px] sm:min-h-[46px] leading-none hover:bg-[var(--ch-ground)]">
                  ‹
                </button>
                <button type="button" onClick={() => tourTo(1)} aria-label="Next stop" className="min-h-[40px] border-l sm:min-h-[46px] border-[color:var(--ch-panel-border)] px-3.5 text-[18px] leading-none hover:bg-[var(--ch-ground)]">
                  ›
                </button>
              </span>
            )}
            <button
              type="button"
              onClick={() => {
                setTouring(false);
                setSelected(null);
                wholeCity();
              }}
              className="min-h-[40px] shrink-0 whitespace-nowrap rounded-2xl border border-[color:var(--ch-panel-border)] bg-[var(--ch-panel-bg)] px-3.5 text-[13px] sm:min-h-[46px] sm:px-4 sm:text-[14px] font-semibold text-[color:var(--ch-panel-strong)]"
            >
              Whole {noun()}
            </button>
            {j.features.impact && (
              <button
                type="button"
                onClick={() => setHeatOpen((v) => !v)}
                aria-pressed={heatOpen}
                className={`min-h-[40px] shrink-0 whitespace-nowrap rounded-2xl border px-3.5 text-[13px] font-semibold sm:min-h-[46px] sm:px-4 sm:text-[14px] ${
                  heatOpen
                    ? "border-transparent bg-[var(--ch-tour-bg)] text-[color:var(--ch-tour-text)]"
                    : "border-[color:var(--ch-panel-border)] bg-[var(--ch-panel-bg)] text-[color:var(--ch-panel-strong)]"
                }`}
                title="Where each project's new spending would land, from the impact analyses"
              >
                {heatOpen ? "Hide spending heat" : "Spending heat"}
              </button>
            )}
            {j.districts && (
              <button
                type="button"
                onClick={() => setShowDistricts((v) => !v)}
                aria-pressed={showDistricts}
                className={`min-h-[40px] shrink-0 whitespace-nowrap rounded-2xl border px-3.5 text-[13px] font-semibold sm:min-h-[46px] sm:px-4 sm:text-[14px] ${
                  showDistricts
                    ? "border-transparent bg-[var(--ch-tour-bg)] text-[color:var(--ch-tour-text)]"
                    : "border-[color:var(--ch-panel-border)] bg-[var(--ch-panel-bg)] text-[color:var(--ch-panel-strong)]"
                }`}
                title={districtsFailed ? "The district map didn't load" : `Show who represents each ${j.districts.label.toLowerCase()}`}
              >
                {districtsFailed ? "Districts unavailable" : showDistricts ? "Hide districts" : "Show districts"}
              </button>
            )}
          </div>
        </div>
      </section>

      <aside
        ref={feedRef}
        aria-label="Recent changes"
        // the gaps between the floating cards let clicks and drags through to the map
        className="ch-feed flex flex-col gap-4 bg-soft px-4 pb-8 pt-6 sm:px-6 lg:pointer-events-none lg:absolute lg:inset-y-0 lg:right-0 lg:w-[440px] lg:gap-3 lg:overflow-y-auto lg:bg-transparent lg:px-4 lg:py-4 xl:w-[500px] lg:[&>*]:pointer-events-auto"
      >
        <div className="ch-float flex flex-col gap-3 lg:rounded-3xl lg:p-4">
        <div className="flex flex-col gap-1.5">
          <p className="text-[12px] font-semibold uppercase tracking-[0.08em] text-muted">
            {stageView ? "Projects by stage" : "Recent changes"}
          </p>
          <h2 className="font-display text-[26px] font-medium leading-tight text-ink">
            {stageView
              ? `${n} active ${kindName("city")}${n === 1 ? "" : "s"}${stage === "all" ? "" : ` · ${stage}`}`
              : `${n} ${splitKinds ? (n === 1 ? "project changed" : "projects changed") : n === 1 ? "case moved" : "cases moved"} in the last ${range} days`}
          </h2>
          <p className="text-[14px] leading-normal text-body">
            {stageView ? (
              <>
                These project lists don&apos;t date their stage changes, so every active project is shown by where it
                stands now. Numbers match the pins on the map.
              </>
            ) : feedCopy.source_note ?? (
              <>
                Read from the City&apos;s project pages, which carry no update dates: CouncilHound rereads them and notes
                what&apos;s new. Numbers match the pins on the map.
              </>
            )}
          </p>
        </div>

        <div className="flex flex-wrap gap-x-5 gap-y-2">
          {stageView ? (
            <div role="group" aria-label="Stage" className="flex flex-wrap gap-1.5">
              <Chip on={stage === "all"} onClick={() => { setTouring(false); setSelected(null); setStage("all"); }}>All stages</Chip>
              {stages.map((s) => (
                <Chip key={s} on={stage === s} onClick={() => { setTouring(false); setSelected(null); setStage(s); }}>
                  {s} ({standing.filter((c) => c.stage === s).length})
                </Chip>
              ))}
            </div>
          ) : (
            <div role="group" aria-label="Time range" className="flex gap-1.5">
              <Chip on={range === 30} onClick={() => { setTouring(false); setRange(30); }}>30 days</Chip>
              <Chip on={range === 90} onClick={() => { setTouring(false); setRange(90); }}>90 days</Chip>
            </div>
          )}
          {splitKinds && (
            <div role="group" aria-label="Project type" className="flex gap-1.5">
              <Chip on={kind === "all"} onClick={() => { setTouring(false); setKind("all"); }}>All</Chip>
              <Chip
                on={kind === "city"}
                onClick={() => {
                  setTouring(false);
                  setSelected(null);
                  setKind("city");
                  // open the stage view on the stage furthest along (construction)
                  if (stage === "all" && stages.length) setStage(stages[0]);
                }}
              >
                {feedCopy.kind_chips?.city ?? "City"}
              </Chip>
              <Chip on={kind === "private"} onClick={() => { setTouring(false); setKind("private"); }}>
                {feedCopy.kind_chips?.private ?? "Private"}
              </Chip>
            </div>
          )}
        </div>
        </div>

        {unavailable && (
          <p className="ch-float ch-float--card rounded-3xl p-5 text-[14px] leading-normal text-body">
            The project record is unavailable right now. Try again in a minute.
          </p>
        )}
        {!unavailable && n === 0 && (
          <p className="ch-float ch-float--card rounded-3xl p-5 text-[14px] leading-normal text-body">
            No changes match these filters. Try 90 days, or all project types.
          </p>
        )}

        <ol className="flex flex-col gap-3">
          {listed.map((c) => (
            <li key={c.slug}>
              <ChangeCard
                change={c}
                number={numberOf.get(c.slug)!}
                open={selected === c.slug}
                onPick={() => pick(c.slug)}
                cardRef={(el) => {
                  if (el) cards.current.set(c.slug, el);
                  else cards.current.delete(c.slug);
                }}
              />
            </li>
          ))}
        </ol>
        {folded && (
          <button
            type="button"
            onClick={() => setShowAll(true)}
            className="ch-float ch-float--card min-h-[44px] rounded-full px-4 text-[14px] font-semibold text-ink"
          >
            Show all {n} changes
          </button>
        )}

        <p className="ch-float text-[14px] leading-relaxed text-body lg:rounded-2xl lg:px-4 lg:py-3">
          <Link href="/topics?official=true" className="font-semibold text-ink underline underline-offset-2">
            Browse every project
          </Link>
          , see{" "}
          <Link href="/map" className="font-semibold text-ink underline underline-offset-2">
            every place named in {j.identity.record_phrase}
          </Link>
          , or read{" "}
          <Link href="/briefing" className="font-semibold text-ink underline underline-offset-2">
            this week&apos;s briefing
          </Link>
          .
        </p>
      </aside>
    </div>
    </HeatContext.Provider>
  );
}
