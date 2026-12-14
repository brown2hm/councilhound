"use client";

import "maplibre-gl/dist/maplibre-gl.css";
import type { Map as MLMap } from "maplibre-gl";
import { useEffect, useRef, useState } from "react";
import { paintPaper, PAPER_STYLE_URL } from "@/lib/mapPaper";
import tokens from "@/lib/tokens.json";

const C = tokens.color;

/**
 * Where a record sits: the home map's paper style, tilted over the site with
 * its buildings standing, and one pin. It is a picture first: scroll and
 * drag pass through to the page until the reader clicks into it, so a long
 * record never traps the scroll wheel.
 */
export default function LocatorMap({
  lat,
  lng,
  label,
  kind = "private",
  className = "",
}: {
  lat: number;
  lng: number;
  label: string;
  kind?: "city" | "private";
  className?: string;
}) {
  const container = useRef<HTMLDivElement>(null);
  const [failed, setFailed] = useState(false);
  const [live, setLive] = useState(false);
  const mapRef = useRef<MLMap | null>(null);

  useEffect(() => {
    let cancelled = false;
    let map: MLMap | null = null;
    (async () => {
      try {
        const maplibre = (await import("maplibre-gl")).default;
        if (cancelled || !container.current) return;
        const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        map = new maplibre.Map({
          container: container.current,
          style: process.env.NEXT_PUBLIC_MAP_STYLE_URL ?? PAPER_STYLE_URL,
          center: [lng, lat],
          zoom: still ? 15.6 : 14.6,
          pitch: still ? 52 : 30,
          bearing: -20,
          interactive: false,
          attributionControl: { compact: true },
        });
        map.on("error", (e) => {
          if (String(e?.error?.message ?? "").includes("style")) setFailed(true);
        });
        map.on("load", () => {
          if (!map) return;
          paintPaper(map);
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
                  "fill-extrusion-color": C.strong,
                  "fill-extrusion-height": ["coalesce", ["get", "render_height"], 6],
                  "fill-extrusion-base": ["coalesce", ["get", "render_min_height"], 0],
                  "fill-extrusion-opacity": 0.85,
                },
              },
              firstSymbol,
            );
          }
          // the credit opens expanded and would cover a small map: fold it to its "i"
          container.current?.querySelector(".maplibregl-ctrl-attrib")?.classList.remove("maplibregl-compact-show");
          container.current?.querySelector(".maplibregl-ctrl-attrib")?.removeAttribute("open");
          const el = document.createElement("span");
          el.className = `ch-pin ch-pin--${kind} ch-pin--selected`;
          el.setAttribute("aria-hidden", "true");
          el.innerHTML = '<span class="ch-pin__shape"></span>';
          new maplibre.Marker({ element: el }).setLngLat([lng, lat]).addTo(map);
          // settle down onto the site
          if (!still) map.easeTo({ zoom: 15.6, pitch: 52, duration: 2200, easing: (t) => 1 - Math.pow(1 - t, 3) });
          mapRef.current = map;
        });
      } catch {
        setFailed(true);
      }
    })();
    return () => {
      cancelled = true;
      map?.remove();
      mapRef.current = null;
    };
  }, [lat, lng, kind]);

  // one click hands the map to the reader: drag, zoom, rotate
  const wake = () => {
    const map = mapRef.current;
    if (!map || live) return;
    map.dragPan.enable();
    map.scrollZoom.enable();
    map.doubleClickZoom.enable();
    map.touchZoomRotate.enable();
    map.dragRotate.enable();
    map.keyboard.enable();
    setLive(true);
  };

  if (failed) return null;
  return (
    <div
      data-map-ui="light"
      role="group"
      aria-label={`Map: where ${label} is`}
      onClick={wake}
      className={`relative overflow-hidden rounded-md border border-hairline bg-[var(--ch-ground)] ${live ? "" : "cursor-pointer"} ${className}`}
    >
      <div ref={container} style={{ position: "absolute", inset: 0 }} />
      {!live && (
        <span className="pointer-events-none absolute left-2 top-2 rounded-full border border-hairline bg-[var(--ch-panel-bg)] px-2 py-0.5 text-[11px] font-semibold text-body">
          Click to explore
        </span>
      )}
    </div>
  );
}
