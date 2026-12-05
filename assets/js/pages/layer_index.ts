// Entry point for the Layer Index (templates/maps/browse_maps.html): every
// collection layer's footprint on the Protomaps basemap. The map is global;
// it only opens on the navbar region. Hovering highlights footprints, and a
// click lists every layer under the cursor with a link to its page.
import "../../styles/pages/layer-index.css";
import "maplibre-gl/dist/maplibre-gl.css";

import maplibregl from "maplibre-gl";
import type {
  ExpressionSpecification,
  Map as MapLibreMap,
  MapGeoJSONFeature,
  PointLike,
} from "maplibre-gl";
import { ATTRIBUTION_CONTROL_OPTIONS } from "../components/map_display/attribution";
import {
  onColorSchemeChange,
  protomapsStyleUrl,
} from "../components/map_display/basemap";
import { primaryColor } from "../components/map_display/colors";
import { initialMapView } from "../constants/map";

const SOURCE_ID = "layer-index";
const SOURCE_LAYER = "layer_extents";
const FILL_LAYER = "layer-index-fill";
const LINE_LAYER = "layer-index-line";
// Footprints too small for the tile grid arrive as points instead.
const POINT_LAYER = "layer-index-point";
const QUERY_LAYERS = [FILL_LAYER, POINT_LAYER];

// Django can only reverse a tile route with concrete coordinates, so the
// template renders tile 0/0/0 and we put MapLibre's placeholders back,
// keeping the query string (?all=1).
function toTileTemplate(path: string): string {
  const url = new URL(path, window.location.origin);
  url.pathname = url.pathname.replace(/\/0\/0\/0(\.\w+)$/, "/{z}/{x}/{y}$1");
  return url.href.replaceAll("%7B", "{").replaceAll("%7D", "}");
}

const hovered: ExpressionSpecification = [
  "boolean",
  ["feature-state", "hover"],
  false,
];

function addFootprintLayers(map: MapLibreMap, tiles: string, maxzoom: number): void {
  map.addSource(SOURCE_ID, {
    type: "vector",
    tiles: [tiles],
    minzoom: 0,
    maxzoom,
  });
  // Fill and line layers skip point features on their own.
  const common = { source: SOURCE_ID, "source-layer": SOURCE_LAYER };
  map.addLayer({
    ...common,
    id: FILL_LAYER,
    type: "fill",
    paint: {
      "fill-color": primaryColor,
      "fill-opacity": ["case", hovered, 0.35, 0.12],
    },
  });
  map.addLayer({
    ...common,
    id: LINE_LAYER,
    type: "line",
    paint: {
      "line-color": primaryColor,
      "line-width": ["case", hovered, 2.5, 1.25],
    },
  });
  map.addLayer({
    ...common,
    id: POINT_LAYER,
    type: "circle",
    filter: ["==", ["geometry-type"], "Point"],
    paint: {
      "circle-color": primaryColor,
      "circle-opacity": ["case", hovered, 0.8, 0.5],
      "circle-radius": 5,
      "circle-stroke-color": primaryColor,
      "circle-stroke-width": 1.25,
    },
  });
}

interface LayerEntry {
  name: string;
  collectionName: string;
  // Area of the whole footprint in m², from the tile.
  area: number;
  url: string;
}

// Tile fragments and world copies repeat a layer; keep one entry per id.
// Smallest footprint first: the most specific sheet under the click leads.
function layersAt(
  features: MapGeoJSONFeature[],
  layerUrlTemplate: string,
): LayerEntry[] {
  const unique = new Map<number, LayerEntry>();
  for (const { id, properties: p } of features) {
    if (typeof id !== "number" || unique.has(id)) continue;
    unique.set(id, {
      name: String(p.name),
      collectionName: String(p.collection_name),
      area: Number(p.area),
      url: layerUrlTemplate
        .replace("COLLECTION", encodeURIComponent(String(p.collection_slug)))
        .replace("LAYER", encodeURIComponent(String(p.slug))),
    });
  }
  return [...unique.values()].sort(
    (a, b) =>
      a.area - b.area ||
      a.collectionName.localeCompare(b.collectionName) ||
      a.name.localeCompare(b.name),
  );
}

function popupContent(layers: LayerEntry[]): HTMLElement {
  const list = document.createElement("ul");
  for (const layer of layers) {
    const item = document.createElement("li");
    const link = document.createElement("a");
    link.href = layer.url;
    link.className = "fw-semibold text-decoration-none";
    link.textContent = layer.name;
    const collection = document.createElement("div");
    collection.className = "small text-muted";
    collection.textContent = layer.collectionName;
    item.append(link, collection);
    list.append(item);
  }
  return list;
}

document.addEventListener("DOMContentLoaded", () => {
  const container = document.getElementById("layer-index-map");
  if (!container) return;

  const tiles = toTileTemplate(container.dataset.tilesUrl ?? "");
  const maxzoom = Number(container.dataset.tilesMaxzoom ?? 9);
  const layerUrlTemplate = container.dataset.layerUrl ?? "";

  const map = new maplibregl.Map({
    container,
    attributionControl: ATTRIBUTION_CONTROL_OPTIONS,
    style: protomapsStyleUrl(),
    ...initialMapView(),
  });
  map.addControl(new maplibregl.NavigationControl());
  map.addControl(new maplibregl.FullscreenControl());

  // Feature ids currently drawn as hovered.
  let hoveredIds = new Set<number>();
  const setHovered = (ids: Set<number>): void => {
    for (const id of hoveredIds) {
      if (!ids.has(id)) {
        map.setFeatureState(
          { source: SOURCE_ID, sourceLayer: SOURCE_LAYER, id },
          { hover: false },
        );
      }
    }
    for (const id of ids) {
      if (!hoveredIds.has(id)) {
        map.setFeatureState(
          { source: SOURCE_ID, sourceLayer: SOURCE_LAYER, id },
          { hover: true },
        );
      }
    }
    hoveredIds = ids;
  };

  const featuresAt = (point: PointLike): MapGeoJSONFeature[] =>
    map.getLayer(FILL_LAYER)
      ? map.queryRenderedFeatures(point, { layers: QUERY_LAYERS })
      : [];

  map.on("load", () => addFootprintLayers(map, tiles, maxzoom));

  map.on("mousemove", (e) => {
    const ids = new Set<number>();
    for (const { id } of featuresAt(e.point)) {
      if (typeof id === "number") ids.add(id);
    }
    map.getCanvas().style.cursor = ids.size ? "pointer" : "";
    setHovered(ids);
  });

  map.getCanvas().addEventListener("mouseleave", () => {
    map.getCanvas().style.cursor = "";
    setHovered(new Set());
  });

  map.on("click", (e) => {
    const layers = layersAt(featuresAt(e.point), layerUrlTemplate);
    if (layers.length === 0) return;
    new maplibregl.Popup({ className: "layer-index-popup", maxWidth: "20rem" })
      .setLngLat(e.lngLat)
      .setDOMContent(popupContent(layers))
      .addTo(map);
  });

  // A theme change swaps the whole basemap style, which discards our source,
  // layers and feature state — re-add them.
  onColorSchemeChange(() => {
    hoveredIds = new Set();
    map.once("styledata", () => addFootprintLayers(map, tiles, maxzoom));
    map.setStyle(protomapsStyleUrl());
  });
});
