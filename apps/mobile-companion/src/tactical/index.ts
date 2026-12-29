import type * as maplibregl from 'maplibre-gl';
import {
  createTacticalToolsPanel,
  type TacticalTabId,
  type TacticalToolsHandle,
  type TacticalToolsOptions,
} from './tactical_panel';

export {
  computeMobileLosProfile,
  MOBILE_LOS_FREQ_PRESETS,
  MobileLosToolController,
  renderMobileLosSvg,
  wavelengthForMobileFreq,
  type LosControllerState,
  type LosFreqPreset,
  type MobileElevationSampler,
  type MobileLosElevationSample,
  type MobileLosFreqId,
  type MobileLosOptions,
  type MobileLosResult,
} from './los_tool';

export {
  computeMobileViewshed,
  computeViewshedBounds,
  computeViewshedChunked,
  computeViewshedGrid,
  DEFAULT_MOBILE_VIEWSHED_AZIMUTHS,
  DEFAULT_MOBILE_VIEWSHED_GRID_SIZE,
  DEFAULT_MOBILE_VIEWSHED_OUT_SIZE,
  MOBILE_VIEWSHED_RADII_KM,
  MobileViewshedToolController,
  type MobileViewshedParams,
  type MobileViewshedRadiusKm,
  type MobileViewshedResult,
  type ViewshedControllerState,
  type ViewshedElevationPatch,
  type ViewshedMode,
  type ViewshedPatchLoader,
} from './viewshed_tool';

export {
  buildRouteGpxXml,
  computeDemSlopeAStarLeg,
  exportRouteGpx,
  MobileRouteToolController,
  planMobileRoute,
  renderRouteProfileSvg,
  type DemElevationPatch,
  type MobileRouteLegInfo,
  type MobileRouteMode,
  type MobileRouteOptions,
  type MobileRouteResult,
  type MobileRouteWaypoint,
  type RouteControllerState,
} from './route_tool';

export {
  createGazetteerSearcher,
  mountMobileDriveNav,
  type MobileDriveBridgeOptions,
  type MobileDriveHandle,
} from './drive_bridge';

export type { TacticalTabId, TacticalToolsHandle, TacticalToolsOptions };

/**
 * Mounts the mobile Tactical Tools (Fresnel LOS, 360° Viewshed, Offline A* Route Planner)
 * onto a MapLibre map instance with a compact floating `Tools` rail button and bottom sheet.
 */
export function mountTacticalTools(
  map: maplibregl.Map,
  opts: TacticalToolsOptions = {},
): TacticalToolsHandle {
  return createTacticalToolsPanel(map, opts);
}
