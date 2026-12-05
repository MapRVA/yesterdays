import type { Map as MapLibreMap } from "maplibre-gl";

// Installs window.toggleOtherImages, the contract consumed by
// image_detail.js's "Show Other Images" checkbox handler. Returns whether the
// other images are switched on; the layer control checks it every time it
// sets the image layers' visibility (panel toggles, display style, base layer
// swaps), and `apply` asks it to do so after the checkbox changes.
export function installToggleOtherImages(
  map: MapLibreMap,
  apply: () => void,
): () => boolean {
  let showing = false;
  let otherImagesLoaded = false;

  window.toggleOtherImages = function (showAll, onLoadCallback) {
    showing = showAll;
    apply();

    // Handle loading callback
    if (showAll && onLoadCallback) {
      if (otherImagesLoaded) {
        // Already loaded, call immediately
        onLoadCallback();
      } else {
        // Wait for idle event (tiles finished loading)
        const onIdle = function () {
          otherImagesLoaded = true;
          onLoadCallback();
          map.off("idle", onIdle);
        };
        map.on("idle", onIdle);
      }
    }
  };

  return () => showing;
}
