import type { Map as MLMap } from "maplibre-gl";
import tokens from "@/lib/tokens.json";

const C = tokens.color;

/** OpenFreeMap's Positron: the base every CouncilHound map repaints. */
export const PAPER_STYLE_URL = "https://tiles.openfreemap.org/styles/positron";

// Positron's layers, repainted in the site's palette (lib/tokens.json):
// cream ground, sage parks, a muted sky-grey for water, warm hairline roads,
// ink labels on a canvas halo.
const PAPER_PAINT: [string, string, string][] = [
  ["background", "background-color", C.canvas],
  ["park", "fill-color", C["tint-sage"]],
  ["landcover_wood", "fill-color", C["tint-sage"]],
  ["landuse_residential", "fill-color", C.soft],
  ["water", "fill-color", C["map-water"]],
  ["waterway", "line-color", C["map-water"]],
  ["building", "fill-color", C.card],
  ["building", "fill-outline-color", C.hairline],
  ["road_area_pier", "fill-color", C.canvas],
  ["road_pier", "line-color", C.canvas],
  ["highway_path", "line-color", C.hairline],
  ["highway_minor", "line-color", C.hairline],
  ["highway_major_casing", "line-color", C.strong],
  ["highway_major_inner", "line-color", C["map-road"]],
  ["highway_major_subtle", "line-color", C.hairline],
  ["highway_motorway_casing", "line-color", C.strong],
  ["highway_motorway_inner", "line-color", C["map-road"]],
  ["highway_motorway_subtle", "line-color", C.hairline],
  ["highway_motorway_bridge_casing", "line-color", C.strong],
  ["highway_motorway_bridge_inner", "line-color", C["map-road"]],
  ["tunnel_motorway_casing", "line-color", C.strong],
  ["tunnel_motorway_inner", "line-color", C.soft],
  ["railway", "line-color", C.strong],
  ["railway_transit", "line-color", C.strong],
  ["railway_service", "line-color", C.strong],
  ["boundary_2", "line-color", C["muted-soft"]],
  ["boundary_3", "line-color", C["muted-soft"]],
  ["water_name_point_label", "text-color", C.sky],
  ["water_name_line_label", "text-color", C.sky],
  ["waterway_line_label", "text-color", C.sky],
  ["highway-name-path", "text-color", C.muted],
  ["highway-name-minor", "text-color", C.muted],
  ["highway-name-major", "text-color", C.body],
  ["label_other", "text-color", C.muted],
  ["label_village", "text-color", C.ink],
  ["label_town", "text-color", C.ink],
  ["label_city", "text-color", C.ink],
];
const PAPER_HALOS = ["water_name_point_label", "water_name_line_label", "waterway_line_label", "highway-name-path",
  "highway-name-minor", "highway-name-major", "label_other", "label_village", "label_town", "label_city"];

/** Repaint a Positron-style map in the site's palette. Call once the style has loaded. */
export function paintPaper(map: MLMap) {
  for (const [layer, prop, value] of PAPER_PAINT) {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    if (map.getLayer(layer)) map.setPaintProperty(layer, prop as any, value);
  }
  for (const layer of PAPER_HALOS) {
    if (map.getLayer(layer)) map.setPaintProperty(layer, "text-halo-color", C.canvas);
  }
}
