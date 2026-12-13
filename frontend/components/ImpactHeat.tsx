"use client";

import type { ImageSource, Map as MLMap } from "maplibre-gl";
import Link from "next/link";
import { createContext, useEffect, useMemo, useState, type MutableRefObject } from "react";

// ---------------------------------------------------------------------------
// Spending heat on the home map: the impact analyses' "dollars a year at
// each business" points, drawn for one project or summed over a chosen set.
//
// Every project is drawn against the SAME dollar scale. The picked projects'
// dollars are added per business, spread over the ground with a fixed-width
// blur, and coloured by dollars a year per acre on a log scale that never
// changes, so a small project stays faint beside a large one and three
// projects together read as their true sum.
// ---------------------------------------------------------------------------

const PUBLIC_API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export interface HeatProject {
  slug: string;
  name: string;
  official_status: string | null;
  kind: "development" | "trail" | "bike" | null;
  total_usd: number;
  values: [number, number][]; // [index into points, dollars a year]
}
export interface HeatData {
  points: [number, number][]; // lng, lat
  projects: HeatProject[];
}

/** What a project card needs to put its own heat on the map. */
export const HeatContext = createContext<{ picked: string[]; show: (slug: string) => void; hide: () => void } | null>(null);

// the fixed scale: dollars a year per acre, one colour step per factor of ten
const SCALE_LOW = 1_000;
const SCALE_HIGH = 1_000_000;
const TICKS = ["$1k", "$10k", "$100k", "$1M"];
// light to dark so more spending reads heavier on the paper map (a data
// ramp, like the analysis pages' viridis: not UI tokens)
const RAMP: [number, number, number][] = [
  [252, 236, 174], [254, 190, 120], [247, 130, 94], [214, 76, 108], [158, 47, 127], [95, 24, 127], [44, 17, 95],
];
const RAMP_CSS = `linear-gradient(to right, ${RAMP.map((c) => `rgb(${c.join(",")})`).join(", ")})`;

const CELL_M = 20; // grid cell
const BLUR_M = 60; // gaussian sigma: about a block
const PAD_M = 400;
const SQ_M_PER_ACRE = 4046.86;
const SOURCE = "ch-heat";

function ramp(t: number): [number, number, number] {
  const x = Math.min(Math.max(t, 0), 1) * (RAMP.length - 1);
  const i = Math.min(Math.floor(x), RAMP.length - 2);
  const f = x - i;
  return [0, 1, 2].map((k) => Math.round(RAMP[i][k] + f * (RAMP[i + 1][k] - RAMP[i][k]))) as [number, number, number];
}

function blur(grid: Float32Array, cols: number, rows: number): Float32Array {
  const sigma = BLUR_M / CELL_M;
  const reach = Math.ceil(sigma * 3);
  const kernel: number[] = [];
  let sum = 0;
  for (let k = -reach; k <= reach; k++) {
    const w = Math.exp(-(k * k) / (2 * sigma * sigma));
    kernel.push(w);
    sum += w;
  }
  const across = new Float32Array(grid.length);
  for (let r = 0; r < rows; r++) {
    for (let c = 0; c < cols; c++) {
      const v = grid[r * cols + c];
      if (!v) continue;
      for (let k = -reach; k <= reach; k++) {
        const cc = c + k;
        if (cc >= 0 && cc < cols) across[r * cols + cc] += (v * kernel[k + reach]) / sum;
      }
    }
  }
  const out = new Float32Array(grid.length);
  for (let r = 0; r < rows; r++) {
    for (let c = 0; c < cols; c++) {
      const v = across[r * cols + c];
      if (!v) continue;
      for (let k = -reach; k <= reach; k++) {
        const rr = r + k;
        if (rr >= 0 && rr < rows) out[rr * cols + c] += (v * kernel[k + reach]) / sum;
      }
    }
  }
  return out;
}

type Corners = [[number, number], [number, number], [number, number], [number, number]];

/** The picked projects' dollars, summed and painted as one picture laid
 * over the map. Returns null when nothing is picked. */
function paint(data: HeatData, picked: HeatProject[]): { url: string; coordinates: Corners } | null {
  if (!picked.length || !data.points.length) return null;
  let west = Infinity, east = -Infinity, south = Infinity, north = -Infinity;
  for (const [lng, lat] of data.points) {
    west = Math.min(west, lng);
    east = Math.max(east, lng);
    south = Math.min(south, lat);
    north = Math.max(north, lat);
  }
  const mPerLat = 110_950;
  const mPerLng = 111_320 * Math.cos((((south + north) / 2) * Math.PI) / 180);
  west -= PAD_M / mPerLng;
  east += PAD_M / mPerLng;
  south -= PAD_M / mPerLat;
  north += PAD_M / mPerLat;
  const cols = Math.min(1200, Math.ceil(((east - west) * mPerLng) / CELL_M));
  const rows = Math.min(1200, Math.ceil(((north - south) * mPerLat) / CELL_M));
  const grid = new Float32Array(cols * rows);
  for (const project of picked) {
    for (const [at, usd] of project.values) {
      const point = data.points[at];
      if (!point) continue;
      const c = Math.min(cols - 1, Math.floor(((point[0] - west) / (east - west)) * cols));
      const r = Math.min(rows - 1, Math.floor(((north - point[1]) / (north - south)) * rows));
      grid[r * cols + c] += usd;
    }
  }
  const smooth = blur(grid, cols, rows);
  const cellAcres = (((east - west) * mPerLng) / cols) * (((north - south) * mPerLat) / rows) / SQ_M_PER_ACRE;
  const canvas = document.createElement("canvas");
  canvas.width = cols;
  canvas.height = rows;
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;
  const image = ctx.createImageData(cols, rows);
  const span = Math.log10(SCALE_HIGH / SCALE_LOW);
  for (let i = 0; i < smooth.length; i++) {
    const perAcre = smooth[i] / cellAcres;
    if (perAcre < SCALE_LOW * 0.4) continue;
    const [r, g, b] = ramp(Math.log10(perAcre / SCALE_LOW) / span);
    // fades in just under the bottom of the scale so the edge isn't a hard line
    const alpha = Math.min(1, Math.log10(perAcre / (SCALE_LOW * 0.4)) / 0.8);
    image.data[i * 4] = r;
    image.data[i * 4 + 1] = g;
    image.data[i * 4 + 2] = b;
    image.data[i * 4 + 3] = Math.round(alpha * 255);
  }
  ctx.putImageData(image, 0, 0);
  return {
    url: canvas.toDataURL("image/png"),
    coordinates: [[west, north], [east, north], [east, south], [west, south]],
  };
}

export const dollars = (usd: number) =>
  usd >= 1e6 ? `$${(usd / 1e6).toFixed(usd >= 1e7 ? 0 : 1)}M` : usd >= 1e3 ? `$${Math.round(usd / 1e3)}k` : `$${Math.round(usd)}`;

const GROUP_ORDER = ["Approved", "Under Construction", "Under Review", "Pre-Application"];
const STREET_PROJECTS = "Trails and bike lanes";
const groupOf = (p: HeatProject) => p.official_status ?? (p.kind === "development" ? "Other" : STREET_PROJECTS);

export default function ImpactHeat({
  mapRef,
  ready,
  picked,
  onPick,
  onClose,
}: {
  mapRef: MutableRefObject<MLMap | null>;
  ready: boolean;
  picked: string[];
  onPick: (slugs: string[]) => void;
  onClose: () => void;
}) {
  const [data, setData] = useState<HeatData | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let live = true;
    fetch(`${PUBLIC_API}/development/impact-heat`)
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(String(r.status)))))
      .then((d: HeatData) => live && setData(d))
      .catch(() => live && setFailed(true));
    return () => {
      live = false;
    };
  }, []);

  const chosen = useMemo(() => (data ? data.projects.filter((p) => picked.includes(p.slug)) : []), [data, picked]);
  const missing = data ? picked.filter((slug) => !data.projects.some((p) => p.slug === slug)) : [];
  const total = chosen.reduce((sum, p) => sum + p.total_usd, 0);
  const groups = useMemo(() => {
    const by = new Map<string, HeatProject[]>();
    for (const p of data?.projects ?? []) by.set(groupOf(p), [...(by.get(groupOf(p)) ?? []), p]);
    const rank = (g: string) => (GROUP_ORDER.includes(g) ? GROUP_ORDER.indexOf(g) : g === STREET_PROJECTS ? 98 : 50);
    return Array.from(by.entries()).sort((a, b) => rank(a[0]) - rank(b[0]));
  }, [data]);

  // the picture on the map: repainted whenever the picked set changes, and
  // put back if the map itself was rebuilt
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !ready || !data) return;
    const picture = paint(data, chosen);
    const source = map.getSource(SOURCE) as ImageSource | undefined;
    if (!picture) {
      if (map.getLayer(SOURCE)) map.removeLayer(SOURCE);
      if (source) map.removeSource(SOURCE);
      return;
    }
    if (source) {
      source.updateImage(picture);
    } else {
      map.addSource(SOURCE, { type: "image", ...picture });
      map.addLayer(
        {
          id: SOURCE,
          type: "raster",
          source: SOURCE,
          paint: { "raster-opacity": 0.78, "raster-fade-duration": 0, "raster-resampling": "linear" },
        },
        // on the ground: under the 3D buildings, the outline, routes and street names
        map.getLayer("ch-buildings-3d") ? "ch-buildings-3d" : map.getLayer("ch-boundary") ? "ch-boundary" : undefined,
      );
    }
  }, [mapRef, ready, data, chosen]);

  // closing the panel takes the heat off the map
  useEffect(() => {
    const ref = mapRef;
    return () => {
      const map = ref.current;
      if (!map || !map.getStyle()) return;
      if (map.getLayer(SOURCE)) map.removeLayer(SOURCE);
      if (map.getSource(SOURCE)) map.removeSource(SOURCE);
    };
  }, [mapRef]);

  const toggle = (slug: string) => onPick(picked.includes(slug) ? picked.filter((s) => s !== slug) : [...picked, slug]);
  const chip = "rounded-full border border-[color:var(--ch-panel-border)] px-2.5 py-1 text-[12px] font-semibold text-[color:var(--ch-panel-strong)] hover:bg-[var(--ch-ground)]";

  return (
    <div
      role="region"
      aria-label="Spending heat"
      className="absolute inset-x-3 top-3 z-10 flex max-h-[44%] flex-col gap-2.5 overflow-y-auto rounded-3xl border border-[color:var(--ch-panel-border)] bg-[var(--ch-panel-bg)] p-3 text-[color:var(--ch-panel-text)] lg:inset-x-auto lg:left-4 lg:top-4 lg:max-h-[calc(100%-150px)] lg:w-[340px] lg:gap-3 lg:p-4"
    >
      <div className="flex items-start justify-between gap-3">
        <div>
          <p className="hidden text-[12px] font-semibold uppercase tracking-[0.08em] lg:block">Impact analysis</p>
          <h2 className="font-display text-[18px] font-medium leading-tight text-[color:var(--ch-panel-strong)] lg:mt-1 lg:text-[22px]">
            New spending at local businesses
          </h2>
        </div>
        <button type="button" onClick={onClose} aria-label="Hide the spending heat" className="-mr-1 -mt-1 min-h-[36px] min-w-[36px] rounded-full text-[20px] leading-none text-[color:var(--ch-panel-strong)] hover:bg-[var(--ch-ground)]">
          ×
        </button>
      </div>

      <div aria-live="polite" className="rounded-2xl bg-[var(--ch-ground)] p-3">
        <p className="text-[13px]">
          {chosen.length === 0
            ? "Pick projects below to see where their spending would land."
            : chosen.length === 1
              ? chosen[0].name
              : `${chosen.length} projects added together`}
        </p>
        {chosen.length > 0 && (
          <p className="mt-0.5 text-[20px] font-semibold text-[color:var(--ch-panel-strong)]">
            {dollars(total)} <span className="text-[13px] font-normal">a year, estimated</span>
          </p>
        )}
        <div aria-hidden="true" className="mt-2.5 h-2.5 rounded-full" style={{ background: RAMP_CSS }} />
        <div aria-hidden="true" className="mt-1 flex justify-between text-[11px]">
          {TICKS.map((t) => (
            <span key={t}>{t}</span>
          ))}
        </div>
        <p className="mt-1 text-[11px] leading-snug">
          Dollars a year per acre. The scale is the same for every project, alone or added together.
        </p>
      </div>

      {failed && <p className="text-[13px]">The spending estimates didn&apos;t load. Try again in a moment.</p>}
      {!data && !failed && <p className="text-[13px]">Loading the estimates…</p>}
      {missing.length > 0 && <p className="text-[13px]">This project&apos;s analysis has no spending map yet.</p>}

      {data && data.projects.length > 0 && (
        <>
          <div className="flex flex-wrap gap-1.5">
            {groups
              .filter(([name]) => GROUP_ORDER.includes(name))
              .map(([name, list]) => (
                <button key={name} type="button" className={chip} onClick={() => onPick(list.map((p) => p.slug))}>
                  {name === "Approved" ? "All approved" : name} ({list.length})
                </button>
              ))}
            <button type="button" className={chip} onClick={() => onPick(data.projects.map((p) => p.slug))}>
              Everything ({data.projects.length})
            </button>
            {picked.length > 0 && (
              <button type="button" className={chip} onClick={() => onPick([])}>
                Clear
              </button>
            )}
          </div>

          <div className="flex flex-col gap-2.5">
            {groups.map(([name, list]) => (
              <fieldset key={name}>
                <legend className="text-[11px] font-semibold uppercase tracking-[0.06em]">{name}</legend>
                <ul className="mt-1 flex flex-col">
                  {list.map((p) => (
                    <li key={p.slug}>
                      <label className="flex min-h-[30px] cursor-pointer items-center gap-2 text-[13px] text-[color:var(--ch-panel-strong)]">
                        <input type="checkbox" checked={picked.includes(p.slug)} onChange={() => toggle(p.slug)} className="h-4 w-4 accent-forest" />
                        <span className="min-w-0 flex-1 truncate">{p.name}</span>
                        <span className="tabular-nums text-[color:var(--ch-panel-text)]">{dollars(p.total_usd)}</span>
                      </label>
                    </li>
                  ))}
                </ul>
              </fieldset>
            ))}
          </div>
        </>
      )}

      <p className="text-[12px] leading-snug">
        Screening estimates of what new residents, trail users and cyclists would spend at businesses already there, not
        forecasts.{" "}
        {chosen.length === 1 ? (
          <Link href={`/development/${chosen[0].slug}/analysis`} className="font-semibold text-[color:var(--ch-panel-strong)] underline underline-offset-2">
            Read this project&apos;s full analysis
          </Link>
        ) : (
          "Each project's page has its full analysis and method."
        )}
      </p>
    </div>
  );
}
