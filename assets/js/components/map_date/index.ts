// The map date: the single year a time-enabled base layer, such as
// OpenHistoricalMap, is filtered to. OHM's vector tiles hold every era at
// once, so without a date its roads, buildings and boundaries from different
// periods all draw on top of each other.
//
// Each map has one controller, shared by the layer control (which says when a
// date-filtered base layer is active) and the time slider (which shows the
// date as a third handle, kept inside the selected range). On maps without a
// time slider, the controller adds a compact one, holding only that handle,
// while a date-filtered layer is active.
//
// Filtering uses @openhistoricalmap/maplibre-gl-dates: each of the base
// style's own layers gets conditions on the dates in the map's global state,
// once per style, and moving the date only updates that state.
//
// Updating that state is not cheap, though: MapLibre re-parses every loaded
// tile of the style in its workers, and queues a fresh re-parse per update
// without dropping the earlier ones. A drag would then pile up seconds of
// stale work, which keeps running after a switch to another base layer and
// holds up that style's tiles. So the date is applied in one state update, and
// the next date waits until the map has finished the last one.
import type {
  Map as MapLibreMap,
  StateSpecification,
  Style,
} from "maplibre-gl";
import ohmDates, { type DateRange } from "@openhistoricalmap/maplibre-gl-dates";
import type { TimeSliderControl } from "../map_display/time_slider_control";

// Used when settings.MAP_DATE_DEFAULT_YEAR isn't on the page
const FALLBACK_DEFAULT_YEAR = 1900;

// Refiltering reloads the style's tiles, so a drag refreshes the map at most
// this often (like the time slider's own filter), and only once the previous
// reload has finished
const FILTER_INTERVAL_MS = 250;

// The global state properties the plugin's layer conditions read: its
// variable prefix plus each DateRange key. Must match the pinned version in
// package.json.
const STATE_PREFIX = "maplibre_gl_dates__";
const STATE_KEYS = [
  "startDecimalYear",
  "startISODate",
  "endDecimalYear",
  "endISODate",
] as const satisfies readonly (keyof DateRange)[];

export interface SetEnabledOptions {
  // The date-filtered style is the one loaded now (e.g. the page's initial
  // style), rather than one a style swap is about to load
  styleIsCurrent?: boolean;
}

type Listener = () => void;

// Private Style internals: whether the style document has been parsed, and
// the style document itself (sources and layers as loaded, without layers the
// page has added since)
interface StyleInternals {
  _loaded?: boolean;
  stylesheet?: { layers?: { id: string; "source-layer"?: string }[] };
}

function loadedStyle(map: MapLibreMap): (Style & StyleInternals) | null {
  const style = map.style as (Style & StyleInternals) | undefined;
  return style?._loaded ? style : null;
}

export class MapDateController {
  private _enabled = false;
  private _year: number;
  private _bounds: [number, number] | null = null;
  private readonly listeners = new Set<Listener>();
  // The style whose layers carry the date conditions, if any
  private constrainedStyle: Style | null = null;
  private filterTimer: number | undefined;
  private lastFilterAt = -Infinity;
  // A date was applied and the map hasn't gone idle since; `dirty` means the
  // date has moved again in the meantime
  private reloading = false;
  private dirty = false;
  private fullSlider: TimeSliderControl | null = null;
  private compactSlider: TimeSliderControl | null = null;
  private compactLoading = false;

  constructor(private readonly map: MapLibreMap) {
    this._year = window.MAP_DATE_DEFAULT_YEAR ?? FALLBACK_DEFAULT_YEAR;
    map.on("style.load", this.onStyleLoad);
  }

  get enabled(): boolean {
    return this._enabled;
  }

  get year(): number {
    return this._year;
  }

  /** Run `listener` whenever the year or the enabled state changes. */
  subscribe(listener: Listener): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  /**
   * Turn date filtering on or off for the active base layer. Called before a
   * style swap, filtering waits for the new style to load; with
   * `styleIsCurrent`, the style already loaded is filtered right away.
   */
  setEnabled(enabled: boolean, { styleIsCurrent = false }: SetEnabledOptions = {}): void {
    const changed = enabled !== this._enabled;
    this._enabled = enabled;
    if (enabled && (styleIsCurrent || this.constrainedStyle === this.map.style)) {
      this.applyNow();
    }
    // The sliders show and hide themselves as this changes
    if (enabled) void this.ensureSlider();
    if (changed) this.notify();
  }

  /** Move the map date, clamped into the time slider's selected range. */
  setYear(year: number): void {
    const next = this.clamp(Math.round(year));
    if (next === this._year) return;
    this._year = next;
    this.notify();
    this.scheduleFilter();
  }

  /**
   * Keep the map date within [start, end], the time slider's selected range,
   * pulling it along when a range handle passes it.
   */
  setBounds(start: number, end: number): void {
    this._bounds = [start, end];
    const next = this.clamp(this._year);
    if (next === this._year) return;
    this._year = next;
    this.notify();
    this.scheduleFilter();
  }

  /**
   * Register the map's full time slider, which shows the map date as its
   * third handle; the compact slider is then unnecessary.
   */
  attachFullSlider(slider: TimeSliderControl): void {
    this.fullSlider = slider;
    if (this.compactSlider) {
      this.map.removeControl(this.compactSlider);
      this.compactSlider = null;
    }
  }

  /** Let the map date range over the whole scale (the range is hidden). */
  clearBounds(): void {
    this._bounds = null;
  }

  detachFullSlider(slider: TimeSliderControl): void {
    if (this.fullSlider !== slider) return;
    this.fullSlider = null;
    this._bounds = null;
    if (this._enabled) void this.ensureSlider();
  }

  private clamp(year: number): number {
    if (!this._bounds) return year;
    const [start, end] = this._bounds;
    return Math.min(end, Math.max(start, year));
  }

  private notify(): void {
    for (const listener of this.listeners) listener();
  }

  // Each style load replaces the global state and the layers' filters, so a
  // date-filtered style is constrained afresh
  private onStyleLoad = (): void => {
    if (this._enabled) this.applyNow();
  };

  private scheduleFilter(): void {
    if (!this._enabled || this.filterTimer !== undefined) return;
    if (this.reloading) {
      this.dirty = true;
      return;
    }
    const wait = this.lastFilterAt + FILTER_INTERVAL_MS - performance.now();
    if (wait <= 0) {
      this.applyNow();
    } else {
      this.filterTimer = window.setTimeout(() => this.applyNow(), wait);
    }
  }

  private applyNow(): void {
    window.clearTimeout(this.filterTimer);
    this.filterTimer = undefined;
    this.lastFilterAt = performance.now();

    const style = loadedStyle(this.map);
    if (!style || !this._enabled) return;
    if (this.constrainedStyle !== style) {
      this.constrainStyle(style);
      this.constrainedStyle = style;
    }

    const range = ohmDates.dateRangeFromDate(String(this._year));
    if (!range) return;
    // One update for all four properties: map.setGlobalStateProperty()
    // reloads the tiles once per property
    const state: StateSpecification = {};
    for (const key of STATE_KEYS) {
      state[`${STATE_PREFIX}${key}`] = { default: range[key] };
    }
    style.setGlobalState(state);

    this.dirty = false;
    if (!this.reloading) {
      this.reloading = true;
      this.map.once("idle", this.onReloaded);
    }
  }

  // Also runs after a style swap, whose load ends in "idle" too
  private onReloaded = (): void => {
    this.reloading = false;
    if (this.dirty) this.scheduleFilter();
  };

  // Add the date conditions to the base style's own vector layers only. The
  // page's layers (image points, overlays) carry dates of their own, which
  // these conditions would otherwise filter by the map date too.
  private constrainStyle(style: StyleInternals): void {
    for (const layer of style.stylesheet?.layers ?? []) {
      if (!layer["source-layer"] || !this.map.getLayer(layer.id)) continue;
      this.map.setFilter(
        layer.id,
        ohmDates.constrainLayerToDateRange(this.map.getFilter(layer.id)),
      );
    }
  }

  // Without a full time slider, add the compact one (loaded on first use)
  private async ensureSlider(): Promise<void> {
    if (this.fullSlider || this.compactSlider || this.compactLoading) return;
    this.compactLoading = true;
    try {
      const { TimeSliderControl } = await import(
        "../map_display/time_slider_control"
      );
      if (!this._enabled || this.fullSlider || this.compactSlider) return;
      const container = this.map.getContainer();
      this.compactSlider = new TimeSliderControl(
        `${container.id || "map"}-map-date`,
        [],
        undefined,
        { mode: "mapDate", collapsed: false },
      );
      this.map.addControl(this.compactSlider, "bottom-right");
    } finally {
      this.compactLoading = false;
    }
  }
}

const controllers = new WeakMap<MapLibreMap, MapDateController>();

/** The map's date controller, created on first use. */
export function mapDate(map: MapLibreMap): MapDateController {
  let controller = controllers.get(map);
  if (!controller) {
    controller = new MapDateController(map);
    controllers.set(map, controller);
  }
  return controller;
}
