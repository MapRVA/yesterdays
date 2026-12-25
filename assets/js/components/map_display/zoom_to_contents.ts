import type { MapDisplayContext } from "./types";

interface ContentBoundsResponse {
  // [west, south, east, north], or null when no image matches
  bbox: [number, number, number, number] | null;
}

// Fits the map to the exact bounds of the images it shows, fetched from the
// server. Not from the image tiles' own features: those are snapped to the
// tile grid, ~10 km apart at the whole-world zoom a map opens on without a
// region, enough to leave a tight cluster entirely out of the fitted view.
export async function zoomToContents(ctx: MapDisplayContext): Promise<void> {
  const { map, config } = ctx;
  if (!config.contentBoundsUrl) return;

  let bbox: ContentBoundsResponse["bbox"];
  try {
    const response = await fetch(config.contentBoundsUrl);
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    ({ bbox } = (await response.json()) as ContentBoundsResponse);
  } catch (error) {
    console.error("Error fetching map content bounds:", error);
    return;
  }
  if (!bbox) return;

  map.fitBounds(bbox, { padding: 50, maxZoom: 15 });
}
