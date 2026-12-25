// Entry point for the staff map layer create/edit page
// (templates/maps/layer_form.html): the MapLayerForm beside a live MapLibre
// preview that re-renders as the type, URL and attribution fields change.
// The template debounces the field events (@input.debounce) before calling
// render(), so nothing here throttles.
import "../../styles/pages/layer-edit.css";
import "maplibre-gl/dist/maplibre-gl.css";

import maplibregl from "maplibre-gl";
import type { Map as MapLibreMap } from "maplibre-gl";
import { ATTRIBUTION_CONTROL_OPTIONS } from "../components/map_display/attribution";
import type { Polygon } from "geojson";
import { LayerExtentEditor } from "../components/layer_extent_editor";
import { LayerMinZoomPicker } from "../components/layer_min_zoom_picker";
import { styleImageHandlers } from "../components/layer_control/image_handlers";
import { mapDate } from "../components/map_date";
import type {
  ImageHandlerKey,
  MapLayerType,
} from "../components/layer_control/types";
import {
  onColorSchemeChange,
  protomapsStyleUrl,
} from "../components/map_display/basemap";
import {
  addOverlayLayer,
  removeOverlayLayer,
  retintBaseMap,
} from "../components/map_display/layer_preview";
import "../components/map_display/pmtiles_protocol";
import { initialMapView } from "../constants/map";

type PreviewStatus = "ok" | "waiting" | "error";

interface LayerEditor {
  type: MapLayerType;
  url: string;
  imageHandler: ImageHandlerKey | "";
  dateFiltered: boolean;
  attribution: string;
  collection: string;
  minZoom: number | null;
  hasPolygon: boolean;
  polygonError: string;
  zoomError: string;
  status: PreviewStatus;
  statusText: string;
  init(): void;
  render(): void;
  collectionChanged(): void;
  prepareSubmit(event: SubmitEvent): void;
  destroy(): void;
  _syncZoomPicker(): void;
  _buildMap(
    style: string,
    imageHandler: ImageHandlerKey | "",
    dateFiltered: boolean,
  ): MapLibreMap;
  _setStatus(status: PreviewStatus, text?: string): void;
}

const BBOX_PLACEHOLDER = "{bbox-epsg-3857}";

// Mirrors MapLayer.url_shape_error() closely enough to avoid firing tile
// requests that can't succeed. The model remains the authority on save.
function urlShapeError(type: MapLayerType, url: string): string | null {
  const trimmed = url.trim();
  if (!trimmed) return "Waiting for a tile URL";
  if (!/^https?:\/\//.test(trimmed)) return "Waiting for a valid tile URL";
  switch (type) {
    case "xyz":
      return trimmed.includes(BBOX_PLACEHOLDER) ||
        ["{z}", "{x}", "{y}"].every((p) => trimmed.includes(p))
        ? null
        : `Waiting for a valid tile URL ({z}/{x}/{y} or ${BBOX_PLACEHOLDER} placeholders required)`;
    case "pmtiles":
      return trimmed.endsWith(".pmtiles")
        ? null
        : "Waiting for a valid tile URL (must end in .pmtiles)";
    case "style":
      return trimmed.includes("{z}") || trimmed.includes(BBOX_PLACEHOLDER)
        ? "Waiting for a valid style URL (not a tile template)"
        : null;
  }
}

document.addEventListener("alpine:init", () => {
  window.Alpine.data("layerEditor", function (): LayerEditor {
    const config = window.layerEditConfig;
    window.PROTOMAPS_API_KEY = config?.protomapsApiKey ?? "";
    const polygonData = JSON.parse(
      document.getElementById("layer-polygon-data")?.textContent ?? "{}",
    ) as { polygon: Polygon | null };
    // Keep library instances outside Alpine's reactive proxies.
    let map: MapLibreMap | null = null;
    let editor: LayerExtentEditor | null = null;
    let zoomPicker: LayerMinZoomPicker | null = null;
    let styleUrl: string | null = null;
    let previewImageHandler: ImageHandlerKey | "" = "";
    let previewDateFiltered = false;
    let polygon = polygonData.polygon;
    let hasCollection = Boolean(config?.collection);
    const minZoomInput = document.querySelector<HTMLInputElement>(
      'input[name="min_zoom"]',
    );
    const submittedMinZoom = Number(minZoomInput?.value);
    const initialMinZoom =
      minZoomInput?.value !== "" &&
      Number.isInteger(submittedMinZoom) &&
      submittedMinZoom >= 0 &&
      submittedMinZoom <= 24
        ? submittedMinZoom
        : null;
    let revision = 0;
    let renderQueue = Promise.resolve();
    let disposed = false;
    let fitted = false;

    const writePolygon = () => {
      const input = document.querySelector<HTMLInputElement>('input[name="polygon"]');
      if (input) input.value = hasCollection && polygon ? JSON.stringify(polygon) : "";
    };

    const writeMinZoom = (value: number | null) => {
      if (minZoomInput) {
        minZoomInput.value =
          hasCollection && polygon && value !== null ? String(value) : "";
      }
    };

    const stopEditor = async () => {
      const previous = editor;
      editor = null;
      if (previous) {
        previous.sync();
        await previous.destroy();
      }
    };

    return {
      type: config?.type ?? "pmtiles",
      url: config?.url ?? "",
      imageHandler: config?.imageHandler ?? "",
      dateFiltered: config?.dateFiltered ?? false,
      attribution: config?.attribution ?? "",
      collection: config?.collection ?? "",
      minZoom: initialMinZoom,
      hasPolygon: polygon !== null,
      polygonError: "",
      zoomError: "",
      status: "waiting",
      statusText: "",

      init() {
        window.setupPMTilesProtocol();
        this.render();
        // A "style" layer replaces the Protomaps basemap outright, so there
        // is nothing to retint in that mode.
        onColorSchemeChange(() => {
          if (map && styleUrl === null) void retintBaseMap(map);
          zoomPicker?.retint();
        });
      },

      _buildMap(
        style: string,
        imageHandler: ImageHandlerKey | "",
        dateFiltered: boolean,
      ): MapLibreMap {
        const container = document.getElementById("layer-preview-map");
        if (!container) throw new Error("Missing #layer-preview-map");
        const map = new maplibregl.Map({
          container,
          attributionControl: ATTRIBUTION_CONTROL_OPTIONS,
          style,
          ...initialMapView(),
        });
        if (imageHandler) {
          void styleImageHandlers(map).use({
            url: style,
            image_handler: imageHandler,
          });
        }
        // A time-enabled style previews at the map date, with the compact
        // slider to move it
        if (dateFiltered) {
          mapDate(map).setEnabled(true, { styleIsCurrent: true });
        }
        map.addControl(new maplibregl.NavigationControl());
        map.addControl(new maplibregl.FullscreenControl());
        map.on("error", (event) => {
          // MapLibre also reports missing-tile 404s here; only surface
          // failures that involve the layer being previewed.
          const message = event.error?.message ?? "";
          const sourceId = (event as { sourceId?: string }).sourceId;
          if (sourceId && sourceId !== "overlay-layer") return;
          console.warn("Preview source error:", message);
          this._setStatus("error", "This source failed to load");
        });
        return map;
      },

      render() {
        const currentRevision = ++revision;
        renderQueue = renderQueue.then(async () => {
          if (disposed || currentRevision !== revision) return;
          const url = this.url.trim();
          const shapeError = urlShapeError(this.type, url);
          const wantStyleMode = this.type === "style" && !shapeError;
          const nextStyleUrl = wantStyleMode ? url : null;
          // Images the handler skipped stay missing from tiles already laid
          // out, so a handler change rebuilds the map like a URL change does.
          const nextImageHandler =
            wantStyleMode && !hasCollection ? this.imageHandler : "";
          // Likewise the date filter, whose conditions are added to a style's
          // layers as it loads and aren't taken off again
          const nextDateFiltered =
            wantStyleMode && !hasCollection && this.dateFiltered;

          // Tear down Geoman before replacing its map. The form owns geometry
          // throughout, including when a style URL fails to load.
          if (
            map &&
            (nextStyleUrl !== styleUrl ||
              nextImageHandler !== previewImageHandler ||
              nextDateFiltered !== previewDateFiltered)
          ) {
            const camera = { center: map.getCenter(), zoom: map.getZoom() };
            await stopEditor();
            map.remove();
            map = this._buildMap(
              nextStyleUrl ?? protomapsStyleUrl(),
              nextImageHandler,
              nextDateFiltered,
            );
            map.jumpTo(camera);
          }
          if (!map) {
            map = this._buildMap(
              nextStyleUrl ?? protomapsStyleUrl(),
              nextImageHandler,
              nextDateFiltered,
            );
          }
          styleUrl = nextStyleUrl;
          previewImageHandler = nextImageHandler;
          previewDateFiltered = nextDateFiltered;
          const currentMap = map;

          if (!hasCollection && editor) await stopEditor();
          if (disposed || currentRevision !== revision) return;
          if (hasCollection && !editor) {
            editor = new LayerExtentEditor(currentMap, polygon, (geometry) => {
              polygon = geometry;
              this.hasPolygon = geometry !== null;
              this.polygonError = geometry ? "" : "Draw a polygon for this collection layer.";
              writePolygon();
              this._syncZoomPicker();
            }, (message) => { this.polygonError = message; });
            if (polygon && !fitted) {
              const bounds = new maplibregl.LngLatBounds();
              for (const coordinate of polygon.coordinates[0] ?? []) {
                bounds.extend([coordinate[0]!, coordinate[1]!]);
              }
              if (!bounds.isEmpty()) currentMap.fitBounds(bounds, { padding: 40, duration: 0 });
              fitted = true;
            }
          }

          this._syncZoomPicker();

          if (wantStyleMode) {
            this._setStatus("ok");
            return;
          }

          const draw = () => {
            if (disposed || currentRevision !== revision || currentMap !== map) return;
            removeOverlayLayer(currentMap);
            if (shapeError) {
              this._setStatus("waiting", shapeError);
              return;
            }
            addOverlayLayer(currentMap, {
              name: config?.name ?? "",
              type: this.type,
              url,
              attribution: this.attribution,
            });
            editor?.raiseLayers();
            this._setStatus("ok");
          };
          if (currentMap.isStyleLoaded()) draw();
          else currentMap.once("load", draw);
        }).catch((error: unknown) => {
          console.error("Could not update layer preview:", error);
          this._setStatus("error", "The preview could not load");
          this.polygonError = "The extent tools could not load. Reload before saving.";
        });
      },

      collectionChanged() {
        editor?.sync();
        const wasGlobal = !hasCollection;
        hasCollection = Boolean(this.collection);
        if (wasGlobal && hasCollection) fitted = false;
        this.hasPolygon = polygon !== null;
        this.polygonError = "";
        this.zoomError = "";
        writePolygon();
        writeMinZoom(this.minZoom);
        this._syncZoomPicker();
        this.render();
      },

      prepareSubmit(event) {
        editor?.sync();
        writePolygon();
        writeMinZoom(this.minZoom);
        if (hasCollection && (!polygon || !editor?.canSubmit())) {
          event.preventDefault();
          this.polygonError = !polygon
            ? "Draw a polygon for this collection layer."
            : "Wait for the extent tools to finish loading before saving.";
        }
        if (hasCollection && this.minZoom === null) {
          event.preventDefault();
          this.zoomError = polygon
            ? "Choose a minimum zoom on the zoom picker."
            : "Draw the layer extent before choosing a minimum zoom.";
        }
      },

      destroy() {
        disposed = true;
        ++revision;
        zoomPicker?.destroy();
        zoomPicker = null;
        void renderQueue.then(stopEditor).finally(() => {
          map?.remove();
          map = null;
        });
      },

      _syncZoomPicker() {
        if (!hasCollection || !polygon) {
          zoomPicker?.destroy();
          zoomPicker = null;
          writeMinZoom(this.minZoom);
          return;
        }

        const container = document.getElementById("layer-min-zoom-map");
        if (!container) return;
        const trimmedUrl = this.url.trim();
        const shapeError = urlShapeError(this.type, trimmedUrl);
        const usesStyle = this.type === "style" && !shapeError;
        const pickerStyle = usesStyle ? trimmedUrl : protomapsStyleUrl();
        const previewLayer =
          !usesStyle && !shapeError
            ? {
                name: config?.name ?? "",
                type: this.type,
                url: trimmedUrl,
                attribution: this.attribution,
              }
            : null;

        if (!zoomPicker) {
          zoomPicker = new LayerMinZoomPicker({
            container,
            polygon,
            minZoom: this.minZoom,
            minZoomWasChosen: this.minZoom !== null,
            style: pickerStyle,
            previewLayer,
            onChange: (zoom) => {
              this.minZoom = zoom;
              this.zoomError = "";
              writeMinZoom(zoom);
            },
          });
          return;
        }

        zoomPicker.updatePolygon(polygon);
        zoomPicker.updatePreview(pickerStyle, previewLayer);
      },

      _setStatus(status: PreviewStatus, text = "") {
        this.status = status;
        this.statusText = text;
      },
    };
  });
});
