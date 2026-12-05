// Swapping between MapLibre style base layers rebuilds every layer's buckets
// and blocks the main thread while they upload — measured at ~3.9s for the
// 248-layer OpenStreetMap style in Firefox. Nothing here makes that faster; the
// indicator just stops the freeze from reading as a crash. The control button
// carries it: `aria-busy` swaps the layers icon for a spinner (CSS, so the
// compositor keeps it moving while the main thread is busy) and the caller
// renders "Switching…" in place of the layer name.
//
// It stays until the new style has loaded and the map has gone idle with its
// tiles. Idle alone isn't enough: setStyle() fetches a style URL before
// swapping, and the old style counts as loaded meanwhile, so any repaint in
// that window would end in an "idle" that says nothing about the new style.
import type { Map as MapLibreMap } from "maplibre-gl";

// Safety net: if the new style never loads or the map never goes idle (style
// load error, map removed mid-swap), don't leave the button spinning forever.
const FALLBACK_TIMEOUT_MS = 15000;

export function showSwapIndicator(
  map: MapLibreMap,
  button: HTMLElement,
  onSwappingChange: (swapping: boolean) => void,
): void {
  const setSwapping = (swapping: boolean): void => {
    button.setAttribute("aria-busy", swapping ? "true" : "false");
    onSwappingChange(swapping);
  };

  let settled = false;
  const settle = (): void => {
    if (settled) return;
    settled = true;
    window.clearTimeout(fallbackTimer);
    map.off("style.load", onStyleLoad);
    map.off("idle", settle);
    setSwapping(false);
  };
  const onStyleLoad = (): void => {
    map.once("idle", settle);
  };

  const fallbackTimer = window.setTimeout(settle, FALLBACK_TIMEOUT_MS);
  map.once("style.load", onStyleLoad);

  setSwapping(true);
}
