import type { Box } from './routing';

/** Safe central rectangle. On narrow screens, space beneath a short floating
 * side panel can be used instead of squeezing the architecture into a sliver.
 * All boxes are measured relative to the actual canvas stage.
 */
export function safeCanvasRect(
  width: number, height: number,
  overlays: { navbar?: Box; chat?: Box; log?: Box; toolbox?: Box },
  gap = 18,
): Box | null {
  const top = Math.max(0, overlays.navbar ? overlays.navbar.y+overlays.navbar.h : 0) + gap;
  const bottom = Math.min(height, overlays.chat?.y ?? height) - gap;
  const left = Math.max(gap, overlays.log ? overlays.log.x+overlays.log.w+gap : gap);
  const right = Math.min(width-gap, overlays.toolbox ? overlays.toolbox.x-gap : width-gap);
  const central = {x:left,y:top,w:right-left,h:bottom-top};
  if (central.w >= 160 && central.h >= 48) return central;

  const options = [central];
  // Narrow-screen fallbacks deliberately do not intersect the actual panels.
  if (overlays.log) {
    const y = Math.max(top, overlays.log.y+overlays.log.h+gap);
    options.push({x:gap,y,w:right-gap,h:bottom-y});
  }
  if (overlays.toolbox) {
    const y = Math.max(top, overlays.toolbox.y+overlays.toolbox.h+gap);
    options.push({x:left,y,w:width-gap-left,h:bottom-y});
  }
  if (overlays.log && overlays.toolbox) {
    const y = Math.max(top, overlays.log.y+overlays.log.h+gap, overlays.toolbox.y+overlays.toolbox.h+gap);
    options.push({x:gap,y,w:width-gap*2,h:bottom-y});
  }
  return options.filter(r => r.w >= 48 && r.h >= 48)
    .sort((a,b)=>b.w*b.h-a.w*a.h)[0] ?? null;
}

export interface CanvasCamera {
  zoom: number;
  pan: { x: number; y: number };
}

export const MIN_CANVAS_ZOOM = 0.01;
export const MAX_CANVAS_ZOOM = 3;

export function clampCanvasZoom(zoom: number): number {
  return Math.max(MIN_CANVAS_ZOOM, Math.min(MAX_CANVAS_ZOOM, zoom));
}

/** Keep the same model-space point under a screen-space zoom anchor. */
export function zoomCameraAt(
  camera: CanvasCamera,
  nextZoom: number,
  anchor: { x: number; y: number },
): CanvasCamera {
  const zoom = clampCanvasZoom(nextZoom);
  if (!Number.isFinite(zoom) || zoom === camera.zoom) return camera;
  const ratio = zoom / camera.zoom;
  return {
    zoom,
    pan: {
      x: anchor.x - (anchor.x - camera.pan.x) * ratio,
      y: anchor.y - (anchor.y - camera.pan.y) * ratio,
    },
  };
}

/** Normalize wheel units for mouse wheels and high-resolution touchpads. */
export function wheelZoomFactor(deltaY: number, deltaMode: number, viewportHeight: number): number {
  const pixels = deltaY * (deltaMode === 1 ? 16 : deltaMode === 2 ? viewportHeight : 1);
  if (!Number.isFinite(pixels)) return 1;
  return Math.exp(-Math.max(-480, Math.min(480, pixels)) * 0.0015);
}
