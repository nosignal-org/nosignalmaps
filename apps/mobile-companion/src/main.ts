import { Share } from '@capacitor/share';
import * as maplibregl from 'maplibre-gl';
import 'maplibre-gl/dist/maplibre-gl.css';
import { renderInclinometerSvg } from '../../../viewer/src/tools/ui_profile';
import {
  buildMarineLegendGradientCss,
  createDefaultMarineShaderConfig,
  formatMarineSoundingDensityLabel,
  MARINE_SOUNDING_DENSITY_LEVELS,
  normalizeMarinePresetId,
  normalizeMarineSoundingDensity,
  type MarineDepthUnit,
  type MarineReliefPaletteId,
  type MarineReliefPresetId,
  type MarineShaderConfig,
  type MarineSoundingDensity,
} from '../../../viewer/src/protocol/terrain_relief_proto';
import { BackgroundSyncManager } from './background_sync';
import {
  buildGoogleDriveOAuthUrl,
  buildMicrosoftGraphOAuthUrl,
  createGooglePickerSessionConfig,
  evaluateGoogleStorageQuotaWarning,
  parseGooglePickerSelection,
  validateGoogleDriveConfig,
  validateGoogleDriveScope,
  validateOneDriveConfig,
  validateOneDriveScope,
  validateS3CompatibleConfig,
} from './cloud_auth';
import { parseCotXml, type CotSnapshotFeature, type CotSnapshotFeatureCollection } from './cot_snapshot';
import {
  buildStarterTemplateJson,
  CustomUiStore,
  DEFAULT_COMMUNITY_DIRECTORY_URL,
  encodeCompactCustomUiQr,
  encodeSourceCustomUiQr,
  exportProfileJson,
  type InstalledCustomUi,
} from './custom_ui_registry';
import { validateIncomingDeepLink } from './deep_link_guard';
import {
  buildPublicHttpMirrorCandidates,
  isLocalOrLanUrl,
  isValidDownloadUrl,
  packSupportsRangeSlice,
  resolveOffLanDownloadOrder,
} from './download_url_resolver';
import { UsGazetteerIndex } from './gazetteer';
import {
  defaultRemoteAddressZimUrl,
  RemoteZimAddressSearcher,
} from './remote_zim_address_search';
import { createGazetteerSearcher } from './tactical';
import { parseKmlToGeoJson, type SimpleKmlFeatureCollection } from './kml_snapshot';
import { LayerStoreController } from './layer_store_ui';
import {
  formatBytesHuman,
  type BridgeNetworkStatus,
  type BridgeStorageInfo,
  type StoreLayerId,
} from './layer_store_catalog';
import {
  CATALOG_FILTER_CHIPS,
  DEFAULT_CATALOG_PAGE_SIZE,
  filterAndPaginateRemoteCatalog,
  getCatalogProjectLabel,
  mapStoreLayerIdsToProjects,
  normalizeRemoteCatalogPack,
  selectAreaDownloadPacks,
  type CatalogFilterCategoryId,
} from './remote_catalog_filter';
import {
  buildReceiverLayerChecklist,
  evaluateShareGuardrails,
  executeOneScanReceive,
  exportForAtak,
  formatWifiQrString,
  parseMissionDropQr,
  selectFieldTransport,
  type MissionManifestV1,
  type OneScanReceiveResult,
  type ReceiverLayerChecklist,
} from './mission_drop_client';
import { MissionSyncCoordinator, type ExtractedPackageArtifacts } from './mission_sync';
import {
  isAndroidPlatform,
  isMarineUhdOverlayArchive,
  isTerrainUhdOverlayArchive,
  NoSignalNativeBridge,
  type DiscoveredLanServer,
  type LoopbackArchiveSummary,
  type MeshRelayMode,
  type RemoteCatalogPack,
  type SafDirectoryEntry,
  type SeedNetworkBootstrap,
} from './native_bridge';
import {
  evaluateAppUpdateStatus,
  OriginCatalogManager,
  type ArchiveProjectKind,
  type OriginPackEntry,
} from './origin_catalog';
import {
  buildLoopbackBasemapStyle,
  buildOfflinePickerStyle,
  computePaceAreaSqMi,
  computePolygonAreaSqMi,
  ensureOfflinePmtilesProtocol,
  isOnlineOptInEnabled,
  isStrictOfflineAirGap,
  isWorldBasemapArchive,
  OPENFREEMAP_LIBERTY_STYLE_URL,
  RegionPickerController,
  setOnlineOptInEnabled,
  type LandSurfaceMode,
  type MobileViewMode,
  type PacePresetId,
} from './picker_map';
import { encodeCompactBeaconFrame, PrivateSyncClient } from './private_sync_client';
import { encodeMissionQrUri, encodeQrSvg } from './qr_lite';
import {
  buildRemoteSlicePlan,
  coalesceByteSpans,
  createRemoteRangeReader,
  GoogleDriveRangeReader,
  OneDriveRangeReader,
  S3RangeReader,
  SidecarRemoteBridge,
  validateRemoteProviderConfig,
  ZimIdxCache,
} from './remote_range_reader';
import { mountFieldNotes, type FieldNotesController } from './fieldnotes';
import { TakMartiClient } from './tak_marti_client';
import { MobileTrackRecorder, type MobileRecordedTrack } from './track_recorder';
import { ZimStorageCatalog } from './zim_storage';

type SheetTab = 'maps' | 'share' | 'team' | 'more';
type ActivityProfileId = 'hiking' | 'offroad' | 'drive' | 'ham' | 'marine' | 'tactical';

interface ProfileSpec {
  id: ActivityProfileId;
  label: string;
  gloved: boolean;
  layers: {
    terrain: boolean;
    trails: boolean;
    imagery: boolean;
    marine: boolean;
    ham: boolean;
    streetzim: boolean;
  };
}

const ACTIVITY_PROFILES: Record<ActivityProfileId, ProfileSpec> = {
  hiking: {
    id: 'hiking',
    label: 'Hiking',
    gloved: false,
    layers: { terrain: true, trails: true, imagery: false, marine: false, ham: false, streetzim: false },
  },
  offroad: {
    id: 'offroad',
    label: 'Off-Road',
    gloved: true,
    layers: { terrain: true, trails: true, imagery: true, marine: false, ham: false, streetzim: true },
  },
  drive: {
    id: 'drive',
    label: 'Drive',
    gloved: true,
    layers: { terrain: true, trails: true, imagery: false, marine: false, ham: false, streetzim: true },
  },
  ham: {
    id: 'ham',
    label: 'HAM RF',
    gloved: true,
    layers: { terrain: true, trails: false, imagery: false, marine: false, ham: true, streetzim: false },
  },
  marine: {
    id: 'marine',
    label: 'Marine',
    gloved: true,
    layers: { terrain: false, trails: false, imagery: false, marine: true, ham: false, streetzim: false },
  },
  tactical: {
    id: 'tactical',
    label: 'Tactical',
    gloved: false,
    layers: { terrain: true, trails: true, imagery: true, marine: false, ham: true, streetzim: true },
  },
};

const PROFILE_ACCENTS: Record<ActivityProfileId, { accent: string; label: string }> = {
  hiking: { accent: '#5ec296', label: 'Hiking' },
  offroad: { accent: '#e06d3b', label: 'Off-Road' },
  drive: { accent: '#10b981', label: 'Drive' },
  ham: { accent: '#eab354', label: 'HAM RF' },
  marine: { accent: '#38bdf8', label: 'Marine' },
  tactical: { accent: '#94a3b8', label: 'Tactical' },
};

const ACTIVE_PROFILE_STORAGE_KEY = 'nosignal.active_profile.v1';

const PROFILE_ORDER: ActivityProfileId[] = ['hiking', 'offroad', 'drive', 'ham', 'marine', 'tactical'];

const nativeBridge = new NoSignalNativeBridge();
const catalog = new ZimStorageCatalog();
const syncCoordinator = new MissionSyncCoordinator(catalog);
const originCatalog = new OriginCatalogManager();
const customUiStore = new CustomUiStore();
const gazetteer = new UsGazetteerIndex();
const picker = new RegionPickerController();
const backgroundSync = new BackgroundSyncManager();
const trackRecorder = new MobileTrackRecorder();
const privateSync = new PrivateSyncClient();

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function formatBytesCompact(bytes: number): string {
  if (bytes >= 1_073_741_824) return `${(bytes / 1_073_741_824).toFixed(2)} GB`;
  if (bytes >= 1_048_576) return `${(bytes / 1_048_576).toFixed(1)} MB`;
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${bytes} B`;
}

function haversineMiles(lat1: number, lon1: number, lat2: number, lon2: number): number {
  const R = 3958.7613;
  const dLat = ((lat2 - lat1) * Math.PI) / 180;
  const dLon = ((lon2 - lon1) * Math.PI) / 180;
  const a =
    Math.sin(dLat / 2) * Math.sin(dLat / 2) +
    Math.cos((lat1 * Math.PI) / 180) *
      Math.cos((lat2 * Math.PI) / 180) *
      Math.sin(dLon / 2) *
      Math.sin(dLon / 2);
  return 2 * R * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
}

function bearingDeg(lat1: number, lon1: number, lat2: number, lon2: number): number {
  const phi1 = (lat1 * Math.PI) / 180;
  const phi2 = (lat2 * Math.PI) / 180;
  const dLam = ((lon2 - lon1) * Math.PI) / 180;
  const y = Math.sin(dLam) * Math.cos(phi2);
  const x = Math.cos(phi1) * Math.sin(phi2) - Math.sin(phi1) * Math.cos(phi2) * Math.cos(dLam);
  return (((Math.atan2(y, x) * 180) / Math.PI) + 360) % 360;
}

function buildDemoConvoyGeoJson(centerLon: number, centerLat: number): CotSnapshotFeatureCollection {
  const nowIso = new Date().toISOString();
  const members: Array<{
    uid: string;
    callsign: string;
    role: string;
    dLon: number;
    dLat: number;
    type: string;
    remarks: string;
  }> = [
    { uid: 'demo-truck-1', callsign: 'RIG-1 LEAD', role: 'Vehicle', dLon: 0.0, dLat: 0.012, type: 'a-f-G-E-V', remarks: 'Lead rig · Wi-Fi / NoSignalMesh' },
    { uid: 'demo-truck-2', callsign: 'RIG-2 MID', role: 'Vehicle', dLon: -0.028, dLat: -0.008, type: 'a-f-G-E-V', remarks: 'Trail relay · Multipeer' },
    { uid: 'demo-truck-3', callsign: 'HAM-BASE', role: 'HAM', dLon: 0.036, dLat: 0.024, type: 'a-f-G-U-C', remarks: 'Ridge repeater · 146.520 MHz' },
    { uid: 'demo-truck-4', callsign: 'SAR-TAIL', role: 'SAR', dLon: -0.049, dLat: -0.031, type: 'a-f-G-U-C-I', remarks: 'Tail sweep · Bluetooth Mesh (Planned)' },
  ];
  const features: CotSnapshotFeature[] = members.map((m) => ({
    type: 'Feature',
    geometry: {
      type: 'Point',
      coordinates: [centerLon + m.dLon, centerLat + m.dLat],
    },
    properties: {
      uid: m.uid,
      callsign: m.callsign,
      type: m.type,
      affiliation: 'friendly',
      color: '#38bdf8',
      haeM: 1320,
      groupName: m.role,
      groupRole: m.remarks.includes('Bluetooth') ? 'Bluetooth Mesh (Planned)' : m.remarks.includes('Multipeer') ? 'Multipeer' : 'NoSignalMesh',
      how: 'm-g',
      time: nowIso,
      stale: new Date(Date.now() + 10 * 60_000).toISOString(),
      remarks: m.remarks,
    },
  }));
  return {
    type: 'FeatureCollection',
    features,
  };
}

async function initCompanionApp(): Promise<void> {
  const mapEl = document.getElementById('aoi-map');
  const toastEl = document.getElementById('status-toast');
  const gazInput = document.getElementById('gazetteer-query') as HTMLInputElement | null;
  const btnGazClear = document.getElementById('btn-gazetteer-clear') as HTMLButtonElement | null;
  const gazResultsEl = document.getElementById('gazetteer-results') as HTMLElement | null;
  const btnProfilePill = document.getElementById('btn-profile-pill') as HTMLButtonElement | null;
  const profilePillDot = document.getElementById('profile-pill-dot') as HTMLElement | null;
  const profilePillLabel = document.getElementById('profile-pill-label');
  const profileDropdownMenu = document.getElementById('profile-dropdown-menu') as HTMLElement | null;
  const profileDdCustomWrap = document.getElementById('profile-dd-custom-wrap') as HTMLElement | null;
  const profileDdCustomList = document.getElementById('profile-dd-custom-list') as HTMLElement | null;
  const btnProfileOpenCustomUis = document.getElementById('btn-profile-open-custom-uis') as HTMLButtonElement | null;
  const panelCustomUis = document.getElementById('panel-custom-uis') as HTMLElement | null;
  const customUiSourceInput = document.getElementById('custom-ui-source-input') as HTMLInputElement | null;
  const btnCustomUiInstall = document.getElementById('btn-custom-ui-install') as HTMLButtonElement | null;
  const btnCustomUiImportFile = document.getElementById('btn-custom-ui-import-file') as HTMLButtonElement | null;
  const inputCustomUiFile = document.getElementById('input-custom-ui-file') as HTMLInputElement | null;
  const btnCustomUiShareActive = document.getElementById('btn-custom-ui-share-active') as HTMLButtonElement | null;
  const btnCustomUiExportTemplate = document.getElementById('btn-custom-ui-export-template') as HTMLButtonElement | null;
  const customUiStatusEl = document.getElementById('custom-ui-status') as HTMLElement | null;
  const customUiQrBox = document.getElementById('custom-ui-qr-box') as HTMLElement | null;
  const customUiQrSvg = document.getElementById('custom-ui-qr-svg') as HTMLElement | null;
  const customUiQrUri = document.getElementById('custom-ui-qr-uri') as HTMLInputElement | null;
  const btnCustomUiQrCopy = document.getElementById('btn-custom-ui-qr-copy') as HTMLButtonElement | null;
  const btnCustomUiQrClose = document.getElementById('btn-custom-ui-qr-close') as HTMLButtonElement | null;
  const customUiQrCaption = document.getElementById('custom-ui-qr-caption') as HTMLElement | null;
  const customUiInstalledWrap = document.getElementById('custom-ui-installed-wrap') as HTMLElement | null;
  const customUiInstalledList = document.getElementById('custom-ui-installed-list') as HTMLElement | null;
  const customUiDirectoryUrlInput = document.getElementById('custom-ui-directory-url') as HTMLInputElement | null;
  const btnCustomUiDirRefresh = document.getElementById('btn-custom-ui-dir-refresh') as HTMLButtonElement | null;
  const customUiDirectoryList = document.getElementById('custom-ui-directory-list') as HTMLElement | null;
  const mapModeChip = document.getElementById('map-mode-chip') as HTMLElement | null;
  const btnMapModeDone = document.getElementById('btn-map-mode-done') as HTMLButtonElement | null;
  const btnMapModeClear = document.getElementById('btn-map-mode-clear') as HTMLButtonElement | null;

  // Right-edge floating rail & Layers sheet
  const btnLocateMe = document.getElementById('btn-locate-me') as HTMLButtonElement | null;
  const btnMapLayers = document.getElementById('btn-map-layers') as HTMLButtonElement | null;
  const layersRailDot = document.getElementById('layers-rail-dot') as HTMLElement | null;
  const layersPanel = document.getElementById('layers-panel') as HTMLElement | null;
  const btnLayersBasic = document.getElementById('btn-layers-basic') as HTMLButtonElement | null;
  const btnLayersAdvanced = document.getElementById('btn-layers-advanced') as HTMLButtonElement | null;
  const layersAdvBadge = document.getElementById('layers-adv-badge') as HTMLElement | null;
  const btnLayersClose = document.getElementById('btn-layers-close') as HTMLButtonElement | null;
  const btnLayersBasemapOnline = document.getElementById('btn-layers-basemap-online') as HTMLButtonElement | null;
  const btnLayersBasemapOffline = document.getElementById('btn-layers-basemap-offline') as HTMLButtonElement | null;
  const layersOnlineAirgapNote = document.getElementById('layers-online-airgap-note') as HTMLElement | null;
  const btnLayersSwitchDomain = document.getElementById('btn-layers-switch-domain') as HTMLButtonElement | null;
  const layersDomainLand = document.getElementById('layers-domain-land') as HTMLElement | null;
  const landSecondaryCard = document.getElementById('land-secondary-card') as HTMLDetailsElement | null;
  const landSecondaryCardBody = document.getElementById('land-secondary-card-body') as HTMLElement | null;
  const landLayersSection = document.getElementById('land-layers-section') as HTMLElement | null;
  const landSectionLabel = document.getElementById('land-section-label') as HTMLElement | null;
  const visTerrainLabel = document.getElementById('vis-terrain-label') as HTMLElement | null;
  const landSurfaceRow = document.getElementById('land-surface-row') as HTMLElement | null;
  const btnSurfaceSatellite = document.getElementById('btn-surface-satellite') as HTMLButtonElement | null;
  const btnSurfaceLidar = document.getElementById('btn-surface-lidar') as HTMLButtonElement | null;
  const landSurfaceBtns = document.querySelectorAll<HTMLButtonElement>('[data-land-surface]');
  const imageryOpacityRow = document.getElementById('imagery-opacity-row') as HTMLElement | null;
  const visImageryOpacitySlider = document.getElementById('vis-imagery-opacity') as HTMLInputElement | null;
  const visImageryOpacityVal = document.getElementById('vis-imagery-opacity-val');
  const contoursOverlayRow = document.getElementById('contours-overlay-row') as HTMLElement | null;
  const visContoursChk = document.getElementById('vis-contours') as HTMLInputElement | null;
  const land3dExagRow = document.getElementById('land-3d-exag-row') as HTMLElement | null;
  const sliderLand3dExag = document.getElementById('slider-land-3d-exag') as HTMLInputElement | null;
  const valLand3dExag = document.getElementById('val-land-3d-exag');
  const landReliefExagRow = document.getElementById('land-relief-exag-row') as HTMLElement | null;
  const sliderLandReliefExag = document.getElementById('slider-land-relief-exag') as HTMLInputElement | null;
  const valLandReliefExag = document.getElementById('val-land-relief-exag');
  const landShadowsRow = document.getElementById('land-shadows-row') as HTMLElement | null;
  const visLandShadowsChk = document.getElementById('vis-land-shadows') as HTMLInputElement | null;
  const btnSurfaceQuick = document.getElementById('btn-surface-quick') as HTMLButtonElement | null;
  const slopeOverlayRow = document.getElementById('slope-overlay-row') as HTMLElement | null;
  const visSlopeOverlayChk = document.getElementById('vis-slope-overlay') as HTMLInputElement | null;
  const slopeLegendWrap = document.getElementById('slope-legend-wrap') as HTMLElement | null;
  const elevBandRow = document.getElementById('elev-band-row') as HTMLElement | null;
  const visElevBandOverlayChk = document.getElementById('vis-elev-band-overlay') as HTMLInputElement | null;
  const elevBandControls = document.getElementById('elev-band-controls') as HTMLElement | null;
  const sliderElevMin = document.getElementById('slider-elev-min') as HTMLInputElement | null;
  const valElevMin = document.getElementById('val-elev-min');
  const sliderElevMax = document.getElementById('slider-elev-max') as HTMLInputElement | null;
  const valElevMax = document.getElementById('val-elev-max');
  const trailsOverlayRow = document.getElementById('trails-overlay-row') as HTMLElement | null;
  const streetsOverlayRow = document.getElementById('streets-overlay-row') as HTMLElement | null;
  const streetsOverlaySub = document.getElementById('streets-overlay-sub') as HTMLElement | null;
  const btnStreetsGetPack = document.getElementById('btn-streets-get-pack') as HTMLButtonElement | null;
  const rfClutterOverlayRow = document.getElementById('rf-clutter-overlay-row') as HTMLElement | null;
  const visTerrainChk = document.getElementById('vis-terrain') as HTMLInputElement | null;
  const visMarineChk = document.getElementById('vis-marine') as HTMLInputElement | null;
  const visTrailsChk = document.getElementById('vis-trails') as HTMLInputElement | null;
  const visStreetsChk = document.getElementById('vis-streets') as HTMLInputElement | null;
  const visRfClutterChk = document.getElementById('vis-rf-clutter') as HTMLInputElement | null;
  const uiPacksWrapEl = document.getElementById('ui-packs-wrap') as HTMLElement | null;
  const uiPacksListEl = document.getElementById('ui-packs-list');
  const visView3dChk = document.getElementById('vis-view-3d') as HTMLInputElement | null;
  const visTerrain3dChk = document.getElementById('vis-terrain-3d') as HTMLInputElement | null;
  const visTerrain3dLabel = document.getElementById('vis-terrain-3d-label') as HTMLElement | null;
  const visTerrain3dSub = document.getElementById('vis-terrain-3d-sub') as HTMLElement | null;
  const slider3dPitch = document.getElementById('slider-3d-pitch') as HTMLInputElement | null;
  const val3dPitch = document.getElementById('val-3d-pitch');
  const layersDomainMarine = document.getElementById('layers-domain-marine') as HTMLElement | null;
  const marineSecondaryCard = document.getElementById('marine-secondary-card') as HTMLDetailsElement | null;
  const marineSecondaryCardBody = document.getElementById('marine-secondary-card-body') as HTMLElement | null;
  const marinePresetSection = document.getElementById('marine-preset-section') as HTMLElement | null;
  const marineSectionLabel = document.getElementById('marine-section-label') as HTMLElement | null;
  const marineShaderDetails = document.getElementById('marine-shader-details') as HTMLDetailsElement | null;
  const marineSlopeStrRow = document.getElementById('marine-slope-str-row') as HTMLElement | null;
  const marineUhdBadge = document.getElementById('marine-uhd-badge') as HTMLElement | null;
  const marineUhdPill = document.getElementById('marine-uhd-pill') as HTMLButtonElement | null;
  const marineUhdPillText = document.getElementById('marine-uhd-pill-text') as HTMLElement | null;
  const layerMarineUhdWrap = document.getElementById('layer-marine-uhd-wrap') as HTMLElement | null;
  const layerMarineUhdChk = document.getElementById('layer-marine-uhd') as HTMLInputElement | null;
  const terrainUhdBadge = document.getElementById('terrain-uhd-badge') as HTMLElement | null;
  const terrainUhdPill = document.getElementById('terrain-uhd-pill') as HTMLButtonElement | null;
  const terrainUhdPillText = document.getElementById('terrain-uhd-pill-text') as HTMLElement | null;
  const layerTerrainUhdWrap = document.getElementById('layer-terrain-uhd-wrap') as HTMLElement | null;
  const layerTerrainUhdChk = document.getElementById('layer-terrain-uhd') as HTMLInputElement | null;
  const marineAutoBadge = document.getElementById('marine-auto-badge');
  const selectMarinePreset = document.getElementById('select-marine-preset') as HTMLSelectElement | null;
  const marineLegendBar = document.getElementById('marine-legend-bar') as HTMLElement | null;
  const marineLegendMin = document.getElementById('marine-legend-min');
  const marineLegendMid = document.getElementById('marine-legend-mid');
  const marineLegendMax = document.getElementById('marine-legend-max');
  const selectMarinePalette = document.getElementById('select-marine-palette') as HTMLSelectElement | null;
  const marineCustomColorsRow = document.getElementById('marine-custom-colors-row') as HTMLElement | null;
  const marineOledColorNote = document.getElementById('marine-oled-color-note') as HTMLElement | null;
  const colorMarineShallow = document.getElementById('color-marine-shallow') as HTMLInputElement | null;
  const colorMarineMid = document.getElementById('color-marine-mid') as HTMLInputElement | null;
  const colorMarineDeep = document.getElementById('color-marine-deep') as HTMLInputElement | null;
  const marineUnitBtns = document.querySelectorAll<HTMLButtonElement>('[data-marine-unit]');
  const btnSoundingDec = document.getElementById('btn-sounding-dec') as HTMLButtonElement | null;
  const valSoundingDensity = document.getElementById('val-sounding-density');
  const btnSoundingInc = document.getElementById('btn-sounding-inc') as HTMLButtonElement | null;
  const sliderMarineMinDepth = document.getElementById('slider-marine-min-depth') as HTMLInputElement | null;
  const valMarineMinDepth = document.getElementById('val-marine-min-depth');
  const sliderMarineMaxDepth = document.getElementById('slider-marine-max-depth') as HTMLInputElement | null;
  const valMarineMaxDepth = document.getElementById('val-marine-max-depth');
  const sliderMarineExag = document.getElementById('slider-marine-exag') as HTMLInputElement | null;
  const valMarineExag = document.getElementById('val-marine-exag');
  const sliderMarine3dExag = document.getElementById('slider-marine-3d-exag') as HTMLInputElement | null;
  const valMarine3dExag = document.getElementById('val-marine-3d-exag');
  const sliderMarineAz = document.getElementById('slider-marine-az') as HTMLInputElement | null;
  const valMarineAz = document.getElementById('val-marine-az');
  const sliderMarineEl = document.getElementById('slider-marine-el') as HTMLInputElement | null;
  const valMarineEl = document.getElementById('val-marine-el');
  const sliderMarineOpacity = document.getElementById('slider-marine-opacity') as HTMLInputElement | null;
  const valMarineOpacity = document.getElementById('val-marine-opacity');
  const chkMarineMultidir = document.getElementById('chk-marine-multidir') as HTMLInputElement | null;
  const chkMarineSlopeHi = document.getElementById('chk-marine-slope-hi') as HTMLInputElement | null;
  const sliderMarineSlopeStr = document.getElementById('slider-marine-slope-str') as HTMLInputElement | null;
  const valMarineSlopeStr = document.getElementById('val-marine-slope-str');
  const btnMarineResetAuto = document.getElementById('btn-marine-reset-auto') as HTMLButtonElement | null;
  const visFootprintsChk = document.getElementById('vis-footprints') as HTMLInputElement | null;
  const visCotChk = document.getElementById('vis-cot') as HTMLInputElement | null;
  const visCotLabel = document.getElementById('vis-cot-label') as HTMLElement | null;
  const visAoiChk = document.getElementById('vis-aoi') as HTMLInputElement | null;
  const layersPacksListEl = document.getElementById('layers-packs-list');
  const btnLayersResetDefaults = document.getElementById('btn-layers-reset-defaults') as HTMLButtonElement | null;
  const paceLidarBtns = document.querySelectorAll<HTMLButtonElement>('[data-pace-lidar]');
  const btnGlobe = document.getElementById('btn-globe') as HTMLButtonElement | null;
  const btnOledToggle = document.getElementById('btn-oled-toggle') as HTMLButtonElement | null;
  const btnTrackToggle = document.getElementById('btn-track-toggle') as HTMLButtonElement | null;

  // Off-Road Pitch/Roll Tilt Gauge HUD
  const offroadTiltHud = document.getElementById('offroad-tilt-hud') as HTMLElement | null;
  const offroadTiltSvgEl = document.getElementById('offroad-tilt-svg');
  const offroadPitchValEl = document.getElementById('offroad-pitch-val');
  const offroadRollValEl = document.getElementById('offroad-roll-val');
  const btnOffroadZero = document.getElementById('btn-offroad-zero') as HTMLButtonElement | null;
  const btnOffroadTiltHide = document.getElementById('btn-offroad-tilt-hide') as HTMLButtonElement | null;
  const offroadTiltLayerRow = document.getElementById('offroad-tilt-layer-row') as HTMLElement | null;
  const visOffroadTiltChk = document.getElementById('vis-offroad-tilt') as HTMLInputElement | null;
  const chkMoreOffroadTilt = document.getElementById('chk-more-offroad-tilt') as HTMLInputElement | null;

  // Bottom sheet & dock
  const bottomSheet = document.getElementById('bottom-sheet') as HTMLElement | null;
  const sheetTitle = document.getElementById('sheet-title');
  const btnSheetClose = document.getElementById('btn-sheet-close') as HTMLButtonElement | null;
  const dockTabs = document.querySelectorAll<HTMLButtonElement>('.dock-tab');

  // Maps tab
  const btnDrawPolygon = document.getElementById('btn-draw-polygon') as HTMLButtonElement | null;
  const btnAddBullseye = document.getElementById('btn-add-bullseye') as HTMLButtonElement | null;
  const btnClearArea = document.getElementById('btn-clear-area') as HTMLButtonElement | null;
  const paceTunerBar = document.getElementById('pace-tuner-bar') as HTMLElement | null;
  const paceTunerStatsEl = document.getElementById('pace-tuner-stats');
  const paceTunerEstEl = document.getElementById('pace-tuner-est');
  const paceRingTogglesEl = document.getElementById('pace-ring-toggles');
  const paceRadiusSlider = document.getElementById('pace-radius-slider') as HTMLInputElement | null;
  const paceRadiusValueEl = document.getElementById('pace-radius-value');
  const btnPaceClear = document.getElementById('btn-pace-clear') as HTMLButtonElement | null;
  const btnPaceUse = document.getElementById('btn-pace-use') as HTMLButtonElement | null;
  const polygonTunerBar = document.getElementById('polygon-tuner-bar') as HTMLElement | null;
  const polygonTunerTitleEl = document.getElementById('polygon-tuner-title');
  const polygonTunerStatsEl = document.getElementById('polygon-tuner-stats');
  const polygonTunerEstEl = document.getElementById('polygon-tuner-est');
  const btnPolyModeSculpt = document.getElementById('btn-poly-mode-sculpt') as HTMLButtonElement | null;
  const btnPolyModeTap = document.getElementById('btn-poly-mode-tap') as HTMLButtonElement | null;
  const btnPolyUndo = document.getElementById('btn-poly-undo') as HTMLButtonElement | null;
  const btnPolyClear = document.getElementById('btn-poly-clear') as HTMLButtonElement | null;
  const btnPolyUse = document.getElementById('btn-poly-use') as HTMLButtonElement | null;
  const shareActiveAreaBadgeEl = document.getElementById('share-active-area-badge');
  const selectedAreasListEl = document.getElementById('selected-areas-list');
  const areaSummaryEl = document.getElementById('area-summary');
  const sizeEstimateEl = document.getElementById('size-estimate-label');
  const chkBundleViewer = document.getElementById('chk-bundle-viewer') as HTMLInputElement | null;
  const btnDownloadArea = document.getElementById('btn-download-area') as HTMLButtonElement | null;
  const setupBannerEl = document.getElementById('basemap-setup-banner') as HTMLElement | null;
  const setupBannerSubEl = document.getElementById('setup-banner-sub');
  const btnSetupDismiss = document.getElementById('btn-setup-dismiss') as HTMLButtonElement | null;
  const appUpdateBannerEl = document.getElementById('app-update-banner') as HTMLElement | null;
  const appUpdateTitleEl = document.getElementById('app-update-title');
  const appUpdateSubEl = document.getElementById('app-update-sub');
  const appUpdateLinkEl = document.getElementById('app-update-link') as HTMLAnchorElement | null;
  const btnAppUpdateDismiss = document.getElementById('btn-app-update-dismiss') as HTMLButtonElement | null;
  const CURRENT_APP_VERSION = '0.1.4';
  let appUpdateDismissed = false;
  let allowR2OnMeteredPolicy = false;
  let r2PausedForMetered = false;

  const isMeteredConnection = (): boolean => {
    const conn = (navigator as unknown as { connection?: { saveData?: boolean; type?: string } }).connection;
    if (!conn) return false;
    return Boolean(conn.saveData) || conn.type === 'cellular';
  };

  const evaluateMeteredState = () => {
    const metered = isMeteredConnection();
    const shouldPause = metered && !allowR2OnMeteredPolicy;
    if (shouldPause && !r2PausedForMetered) {
      r2PausedForMetered = true;
      showToast('Cellular / metered network detected — R2 background downloads paused', 3200);
    } else if (!shouldPause && r2PausedForMetered) {
      r2PausedForMetered = false;
      showToast('Unmetered network restored — R2 downloads enabled', 2500);
    }
  };

  btnAppUpdateDismiss?.addEventListener('click', () => {
    appUpdateDismissed = true;
    if (appUpdateBannerEl) appUpdateBannerEl.hidden = true;
  });
  const netConn = (navigator as unknown as { connection?: EventTarget }).connection;
  netConn?.addEventListener?.('change', evaluateMeteredState);
  evaluateMeteredState();
  const setupProgressTrack = document.getElementById('setup-progress-track') as HTMLElement | null;
  const setupProgressFill = document.getElementById('setup-progress-fill') as HTMLElement | null;
  const setupServerUrlInput = document.getElementById('setup-server-url') as HTMLInputElement | null;
  const btnSetupDownloadBasemap = document.getElementById('btn-setup-download-basemap') as HTMLButtonElement | null;
  const mapsServerUrlInput = document.getElementById('maps-server-url') as HTMLInputElement | null;
  const btnMapsScanLan = document.getElementById('btn-maps-scan-lan') as HTMLButtonElement | null;
  const btnMapsSyncSeed = document.getElementById('btn-maps-sync-seed') as HTMLButtonElement | null;
  const btnMapsLoadCatalog = document.getElementById('btn-maps-load-catalog') as HTMLButtonElement | null;
  const mapsSeedSummaryEl = document.getElementById('maps-seed-summary') as HTMLElement | null;
  const mapsDiscoveredServersEl = document.getElementById('maps-discovered-servers') as HTMLElement | null;
  const mapsDownloadConfirmEl = document.getElementById('maps-download-confirm') as HTMLElement | null;
  const mapsConfirmTitleEl = document.getElementById('maps-confirm-title');
  const mapsConfirmSubEl = document.getElementById('maps-confirm-sub');
  const mapsConfirmSliceRowEl = document.getElementById('maps-confirm-slice-row') as HTMLElement | null;
  const chkConfirmRangeSlice = document.getElementById('chk-confirm-range-slice') as HTMLInputElement | null;
  const mapsConfirmSliceHintEl = document.getElementById('maps-confirm-slice-hint');
  const mapsConfirmListEl = document.getElementById('maps-confirm-list');
  const btnConfirmCancel = document.getElementById('btn-confirm-cancel') as HTMLButtonElement | null;
  const btnConfirmStart = document.getElementById('btn-confirm-start') as HTMLButtonElement | null;
  const btnMapsCancelDownload = document.getElementById('btn-maps-cancel-download') as HTMLButtonElement | null;
  const mapsDownloadStatusEl = document.getElementById('maps-download-status') as HTMLElement | null;
  const mapsProgressTrack = document.getElementById('maps-progress-track') as HTMLElement | null;
  const mapsProgressFill = document.getElementById('maps-progress-fill') as HTMLElement | null;
  const mapsCatalogControlsEl = document.getElementById('maps-catalog-controls') as HTMLElement | null;
  const mapsCatalogSearchEl = document.getElementById('maps-catalog-search') as HTMLInputElement | null;
  const mapsCatalogFiltersEl = document.getElementById('maps-catalog-filters') as HTMLElement | null;
  const mapsCatalogMetaEl = document.getElementById('maps-catalog-meta') as HTMLElement | null;
  const mapsCatalogListEl = document.getElementById('maps-catalog-list');
  const mapsCatalogPagerEl = document.getElementById('maps-catalog-pager') as HTMLElement | null;
  const offlineStorageSummaryEl = document.getElementById('offline-storage-summary');
  const btnClearSlices = document.getElementById('btn-clear-slices') as HTMLButtonElement | null;
  const btnAddSafFolder = document.getElementById('btn-add-saf-folder') as HTMLButtonElement | null;
  const safFat32WarningEl = document.getElementById('saf-fat32-warning') as HTMLElement | null;
  const safFoldersListEl = document.getElementById('saf-folders-list') as HTMLElement | null;
  // Android SAF microSD/USB mounting is Android-only; hide cleanly on iOS/iPadOS/web.
  if (btnAddSafFolder && !isAndroidPlatform()) {
    btnAddSafFolder.hidden = true;
  }
  const chkAllowOnlineMode = document.getElementById('chk-allow-online-mode') as HTMLInputElement | null;
  const listEl = document.getElementById('zim-catalog');
  const btnHandoff = document.getElementById('btn-handoff-itak') as HTMLButtonElement | null;
  const btnTrackExport = document.getElementById('btn-track-export') as HTMLButtonElement | null;

  // Share tab
  const shareQrSvgEl = document.getElementById('share-qr-svg');
  const shareQrCaptionEl = document.getElementById('share-qr-caption');
  const btnShareText = document.getElementById('btn-share-text') as HTMLButtonElement | null;
  const dropTransportBannerEl = document.getElementById('drop-transport-banner');
  const btnDropHotspot = document.getElementById('btn-drop-share-hotspot') as HTMLButtonElement | null;
  const btnDropMultipeer = document.getElementById('btn-drop-share-multipeer') as HTMLButtonElement | null;
  const btnDropExportAtak = document.getElementById('btn-drop-export-atak') as HTMLButtonElement | null;
  const dropQrInput = document.getElementById('drop-qr-input') as HTMLInputElement | null;
  const btnDropScanQr = document.getElementById('btn-drop-scan-qr') as HTMLButtonElement | null;
  const btnDropReceive = document.getElementById('btn-drop-receive') as HTMLButtonElement | null;
  const dropStatusEl = document.getElementById('drop-status-line');
  const dropChecklistEl = document.getElementById('drop-layer-checklist');
  const chkDropStockQr = document.getElementById('chk-drop-stock-qr') as HTMLInputElement | null;
  const dropStockQrPanel = document.getElementById('drop-stock-qr-panel') as HTMLElement | null;
  const dropWifiQrTextEl = document.getElementById('drop-wifi-qr-text');
  const dropFallbackUrlTextEl = document.getElementById('drop-fallback-url-text');

  // Team tab
  const teamCallsignInput = document.getElementById('team-callsign') as HTMLInputElement | null;
  const teamRoleSelect = document.getElementById('team-role') as HTMLSelectElement | null;
  const btnTeamShareToggle = document.getElementById('btn-team-share-toggle') as HTMLButtonElement | null;
  const btnLoadDemoConvoy = document.getElementById('btn-load-demo-convoy') as HTMLButtonElement | null;
  const teamBeaconStatusEl = document.getElementById('team-beacon-status');
  const teamRosterListEl = document.getElementById('team-roster-list');
  const overlaySummaryEl = document.getElementById('overlay-summary');
  const inputPkg = document.getElementById('input-package') as HTMLInputElement | null;

  // More tab
  const chkOledMode = document.getElementById('chk-oled-mode') as HTMLInputElement | null;
  const chkGlovedMode = document.getElementById('chk-gloved-mode') as HTMLInputElement | null;
  const chkGpsLocation = document.getElementById('chk-gps-location') as HTMLInputElement | null;
  const btnPrivacyInfo = document.getElementById('btn-privacy-info') as HTMLButtonElement | null;
  const btnPrivacyClose = document.getElementById('btn-privacy-close') as HTMLButtonElement | null;
  const privacyModal = document.getElementById('privacy-modal') as HTMLElement | null;
  const meshStatusBannerEl = document.getElementById('mesh-status-banner');
  const btnMeshToggle = document.getElementById('btn-mesh-toggle') as HTMLButtonElement | null;
  const meshRelaySelect = document.getElementById('mesh-relay-mode') as HTMLSelectElement | null;
  const meshEndpointIdEl = document.getElementById('mesh-endpoint-id');
  const btnMeshCopyId = document.getElementById('btn-mesh-copy-id') as HTMLButtonElement | null;
  const btnMeshShareDrop = document.getElementById('btn-mesh-share-drop') as HTMLButtonElement | null;
  const meshTicketInput = document.getElementById('mesh-ticket-input') as HTMLInputElement | null;
  const btnMeshPullRanges = document.getElementById('btn-mesh-pull-ranges') as HTMLButtonElement | null;
  const meshDetailLineEl = document.getElementById('mesh-detail-line');
  const originUrlInput = document.getElementById('origin-url') as HTMLInputElement | null;
  const seedChannelSelect = document.getElementById('seed-channel-select') as HTMLSelectElement | null;
  const seedBootstrapUrlInput = document.getElementById('seed-bootstrap-url') as HTMLInputElement | null;
  const seedPubkeyInput = document.getElementById('seed-publisher-pubkey') as HTMLInputElement | null;
  const seedInviteTokenInput = document.getElementById('seed-invite-token') as HTMLInputElement | null;
  const btnSeedSync = document.getElementById('btn-seed-sync') as HTMLButtonElement | null;
  const seedNetworkStatusEl = document.getElementById('seed-network-status') as HTMLElement | null;
  const btnOriginScanLan = document.getElementById('btn-origin-scan-lan') as HTMLButtonElement | null;
  const btnLoadOrigin = document.getElementById('btn-load-origin') as HTMLButtonElement | null;
  const btnArchiveFlagship = document.getElementById('btn-archive-flagship') as HTMLButtonElement | null;
  const originPackListEl = document.getElementById('origin-pack-list');

  const btnTopOffline = document.getElementById('btn-top-offline') as HTMLButtonElement | null;
  const btnResetNorth = document.getElementById('btn-reset-north') as HTMLButtonElement | null;
  const mobileLiveDlPill = document.getElementById('mobile-live-dl-pill') as HTMLButtonElement | null;
  const mobileLiveDlSpeedEl = document.getElementById('mobile-live-dl-speed');
  const mobileLiveDlBarFillEl = document.getElementById('mobile-live-dl-bar-fill') as HTMLElement | null;
  const mobileLiveDlPctEl = document.getElementById('mobile-live-dl-pct');
  const mobileLiveDlSourceEl = document.getElementById('mobile-live-dl-source');
  const viewModeDockEl = document.getElementById('view-mode-dock') as HTMLElement | null;
  const viewModeButtons = Array.from(
    document.querySelectorAll<HTMLButtonElement>('#view-mode-dock [data-view-mode]'),
  );

  const formatTransferSpeed = (bytesPerSec: number): string => {
    if (!Number.isFinite(bytesPerSec) || bytesPerSec <= 0) return '0 KB/s';
    if (bytesPerSec >= 1_048_576) return `${(bytesPerSec / 1_048_576).toFixed(1)} MB/s`;
    return `${Math.max(1, Math.round(bytesPerSec / 1024))} KB/s`;
  };

  const resolveSourceKind = (label: string): { text: 'LAN' | 'P2P' | 'R2'; cls: 'src-lan' | 'src-p2p' | 'src-r2' } => {
    const low = label.toLowerCase();
    if (low.includes('lan') || low.includes('local') || low.includes('mdns')) {
      return { text: 'LAN', cls: 'src-lan' };
    }
    if (low.includes('p2p') || low.includes('iroh') || low.includes('mesh') || low.includes('peer')) {
      return { text: 'P2P', cls: 'src-p2p' };
    }
    return { text: 'R2', cls: 'src-r2' };
  };

  const updateMobileLiveDownloadPill = (
    state: { active: boolean; pct?: number; bytesPerSec?: number; sourceLabel?: string; speedText?: string },
  ) => {
    document.body.classList.toggle('dl-active', Boolean(state.active));
    if (!mobileLiveDlPill) return;
    if (!state.active) {
      mobileLiveDlPill.hidden = true;
      return;
    }
    const pct = Math.max(0, Math.min(100, Math.round(state.pct ?? 0)));
    const src = resolveSourceKind(state.sourceLabel ?? 'R2');
    if (mobileLiveDlSpeedEl) {
      mobileLiveDlSpeedEl.textContent = state.speedText ?? formatTransferSpeed(state.bytesPerSec ?? 0);
    }
    if (mobileLiveDlBarFillEl) {
      mobileLiveDlBarFillEl.style.width = `${pct}%`;
    }
    if (mobileLiveDlPctEl) {
      mobileLiveDlPctEl.textContent = `${pct}%`;
    }
    if (mobileLiveDlSourceEl) {
      mobileLiveDlSourceEl.textContent = src.text;
      mobileLiveDlSourceEl.className = `mobile-live-dl-source ${src.cls}`;
    }
    mobileLiveDlPill.hidden = false;
  };

  const syncViewModeDockUi = (mode: MobileViewMode) => {
    document.body.dataset.viewMode = mode;
    for (const btn of viewModeButtons) {
      const match = btn.dataset.viewMode === mode;
      btn.classList.toggle('active', match);
      btn.setAttribute('aria-pressed', match ? 'true' : 'false');
    }
  };

  const LAYER_VIS_STORAGE_KEY = 'nosignal_layer_vis_v1';
  const LAYERS_UI_MODE_STORAGE_KEY = 'nosignal.layers_ui_mode.v1';
  const OLED_MODE_STORAGE_KEY = 'nosignal_oled_mode';
  const OFFROAD_TILT_HUD_STORAGE_KEY = 'nosignal.offroad_tilt_hud_enabled.v1';
  type LayersUiMode = 'basic' | 'advanced';
  let layersUiMode: LayersUiMode = (() => {
    try {
      return localStorage.getItem(LAYERS_UI_MODE_STORAGE_KEY) === 'advanced' ? 'advanced' : 'basic';
    } catch {
      return 'basic';
    }
  })();
  let desiredPitchDeg = 0;
  let lastNonZeroPitchDeg = 55;
  let marineShaderDetailsAutoOpened = false;
  let map: maplibregl.Map | null = null;
  let activeTab: SheetTab | null = null;
  let currentProfile: ActivityProfileId = 'hiking';
  let activeCustomUi: InstalledCustomUi | null = null;
  let isOledMode = (() => {
    try { return localStorage.getItem(OLED_MODE_STORAGE_KEY) === '1'; } catch { return false; }
  })();
  let offroadTiltEnabled = (() => {
    try {
      const raw = localStorage.getItem(OFFROAD_TILT_HUD_STORAGE_KEY);
      if (raw === '0' || raw === 'false') return false;
      return true;
    } catch {
      return true;
    }
  })();
  let isGlovedMode = nativeBridge.platform === 'android';
  let glovedUserOverride = false;
  let mapInteractionMode: 'none' | 'polygon' | 'bullseye' = 'none';
  let polygonSubMode: 'sculpt' | 'tap' = 'sculpt';
  let polygonVertices: Array<[number, number]> = [];
  let polygonHistory: Array<Array<[number, number]>> = [];
  let lastArtifacts: ExtractedPackageArtifacts | null = null;
  let lastSavedTrack: MobileRecordedTrack | null = null;
  let isRecordingTrack = false;
  let activeNativeTrackId: string | null = null;
  let lastNativeGpxXml: string | null = null;
  let lastNativeGpxPath: string | null = null;
  let trackStatusPollTimer: number | null = null;
  let isSharingMyLocation = false;
  let lastCotCollection: CotSnapshotFeatureCollection = { type: 'FeatureCollection', features: [] };
  let lastKmlCount = 0;
  let isDropHotspotActive = false;
  let isDropMultipeerActive = false;
  let lastDropManifest: MissionManifestV1 | null = null;
  let lastDropChecklist: ReceiverLayerChecklist | null = null;
  let lastDropWifiQr = '';
  let lastDropFallbackUrl = '/drop';
  let activeDropWifiTuple: [string, string, string] | undefined;
  let activeDropManifestRoot = '';
  let activeDropShareUrl = '';
  let lastShareUri = '';
  let isMeshNodeRunning = false;
  let lastMeshEndpointId = '';
  let toastTimer: number | null = null;
  let loopbackBaseUrl = '';
  let registeredArchives: LoopbackArchiveSummary[] = [];
  let discoveredLanServers: DiscoveredLanServer[] = [];
  let discoveredRemotePacks: RemoteCatalogPack[] = [];
  let activeSeedBootstrap: SeedNetworkBootstrap | null = null;
  let pendingDownloadQueue: RemoteCatalogPack[] = [];
  let downloadQueueCancelled = false;
  let isDownloadRunning = false;
  let setupBannerDismissed = false;
  let isGpsEnabled = false;
  let gpsPollTimer: number | null = null;
  let gpsFocusPoint: [number, number] | null = null;
  let offroadRawPitch = 0;
  let offroadRawRoll = 0;
  let offroadZeroPitch = 0;
  let offroadZeroRoll = 0;
  let offroadOrientationListenerBound = false;
  let offroadPermissionRequested = false;
  const pendingConfirmTags = new Map<string, string>();

  const SEED_URL_STORAGE_KEY = 'nosignal_seed_bootstrap_url';
  const SEED_CHANNEL_STORAGE_KEY = 'nosignal_seed_channel';
  const SEED_PUBKEY_STORAGE_KEY = 'nosignal_seed_pubkey';
  const SEED_TOKEN_STORAGE_KEY = 'nosignal_seed_invite_token';
  // Pinned official NoSignalMaps Ed25519 bootstrap publisher key (matches DNS TXT `_nosignalmesh.nosignalmaps.com`).
  // Users running custom/self-hosted meshes can still override this in Settings (`#seed-pubkey`).
  const OFFICIAL_BOOTSTRAP_PUBKEY_HEX =
    '8ac279054ac5f08f94328fdd5aac058a05aff1a33f081aae2d594afff7561545';
  const SEED_CHANNEL_URLS: Record<string, string> = {
    prod: 'https://bootstrap.nosignalmaps.com/v1/bootstrap.json',
    beta: 'https://bootstrap.nosignalmaps.com/v1/beta.json',
  };

  const MAP_SERVER_STORAGE_KEY = 'nosignal_map_server_url';
  const DEFAULT_MAP_SERVER_URL = 'http://nosignalmesh.local:8093';

  const getMapServerUrl = (): string => {
    try {
      const saved = localStorage.getItem(MAP_SERVER_STORAGE_KEY);
      if (saved && saved.trim()) return saved.trim().replace(/\/+$/, '');
    } catch { /* ignore */ }
    return (
      mapsServerUrlInput?.value.trim() ||
      setupServerUrlInput?.value.trim() ||
      originUrlInput?.value.trim() ||
      DEFAULT_MAP_SERVER_URL
    ).replace(/\/+$/, '');
  };

  const formatLanServerError = (serverUrl: string, err: unknown): string => {
    const raw = err instanceof Error ? err.message : String(err ?? '');
    const low = raw.toLowerCase();
    if (low.includes('401') || low.includes('403') || low.includes('unauthorized') || low.includes('auth')) {
      return `${serverUrl} requires authentication (HTTP 401/403). Expose public /downloads/ or enter an unauthenticated LAN URL.`;
    }
    if (low.includes('refused') || low.includes('-1004') || low.includes('could not connect')) {
      return `${serverUrl} refused the connection. Verify the mesh node is running on that host/port.`;
    }
    if (low.includes('timed out') || low.includes('timeout') || low.includes('-1001')) {
      return `${serverUrl} timed out. Check Wi-Fi/VPN connectivity and firewall rules for this VLAN.`;
    }
    if (low.includes('404')) {
      return `${serverUrl} returned HTTP 404 (no map catalog or archive found at this path).`;
    }
    return raw ? `${serverUrl}: ${raw}` : `Map server unreachable (${serverUrl}). Check URL or Wi-Fi.`;
  };

  const setMapServerUrl = (raw: string) => {
    const clean = raw.trim().replace(/\/+$/, '') || DEFAULT_MAP_SERVER_URL;
    let prev = '';
    try { prev = (localStorage.getItem(MAP_SERVER_STORAGE_KEY) || '').trim().replace(/\/+$/, ''); } catch { /* ignore */ }
    try { localStorage.setItem(MAP_SERVER_STORAGE_KEY, clean); } catch { /* ignore */ }
    if (setupServerUrlInput && setupServerUrlInput.value !== clean) setupServerUrlInput.value = clean;
    if (mapsServerUrlInput && mapsServerUrlInput.value !== clean) mapsServerUrlInput.value = clean;
    if (originUrlInput && originUrlInput.value !== clean) originUrlInput.value = clean;
    originCatalog.setLanOrigin(clean);
    if (prev && prev !== clean) {
      discoveredRemotePacks = [];
    }
  };

  setMapServerUrl(getMapServerUrl());
  [setupServerUrlInput, originUrlInput].forEach((inp) => {
    inp?.addEventListener('change', () => setMapServerUrl(inp.value));
  });
  mapsServerUrlInput?.addEventListener('change', () => {
    const val = mapsServerUrlInput.value.trim();
    setMapServerUrl(val);
    if (/^https?:\/\//i.test(val)) {
      void loadMapsFromServer(val)
        .then((packs) => showToast(`Loaded ${packs.length} maps from ${val}`))
        .catch((err) => {
          const msg = formatLanServerError(val, err);
          if (mapsDownloadStatusEl) {
            mapsDownloadStatusEl.hidden = false;
            mapsDownloadStatusEl.textContent = msg;
          }
          showToast(msg, 3600);
        });
    }
  });
  mapsServerUrlInput?.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') {
      ev.preventDefault();
      btnMapsLoadCatalog?.click();
    }
  });
  btnSetupDismiss?.addEventListener('click', () => {
    setupBannerDismissed = true;
    if (setupBannerEl) setupBannerEl.hidden = true;
  });

  const showToast = (message: string, durationMs = 2800) => {
    if (!toastEl) return;
    toastEl.textContent = message;
    toastEl.classList.add('visible');
    if (toastTimer !== null) window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => toastEl.classList.remove('visible'), durationMs);
  };

  const formatSignedDeg = (deg: number): string => {
    const clamped = Math.max(-45, Math.min(45, Number.isFinite(deg) ? deg : 0));
    const rounded = Math.abs(clamped) < 0.05 ? 0 : clamped;
    return `${rounded >= 0 ? '+' : ''}${rounded.toFixed(1)}°`;
  };

  const renderOffroadTiltGauge = (pitchDeg: number, rollDeg: number) => {
    const p = Math.max(-45, Math.min(45, Number.isFinite(pitchDeg) ? pitchDeg : 0));
    const r = Math.max(-45, Math.min(45, Number.isFinite(rollDeg) ? rollDeg : 0));
    if (offroadTiltSvgEl) offroadTiltSvgEl.innerHTML = renderInclinometerSvg(p, r);
    if (offroadPitchValEl) offroadPitchValEl.textContent = formatSignedDeg(p);
    if (offroadRollValEl) offroadRollValEl.textContent = formatSignedDeg(r);
  };

  const setOffroadAttitude = (pitchDeg: number, rollDeg: number) => {
    offroadRawPitch = Number.isFinite(pitchDeg) ? pitchDeg : 0;
    offroadRawRoll = Number.isFinite(rollDeg) ? rollDeg : 0;
    renderOffroadTiltGauge(offroadRawPitch - offroadZeroPitch, offroadRawRoll - offroadZeroRoll);
  };

  const hasInclinometerProfile = (): boolean =>
    currentProfile === 'offroad' || Boolean(activeCustomUi?.profile.widgets.includes('inclinometer'));

  const syncOffroadTiltToggles = () => {
    if (visOffroadTiltChk) visOffroadTiltChk.checked = offroadTiltEnabled;
    if (chkMoreOffroadTilt) chkMoreOffroadTilt.checked = offroadTiltEnabled;
    if (offroadTiltLayerRow) offroadTiltLayerRow.hidden = !hasInclinometerProfile();
  };

  const bindOffroadOrientationListener = () => {
    if (offroadOrientationListenerBound || typeof window === 'undefined') return;
    offroadOrientationListenerBound = true;
    window.addEventListener('deviceorientation', (ev) => {
      if (!offroadTiltEnabled) return;
      if (typeof ev.beta !== 'number' && typeof ev.gamma !== 'number') return;
      const rawPitch = typeof ev.beta === 'number' ? ev.beta : offroadRawPitch;
      const rawRoll = typeof ev.gamma === 'number' ? ev.gamma : offroadRawRoll;
      offroadRawPitch = rawPitch;
      offroadRawRoll = rawRoll;
      if (hasInclinometerProfile() && offroadTiltHud && !offroadTiltHud.hidden) {
        renderOffroadTiltGauge(offroadRawPitch - offroadZeroPitch, offroadRawRoll - offroadZeroRoll);
      }
    });
  };

  const syncOffroadTiltHudVisibility = () => {
    syncOffroadTiltToggles();
    if (!offroadTiltHud) return;
    const layersOpen = Boolean(layersPanel && !layersPanel.hidden);
    const shouldShow =
      offroadTiltEnabled &&
      hasInclinometerProfile() &&
      !activeTab &&
      !layersOpen &&
      mapInteractionMode === 'none';
    offroadTiltHud.hidden = !shouldShow;
    document.body.classList.toggle('offroad-hud-visible', shouldShow);
    if (shouldShow) {
      renderOffroadTiltGauge(offroadRawPitch - offroadZeroPitch, offroadRawRoll - offroadZeroRoll);
      // Only auto-bind on platforms that don't require explicit permission prompt (never silent-prompt on launch).
      const doe = typeof DeviceOrientationEvent !== 'undefined'
        ? (DeviceOrientationEvent as unknown as { requestPermission?: () => Promise<'granted' | 'denied'> })
        : undefined;
      if (!doe || typeof doe.requestPermission !== 'function') {
        bindOffroadOrientationListener();
      }
    }
  };

  const setOffroadTiltEnabled = (enabled: boolean, opts?: { announce?: boolean }) => {
    offroadTiltEnabled = enabled;
    try {
      localStorage.setItem(OFFROAD_TILT_HUD_STORAGE_KEY, enabled ? '1' : '0');
    } catch { /* ignore */ }
    syncOffroadTiltToggles();
    syncOffroadTiltHudVisibility();
    if (opts?.announce) {
      if (!enabled) {
        showToast('Tilt gauge hidden — re-enable in Layers or More');
      } else {
        showToast(hasInclinometerProfile() ? 'Tilt gauge shown' : 'Tilt gauge enabled for Off-Road');
      }
    }
  };

  btnOffroadTiltHide?.addEventListener('click', () => {
    setOffroadTiltEnabled(false, { announce: true });
  });

  visOffroadTiltChk?.addEventListener('change', () => {
    setOffroadTiltEnabled(Boolean(visOffroadTiltChk.checked), { announce: true });
  });

  chkMoreOffroadTilt?.addEventListener('change', () => {
    setOffroadTiltEnabled(Boolean(chkMoreOffroadTilt.checked), { announce: true });
  });

  btnOffroadZero?.addEventListener('click', async () => {
    const doe = typeof DeviceOrientationEvent !== 'undefined'
      ? (DeviceOrientationEvent as unknown as { requestPermission?: () => Promise<'granted' | 'denied'> })
      : undefined;
    let denied = false;
    if (!offroadOrientationListenerBound && !offroadPermissionRequested && doe && typeof doe.requestPermission === 'function') {
      offroadPermissionRequested = true;
      try {
        const perm = await doe.requestPermission();
        if (perm === 'granted') {
          bindOffroadOrientationListener();
        } else {
          denied = true;
        }
      } catch {
        // Fallback cleanly to manual/zero calibration when iOS denies or Simulator lacks motion sensors
      }
    }
    offroadZeroPitch = offroadRawPitch;
    offroadZeroRoll = offroadRawRoll;
    renderOffroadTiltGauge(0, 0);
  syncOffroadTiltToggles();
    showToast(denied ? 'Tilt gauge zeroed (manual)' : 'Tilt gauge zeroed');
  });

  renderOffroadTiltGauge(0, 0);
  syncOffroadTiltToggles();

  let pendingRequiresUnmetered = false;
  let layerStoreCtrl: LayerStoreController | null = null;
  let fieldNotesCtrl: FieldNotesController | null = null;
  let activeStoreLayerIds = new Set<StoreLayerId>();
  let rawDiscoveredPacks: RemoteCatalogPack[] = [];
  let catalogFilterCategory: CatalogFilterCategoryId = 'all';
  let catalogSearchQuery = '';
  let catalogVisibleLimit = DEFAULT_CATALOG_PAGE_SIZE;

  const closeFloatingOverlays = (except?: 'tactical' | 'fieldnotes' | 'drive') => {
    if (except !== 'tactical') {
      const tac = picker.getTacticalTools();
      if (tac?.isOpen()) tac.close();
    }
    if (except !== 'fieldnotes') {
      if (fieldNotesCtrl?.isOpen()) fieldNotesCtrl.close();
    }
    if (except !== 'drive') {
      const drv = picker.getDriveNav();
      if (drv?.isOpen()) drv.close();
    }
  };

  const setLayersPanelOpen = (open: boolean) => {
    if (!layersPanel) return;
    if (open) {
      if (activeTab) openSheet(null);
      closeFloatingOverlays();
      if (profileDropdownMenu && !profileDropdownMenu.hidden) {
        profileDropdownMenu.hidden = true;
        btnProfilePill?.setAttribute('aria-expanded', 'false');
      }
      if (gazResultsEl) gazResultsEl.hidden = true;
    }
    layersPanel.hidden = !open;
    document.body.classList.toggle('layers-open', open);
    document.body.classList.toggle('layers-advanced', open && layersUiMode === 'advanced');
    btnMapLayers?.classList.toggle('active', open);
    btnMapLayers?.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (open) {
      syncLayersPanelControls();
      renderLayersPacksList();
    }
    syncOffroadTiltHudVisibility();
  };

  // Collapsible Bottom Sheet controller (CLOSED by default on launch)
  const openSheet = (tab: SheetTab | null) => {
    if (tab) {
      setLayersPanelOpen(false);
      closeFloatingOverlays();
    }
    activeTab = tab;
    dockTabs.forEach((btn) => btn.classList.toggle('active', btn.dataset.tab === tab));
    (['maps', 'share', 'team', 'more'] as SheetTab[]).forEach((name) => {
      const el = document.getElementById(`sheet-${name}`);
      if (el) el.hidden = name !== tab;
    });
    document.body.classList.toggle('sheet-open', Boolean(tab));
    if (!bottomSheet) {
      syncOffroadTiltHudVisibility();
      return;
    }
    bottomSheet.classList.toggle('open', Boolean(tab));
    if (!tab) {
      bottomSheet.hidden = true;
      syncOffroadTiltHudVisibility();
      return;
    }
    if (sheetTitle) {
      sheetTitle.textContent =
        tab === 'maps' ? 'Offline Maps' : tab === 'share' ? 'Share & Join' : tab === 'team' ? 'Team & Convoy' : 'More & Settings';
    }
    bottomSheet.hidden = false;
    if (tab === 'share') {
      if (paceTunerBar) paceTunerBar.hidden = true;
      if (polygonTunerBar) polygonTunerBar.hidden = true;
      document.body.classList.remove('tuner-open');
      mapInteractionMode = 'none';
      updateShareAreaBadge();
      void renderShareQrCode();
      void refreshDropTransportBanner();
    } else if (tab) {
      if (paceTunerBar) paceTunerBar.hidden = true;
      if (polygonTunerBar) polygonTunerBar.hidden = true;
      document.body.classList.remove('tuner-open');
      mapInteractionMode = 'none';
      if (tab === 'maps') {
        layerStoreCtrl?.notifyMapOrAreaChanged();
        void layerStoreCtrl?.refreshDeviceTelemetry();
      }
    }
    syncOffroadTiltHudVisibility();
  };

  dockTabs.forEach((btn) => {
    btn.addEventListener('click', () => {
      const target = btn.dataset.tab as SheetTab;
      openSheet(activeTab === target ? null : target);
    });
  });
  btnSheetClose?.addEventListener('click', () => openSheet(null));

  // Display / Activity Profile state (Night / Red-Light OLED is strictly independent of profile)
  const syncCustomAccentVars = () => {
    if (isOledMode || !activeCustomUi) {
      document.body.style.removeProperty('--accent');
      document.body.style.removeProperty('--accent-bg');
      document.body.style.removeProperty('--accent-text');
      if (profilePillDot) {
        profilePillDot.style.background = isOledMode ? '#ff453a' : PROFILE_ACCENTS[currentProfile].accent;
      }
      return;
    }
    const accent = activeCustomUi.profile.tokens.accent;
    document.body.style.setProperty('--accent', accent);
    document.body.style.setProperty('--accent-bg', activeCustomUi.profile.tokens.bgElevated);
    document.body.style.setProperty('--accent-text', activeCustomUi.profile.tokens.textPrimary);
    if (profilePillDot) {
      profilePillDot.style.background = accent;
    }
  };

  const applyDisplayModes = () => {
    document.body.classList.toggle('theme-oled', isOledMode);
    document.body.classList.toggle('mode-gloved', isGlovedMode);
    document.body.dataset.theme = isOledMode ? 'red-light' : 'day';
    document.body.dataset.oledMode = isOledMode ? 'true' : 'false';
    btnOledToggle?.classList.toggle('active', isOledMode);
    if (chkOledMode) chkOledMode.checked = isOledMode;
    if (chkGlovedMode) chkGlovedMode.checked = isGlovedMode;
    syncCustomAccentVars();
    picker.setOledThemeForRelief(isOledMode);
    try { localStorage.setItem(OLED_MODE_STORAGE_KEY, isOledMode ? '1' : '0'); } catch { /* ignore */ }
    syncMarinePresetVisibility();
    syncLayersPanelMode();
  };

  const setProfileDropdownOpen = (open: boolean) => {
    if (!profileDropdownMenu || !btnProfilePill) return;
    if (open && gazResultsEl) gazResultsEl.hidden = true;
    profileDropdownMenu.hidden = !open;
    btnProfilePill.setAttribute('aria-expanded', open ? 'true' : 'false');
  };

  const syncProfileDropdownSelection = () => {
    const activeId = activeCustomUi?.id ?? currentProfile;
    document.querySelectorAll<HTMLButtonElement>('[data-profile-select]').forEach((btn) => {
      const match = btn.dataset.profileSelect === activeId;
      btn.classList.toggle('active', match);
      btn.setAttribute('aria-checked', match ? 'true' : 'false');
    });
    document.querySelectorAll<HTMLButtonElement>('[data-profile]').forEach((btn) => {
      btn.classList.toggle('primary', !activeCustomUi && btn.dataset.profile === currentProfile);
    });
  };

  const setCustomUiStatus = (msg: string, isError = false) => {
    if (!customUiStatusEl) return;
    customUiStatusEl.textContent = msg;
    customUiStatusEl.style.color = isError ? '#f87171' : 'var(--muted)';
  };

  const showCustomUiQr = (profile: InstalledCustomUi['profile'], sourceRef?: string) => {
    if (!customUiQrBox || !customUiQrSvg || !customUiQrUri) return;
    const compactUri = encodeCompactCustomUiQr(profile);
    const useSrcPointer = Boolean(sourceRef && !sourceRef.includes('QR share') && compactUri.length > 480);
    const uri = useSrcPointer ? encodeSourceCustomUiQr(sourceRef!) : compactUri;
    customUiQrUri.value = uri;
    try {
      customUiQrSvg.innerHTML = encodeQrSvg(uri, 184);
      if (customUiQrCaption) {
        customUiQrCaption.textContent = `${profile.name} v${profile.version} · ${uri.length} B offline QR`;
      }
    } catch {
      customUiQrSvg.innerHTML = '';
      if (customUiQrCaption) {
        customUiQrCaption.textContent = `URI ready (${uri.length} B) — copy link or export .json to share.`;
      }
    }
    customUiQrBox.hidden = false;
  };

  const renderCustomUiLists = () => {
    const installed = customUiStore.listInstalled();
    const installedIds = new Set(installed.map((u) => u.id));

    // Dropdown custom UI section
    if (profileDdCustomWrap && profileDdCustomList) {
      profileDdCustomWrap.hidden = installed.length === 0;
      profileDdCustomList.innerHTML = '';
      for (const item of installed) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'profile-dd-item';
        btn.setAttribute('role', 'menuitemradio');
        btn.dataset.profileSelect = item.id;
        const isActive = activeCustomUi?.id === item.id;
        btn.classList.toggle('active', isActive);
        btn.setAttribute('aria-checked', isActive ? 'true' : 'false');
        const subText = item.profile.description
          ? item.profile.description.slice(0, 44)
          : `${item.profile.baseProfile ?? 'hiking'} · v${item.profile.version}`;
        btn.innerHTML =
          `<span class="profile-dd-item-dot" style="background:${escapeHtml(item.profile.tokens.accent)};"></span>` +
          `<span class="profile-dd-item-body">` +
          `<span class="profile-dd-item-name">${escapeHtml(item.profile.name)}</span>` +
          `<span class="profile-dd-item-sub">${escapeHtml(subText)}</span>` +
          `</span>` +
          `<span class="profile-dd-check" aria-hidden="true">✓</span>`;
        btn.addEventListener('click', () => {
          applyProfile(item.id);
          setProfileDropdownOpen(false);
        });
        profileDdCustomList.appendChild(btn);
      }
    }

    // Installed list in More tab
    if (customUiInstalledWrap && customUiInstalledList) {
      customUiInstalledWrap.hidden = installed.length === 0;
      customUiInstalledList.innerHTML = '';
      for (const item of installed) {
        const li = document.createElement('li');
        li.className = 'custom-ui-item-card';
        const isActive = activeCustomUi?.id === item.id;
        const head = document.createElement('div');
        head.style.cssText = 'display:flex;align-items:center;gap:8px;justify-content:space-between;';
        head.innerHTML =
          `<div style="display:flex;align-items:center;gap:8px;min-width:0;">` +
          `<span class="profile-dd-item-dot" style="background:${escapeHtml(item.profile.tokens.accent)};"></span>` +
          `<div style="min-width:0;"><strong>${escapeHtml(item.profile.name)}</strong> ` +
          `<span class="custom-ui-tag">v${escapeHtml(item.profile.version)}</span>` +
          `<div class="meta">${escapeHtml(item.sourceRef ? `${item.sourceKind}: ${item.sourceRef}` : item.sourceKind)}</div></div></div>`;
        li.appendChild(head);

        const actions = document.createElement('div');
        actions.className = 'row';
        const btnUse = document.createElement('button');
        btnUse.type = 'button';
        btnUse.className = isActive ? 'btn primary' : 'btn';
        btnUse.textContent = isActive ? 'Active' : 'Use';
        btnUse.style.flex = '1';
        btnUse.addEventListener('click', () => applyProfile(item.id));

        const btnQr = document.createElement('button');
        btnQr.type = 'button';
        btnQr.className = 'btn';
        btnQr.textContent = 'QR';
        btnQr.addEventListener('click', () => showCustomUiQr(item.profile, item.sourceRef));

        const btnRm = document.createElement('button');
        btnRm.type = 'button';
        btnRm.className = 'btn';
        btnRm.textContent = 'Remove';
        btnRm.addEventListener('click', () => {
          customUiStore.removeById(item.id);
          if (activeCustomUi?.id === item.id) {
            applyProfile('hiking', false);
          }
          renderCustomUiLists();
          setCustomUiStatus(`Removed ${item.profile.name}.`);
          showToast(`Removed ${item.profile.name}`);
        });

        actions.append(btnUse, btnQr, btnRm);
        li.appendChild(actions);
        customUiInstalledList.appendChild(li);
      }
    }

    // Community directory list
    if (customUiDirectoryList) {
      customUiDirectoryList.innerHTML = '';
      for (const entry of customUiStore.getDirectoryEntries()) {
        const li = document.createElement('li');
        li.className = 'custom-ui-item-card';
        const isInstalled = installedIds.has(entry.id);
        const isActive = activeCustomUi?.id === entry.id;
        const tagsHtml = entry.tags.map((t) => `<span class="custom-ui-tag">${escapeHtml(t)}</span>`).join(' ');
        li.innerHTML =
          `<div style="display:flex;align-items:flex-start;justify-content:space-between;gap:8px;">` +
          `<div style="display:flex;align-items:flex-start;gap:8px;min-width:0;">` +
          `<span class="profile-dd-item-dot" style="background:${escapeHtml(entry.profile.tokens.accent)};margin-top:5px;"></span>` +
          `<div style="min-width:0;"><strong>${escapeHtml(entry.name)}</strong> ` +
          `<span class="meta">v${escapeHtml(entry.version)} · ${escapeHtml(entry.author)}</span>` +
          `<div class="meta" style="margin-top:2px;">${escapeHtml(entry.description)}</div>` +
          `<div style="margin-top:4px;display:flex;gap:4px;flex-wrap:wrap;">${tagsHtml}</div></div></div></div>`;

        const actions = document.createElement('div');
        actions.className = 'row';
        const btnInstall = document.createElement('button');
        btnInstall.type = 'button';
        btnInstall.className = isActive ? 'btn primary' : isInstalled ? 'btn' : 'btn primary';
        btnInstall.style.flex = '1';
        btnInstall.textContent = isActive ? 'Active' : isInstalled ? 'Use' : 'Install';
        btnInstall.addEventListener('click', () => {
          if (!isInstalled) {
            const res = customUiStore.installProfile(entry.profile, {
              sourceKind: 'directory',
              sourceRef: entry.repoRef ?? 'Community Directory',
            });
            if (!res.ok) {
              setCustomUiStatus(res.errors.join(' · '), true);
              return;
            }
            setCustomUiStatus(`Installed ${entry.name}${res.warnings.length ? ` (${res.warnings[0]})` : ''}`);
          }
          applyProfile(entry.id);
          renderCustomUiLists();
        });

        const btnDirQr = document.createElement('button');
        btnDirQr.type = 'button';
        btnDirQr.className = 'btn';
        btnDirQr.textContent = 'QR';
        btnDirQr.addEventListener('click', () => showCustomUiQr(entry.profile, entry.repoRef));

        actions.append(btnInstall, btnDirQr);
        li.appendChild(actions);
        customUiDirectoryList.appendChild(li);
      }
    }

    syncProfileDropdownSelection();
  };

  const applyProfile = (profileId: string, announce = true) => {
    let baseId: ActivityProfileId = 'hiking';
    let customEntry: InstalledCustomUi | null = null;
    if (profileId in ACTIVITY_PROFILES) {
      baseId = profileId as ActivityProfileId;
    } else {
      const found = customUiStore.getById(profileId);
      if (found) {
        customEntry = found;
        baseId = found.profile.baseProfile ?? 'hiking';
      } else {
        baseId = 'hiking';
      }
    }

    const spec = ACTIVITY_PROFILES[baseId];
    activeCustomUi = customEntry;
    currentProfile = baseId;
    PROFILE_ORDER.forEach((p) => document.body.classList.remove(`profile-${p}`));
    document.body.classList.add(`profile-${baseId}`);

    const displayLabel = customEntry ? customEntry.profile.name : spec.label;
    if (profilePillLabel) profilePillLabel.textContent = displayLabel;

    if (!glovedUserOverride) {
      isGlovedMode = nativeBridge.platform === 'android'
        ? true
        : customEntry
          ? customEntry.profile.touch.glovedMode
          : spec.gloved;
    }
    applyDisplayModes();
    syncProfileDropdownSelection();

    const effectiveLayers = {
      ...spec.layers,
      ...(customEntry?.profile.layers ?? {}),
    };

    const layerMap: Array<[string, boolean, ArchiveProjectKind | null]> = [
      ['layer-terrain', effectiveLayers.terrain, 'terrain'],
      ['layer-trails', effectiveLayers.trails, 'trails'],
      ['layer-imagery', effectiveLayers.imagery, 'imagery'],
      ['layer-marine', effectiveLayers.marine, 'marinezim'],
      ['layer-ham', effectiveLayers.ham, null],
      ['layer-streetzim', effectiveLayers.streetzim, 'streetzim'],
    ];
    for (const [elId, checked, kind] of layerMap) {
      const el = document.getElementById(elId) as HTMLInputElement | null;
      if (el) el.checked = checked;
      if (kind) picker.toggleLayer(kind, checked);
    }
    if (customEntry?.profile.defaults?.landMode) {
      picker.setLayerVisibility({ reliefMode: customEntry.profile.defaults.landMode });
    }
    if (customEntry?.profile.marinePreset) {
      picker.setMarinePreset(normalizeMarinePresetId(customEntry.profile.marinePreset));
    }
    if (layerMarineUhdWrap) {
      layerMarineUhdWrap.hidden = !effectiveLayers.marine;
    }
    try { localStorage.setItem(ACTIVE_PROFILE_STORAGE_KEY, customEntry ? customEntry.id : baseId); } catch { /* ignore */ }
    updateSizeEstimate();
    if (activeTab === 'share') void renderShareQrCode();
    syncOffroadTiltHudVisibility();
    syncMarinePresetVisibility();
    syncLayersPanelMode();
    const driveHandle = picker.getDriveNav();
    if (driveHandle) {
      if (baseId === 'drive' && !customEntry) {
        driveHandle.open();
      } else if (driveHandle.isOpen()) {
        driveHandle.close();
      }
    }
    if (announce) {
      const glovedNote = customEntry
        ? (customEntry.profile.touch.glovedMode ? ' · 56px targets' : '')
        : (spec.gloved ? ' · 56px targets' : '');
      showToast(`${displayLabel} profile active${glovedNote}`);
    }
  };

  btnProfilePill?.addEventListener('click', (ev) => {
    ev.stopPropagation();
    const isOpen = Boolean(profileDropdownMenu && !profileDropdownMenu.hidden);
    setProfileDropdownOpen(!isOpen);
  });
  document.querySelectorAll<HTMLButtonElement>('[data-profile-select]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const id = btn.dataset.profileSelect;
      if (id) applyProfile(id);
      setProfileDropdownOpen(false);
    });
  });
  btnProfileOpenCustomUis?.addEventListener('click', () => {
    setProfileDropdownOpen(false);
    openSheet('more');
    if (panelCustomUis instanceof HTMLDetailsElement) panelCustomUis.open = true;
    panelCustomUis?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  });
  document.addEventListener('click', (ev) => {
    if (!profileDropdownMenu || profileDropdownMenu.hidden) return;
    const target = ev.target as Node | null;
    if (!target) return;
    if (profileDropdownMenu.contains(target) || btnProfilePill?.contains(target)) return;
    setProfileDropdownOpen(false);
  });
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && profileDropdownMenu && !profileDropdownMenu.hidden) {
      setProfileDropdownOpen(false);
      btnProfilePill?.focus();
    }
  });
  document.querySelectorAll<HTMLButtonElement>('[data-profile]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const id = btn.dataset.profile as ActivityProfileId;
      if (ACTIVITY_PROFILES[id]) applyProfile(id);
    });
  });

  // Custom UIs Installer, File Import, QR Share & Community Directory
  btnCustomUiInstall?.addEventListener('click', async () => {
    const raw = customUiSourceInput?.value.trim() ?? '';
    if (!raw) {
      setCustomUiStatus('Enter a GitHub repo (owner/repo), HTTPS URL, JSON, or nosignalmaps://ui link.', true);
      return;
    }
    const isLocalPayload =
      raw.startsWith('{') ||
      (/^(?:nosignalmaps|terrazim):\/\/ui\?/i.test(raw) && !/[?&]src=/i.test(raw));
    if (!isLocalPayload && isStrictOfflineAirGap()) {
      setCustomUiStatus('Strict Air-Gap active · Enable Allow Online Features in More to fetch remote UIs, or paste JSON / nosignalmaps://ui.', true);
      return;
    }
    setCustomUiStatus('Validating & installing Custom UI…');
    if (btnCustomUiInstall) btnCustomUiInstall.disabled = true;
    try {
      const res = await customUiStore.installFromInput(raw);
      if (!res.ok) {
        setCustomUiStatus(res.errors.join(' · '), true);
        return;
      }
      if (customUiSourceInput) customUiSourceInput.value = '';
      applyProfile(res.installed.id);
      renderCustomUiLists();
      const warnSuffix = res.warnings.length > 0 ? ` · Note: ${res.warnings[0]}` : '';
      setCustomUiStatus(`Installed "${res.installed.profile.name}" v${res.installed.profile.version}${warnSuffix}`);
    } finally {
      if (btnCustomUiInstall) btnCustomUiInstall.disabled = false;
    }
  });

  btnCustomUiImportFile?.addEventListener('click', () => {
    inputCustomUiFile?.click();
  });
  inputCustomUiFile?.addEventListener('change', async () => {
    const file = inputCustomUiFile.files?.[0];
    if (!file) return;
    try {
      const text = await file.text();
      const res = await customUiStore.installFromInput(text);
      if (!res.ok) {
        setCustomUiStatus(res.errors.join(' · '), true);
        return;
      }
      applyProfile(res.installed.id);
      renderCustomUiLists();
      setCustomUiStatus(`Imported "${res.installed.profile.name}" from ${file.name}`);
    } finally {
      inputCustomUiFile.value = '';
    }
  });

  btnCustomUiShareActive?.addEventListener('click', () => {
    const templateBase = currentProfile === 'drive' ? 'offroad' : currentProfile;
    const profileToShare = activeCustomUi?.profile ?? (() => {
      const parsed = JSON.parse(buildStarterTemplateJson(templateBase)) as InstalledCustomUi['profile'];
      return parsed;
    })();
    showCustomUiQr(profileToShare, activeCustomUi?.sourceRef);
    setCustomUiStatus(`QR code ready for "${profileToShare.name}"`);
  });

  btnCustomUiExportTemplate?.addEventListener('click', () => {
    const templateBase = currentProfile === 'drive' ? 'offroad' : currentProfile;
    const json = activeCustomUi ? exportProfileJson(activeCustomUi.profile) : buildStarterTemplateJson(templateBase);
    const filename = activeCustomUi ? `${activeCustomUi.id}.nosignal-ui.json` : `nosignal-ui-${currentProfile}-starter.json`;
    const blob = new Blob([json], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
    setCustomUiStatus(`Exported ${filename} — push it to your GitHub repo as nosignal-ui.json to share.`);
    showToast(`Exported ${filename}`);
  });

  btnCustomUiQrCopy?.addEventListener('click', async () => {
    if (!customUiQrUri?.value) return;
    try {
      await navigator.clipboard.writeText(customUiQrUri.value);
      showToast('Custom UI link copied');
    } catch {
      customUiQrUri.select();
      showToast('Select and copy link');
    }
  });
  btnCustomUiQrClose?.addEventListener('click', () => {
    if (customUiQrBox) customUiQrBox.hidden = true;
  });

  btnCustomUiDirRefresh?.addEventListener('click', async () => {
    if (isStrictOfflineAirGap()) {
      setCustomUiStatus('Strict Air-Gap active · Enable Allow Online Features in More to sync the Community Directory.', true);
      return;
    }
    const url = customUiDirectoryUrlInput?.value.trim() || DEFAULT_COMMUNITY_DIRECTORY_URL;
    setCustomUiStatus('Refreshing Community UI Directory…');
    const res = await customUiStore.refreshDirectory(url);
    renderCustomUiLists();
    setCustomUiStatus(
      res.ok ? `Directory synced (${res.count} UIs available).` : (res.error ?? 'Showing built-in community UIs.'),
      !res.ok,
    );
  });

  btnOledToggle?.addEventListener('click', () => {
    isOledMode = !isOledMode;
    applyDisplayModes();
    showToast(isOledMode ? 'Red-Light OLED night mode on' : 'Standard dark mode on');
  });
  chkOledMode?.addEventListener('change', () => {
    isOledMode = chkOledMode.checked;
    applyDisplayModes();
  });
  chkGlovedMode?.addEventListener('change', () => {
    glovedUserOverride = true;
    isGlovedMode = chkGlovedMode.checked;
    applyDisplayModes();
  });
  if (chkAllowOnlineMode) {
    chkAllowOnlineMode.checked = isOnlineOptInEnabled();
    chkAllowOnlineMode.addEventListener('change', () => {
      const enabled = chkAllowOnlineMode.checked;
      setOnlineOptInEnabled(enabled);
      if (!enabled && picker.getBasemapMode() === 'online') {
        void picker.setBasemapMode('offline');
      }
      if (nativeBridge.isNative) {
        const targetRelay: MeshRelayMode = enabled ? 'default' : 'disabled';
        if (meshRelaySelect) {
          meshRelaySelect.value = enabled ? 'public_relay' : 'disabled';
        }
        void nativeBridge.startMeshNode(targetRelay)
          .then((status) => renderMeshStatus(status))
          .catch(() => { /* keep local fallback if mesh unavailable */ });
      }
      syncLayersBasemapButtons();
      syncLayersPanelMode();
      showToast(
        enabled
          ? 'Online opt-in enabled · Internet Mesh & external sync unlocked'
          : 'Strict Offline Air-Gap active · LAN-Only mesh & zero external requests',
      );
    });
  }

  // Boot local loopback server BEFORE creating MapLibre so we can pick the sharpest real basemap on frame 1
  if (nativeBridge.isNative) {
    try {
      const status = await nativeBridge.startLoopbackServer(0);
      loopbackBaseUrl = status.loopbackBaseUrl;
      picker.setLoopbackBaseUrl(loopbackBaseUrl);
      registeredArchives = Array.isArray(status.archives) && status.archives.length > 0
        ? status.archives
        : await nativeBridge.getRegisteredArchives();
      for (const arch of registeredArchives) {
        picker.mountLoopbackArchive(loopbackBaseUrl, arch);
      }
    } catch {
      // Keep graceful offline fallback
    }
  }

  const initialWorldZim = picker.getOfflineWorldBasemap();
  const initialUseOnline = !isStrictOfflineAirGap();
  const initialStyle = initialUseOnline
    ? OPENFREEMAP_LIBERTY_STYLE_URL
    : initialWorldZim && loopbackBaseUrl
      ? buildLoopbackBasemapStyle(loopbackBaseUrl, initialWorldZim)
      : buildOfflinePickerStyle();

  // Base map initialization (edge-to-edge full screen)
  if (mapEl) {
    if (!initialWorldZim && !initialUseOnline) {
      ensureOfflinePmtilesProtocol();
    }
    maplibregl.setWorkerUrl(new URL('./assets/maplibre-gl-worker.mjs', window.location.href).href);
    map = new maplibregl.Map({
      container: mapEl,
      style: initialStyle,
      center: [-113.0263, 37.2982],
      zoom: initialUseOnline ? 5.5 : 3.2,
      maxPitch: 85,
      touchPitch: true,
      attributionControl: { compact: true },
    });
    if (initialUseOnline) {
      document.body.classList.add('basemap-online');
      document.body.classList.remove('basemap-offline');
      void picker.setBasemapMode('online');
    } else {
      document.body.classList.add('basemap-offline');
      document.body.classList.remove('basemap-online');
    }
    picker.attachMap(map);
    picker.setDriveRequestPacksHandler((hint) => {
      picker.getDriveNav()?.close();
      openSheet('maps');
      layerStoreCtrl?.openStoreModal(hint || 'Addresses');
    });
    const driveGeocoder = picker.getDriveNav()?.getController().geocoder;
    if (driveGeocoder) {
      driveGeocoder.addExternalSearcher(createGazetteerSearcher((q, lim) => gazetteer.search(q, lim)));
      const remoteAddrSearcher = new RemoteZimAddressSearcher({
        isOnlineAndAllowed: () =>
          (typeof navigator === 'undefined' ? true : navigator.onLine !== false) && !isStrictOfflineAirGap(),
        getMountedAddressStates: () => {
          const states = new Set<string>();
          for (const arch of picker.getMountedAddressesArchives()) {
            const m = /(?:addresses_us|us)[_-]([a-z]{2})\b/i.exec(
              `${arch.filename ?? ''} ${arch.archiveId} ${arch.region ?? ''}`,
            );
            if (m) states.add(m[1].toUpperCase());
          }
          return states;
        },
        resolveStatePackUrl: (stateAbbr: string) => {
          const target = `nosignal_addresses_us_${stateAbbr.toLowerCase()}_`;
          for (const pack of discoveredRemotePacks) {
            const fname = String(pack.filename ?? '').toLowerCase();
            if (!fname.includes(target)) continue;
            const cands = buildPublicHttpMirrorCandidates(pack, activeSeedBootstrap?.httpMirrors ?? []);
            if (cands.length > 0 && cands[0].url) return cands[0].url;
            if (pack.url && /^https?:\/\//i.test(pack.url)) return pack.url;
          }
          return defaultRemoteAddressZimUrl(stateAbbr);
        },
        getBiasState: () => {
          if (!map) return null;
          const c = map.getCenter();
          return gazetteer.findNearestStateForCoord(c.lng, c.lat);
        },
      });
      driveGeocoder.addExternalSearcher((q, lim) => remoteAddrSearcher.search(q, lim));
    }
    map.on('pitchend', () => {
      if (!map || map.isMoving()) return;
      const actual = Math.round(Math.max(0, Math.min(82, map.getPitch())));
      desiredPitchDeg = actual;
      if (actual > 0) lastNonZeroPitchDeg = actual;
      syncPitchControls(actual);
    });

    map.on('click', (e) => {
      if (layersPanel && !layersPanel.hidden) {
        setLayersPanelOpen(false);
      }
      if (picker.wasRecentlyDraggingMarker()) return;
      if (mapInteractionMode === 'polygon') {
        if (polygonSubMode !== 'tap') return;
        pushPolygonHistory();
        polygonVertices.push([e.lngLat.lng, e.lngLat.lat]);
        picker.setDraftPolygonVertices(polygonVertices);
        updateAreaSummary();
        return;
      }
      if (mapInteractionMode === 'bullseye') {
        picker.moveBullseyePin(e.lngLat.lng, e.lngLat.lat);
        updateAreaSummary();
        showToast(`Moved PACE center to ${e.lngLat.lat.toFixed(3)}, ${e.lngLat.lng.toFixed(3)}`);
      }
    });

    picker.setOnBullseyeDrag(() => {
      updateAreaSummary();
    });
    picker.setOnPolygonChange((verts, opts) => {
      if (opts?.pushHistory) {
        polygonHistory.push(polygonVertices.map(([lo, la]) => [lo, la]));
        if (polygonHistory.length > 30) polygonHistory.shift();
      }
      polygonVertices = verts;
      updateAreaSummary();
    });

    map.on('click', 'companion-cot-points', (e) => {
      const feat = e.features?.[0];
      if (!feat || feat.geometry.type !== 'Point' || !map) return;
      const p = feat.properties ?? {};
      new maplibregl.Popup({ closeButton: true })
        .setLngLat(feat.geometry.coordinates as [number, number])
        .setHTML(
          `<strong>${escapeHtml(String(p.callsign ?? 'Teammate'))}</strong><br>` +
            `<span style="color:${escapeHtml(String(p.color ?? '#38bdf8'))}">${escapeHtml(String(p.role ?? p.affiliation ?? 'TEAM').toUpperCase())}</span>` +
            `${p.transport ? `<br><small>${escapeHtml(String(p.transport))}</small>` : ''}` +
            `${p.remarks ? `<br><small>${escapeHtml(String(p.remarks))}</small>` : ''}`,
        )
        .addTo(map);
    });
  }

  const updateOverlaySummary = () => {
    if (overlaySummaryEl) {
      overlaySummaryEl.textContent = `${lastCotCollection.features.length} active · Overlays: ${lastKmlCount}`;
    }
  };

  const renderTeamRoster = () => {
    if (!teamRosterListEl) return;
    const features = lastCotCollection.features;
    if (features.length === 0) {
      teamRosterListEl.innerHTML =
        '<li style="justify-content:center;color:var(--muted);">No teammates yet. Tap Load Demo Convoy or import a CoT/KML file.</li>';
      return;
    }
    const center = map?.getCenter() ?? { lng: -113.0263, lat: 37.2982 };
    teamRosterListEl.innerHTML = features
      .map((f, idx) => {
        const p = f.properties as unknown as Record<string, unknown>;
        const [lon, lat] = f.geometry.coordinates;
        const distMi = haversineMiles(center.lat, center.lng, lat, lon);
        const brg = Math.round(bearingDeg(center.lat, center.lng, lat, lon));
        const role = String(p.groupName ?? p.affiliation ?? 'Team');
        const transport = String(p.groupRole ?? 'NoSignalMesh');
        const callsign = String(p.callsign ?? `UNIT-${idx + 1}`);
        return (
          `<li>` +
          `<div style="min-width:0;"><strong>${escapeHtml(callsign)}</strong> <small style="color:var(--accent);">[${escapeHtml(role)}]</small><br>` +
          `<span class="meta telemetry-num">${distMi.toFixed(1)} mi · ${brg}° · ${escapeHtml(transport)} · just now</span></div>` +
          `<button type="button" class="btn" data-team-idx="${idx}" style="min-height:36px;">View</button>` +
          `</li>`
        );
      })
      .join('');
    teamRosterListEl.querySelectorAll<HTMLButtonElement>('[data-team-idx]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const f = features[Number(btn.dataset.teamIdx)];
        if (f && map) {
          map.flyTo({ center: f.geometry.coordinates as [number, number], zoom: 11.5 });
          openSheet(null);
        }
      });
    });
  };

  const renderCotSnapshot = (fc: CotSnapshotFeatureCollection) => {
    lastCotCollection = fc;
    updateOverlaySummary();
    const src = map?.getSource('companion-cot') as maplibregl.GeoJSONSource | undefined;
    src?.setData(fc as unknown as GeoJSON.FeatureCollection);
    picker.setCotMarkers(
      fc.features.map((f) => {
        const p = f.properties as unknown as Record<string, unknown>;
        return {
          callsign: String(p.callsign ?? 'TEAM'),
          lon: f.geometry.coordinates[0],
          lat: f.geometry.coordinates[1],
          color: String(p.color ?? '#38bdf8'),
          role: String(p.groupName ?? p.affiliation ?? 'Team'),
          transport: p.groupRole ? String(p.groupRole) : undefined,
          remarks: p.remarks ? String(p.remarks) : undefined,
        };
      }),
    );
    renderTeamRoster();
  };

  const renderKmlOverlay = (fc: SimpleKmlFeatureCollection) => {
    lastKmlCount = fc.features.length;
    updateOverlaySummary();
    const src = map?.getSource('companion-kml') as maplibregl.GeoJSONSource | undefined;
    src?.setData(fc as unknown as GeoJSON.FeatureCollection);
  };

  const saveLayerVisPrefs = () => {
    try {
      localStorage.setItem(LAYER_VIS_STORAGE_KEY, JSON.stringify(picker.getLayerVisibilityState()));
    } catch { /* ignore */ }
  };

  const syncHasTerrainClass = () => {
    const hasTerrain = picker.getLayerVisibilityState().terrain && picker.hasTerrainArchive();
    document.body.classList.toggle('has-terrain', hasTerrain);
  };

  const syncLayersBasemapButtons = () => {
    const isOnline = picker.getBasemapMode() === 'online';
    const isAirGap = isStrictOfflineAirGap();
    document.body.classList.toggle('basemap-online', isOnline);
    document.body.classList.toggle('basemap-offline', !isOnline);
    btnLayersBasemapOnline?.classList.toggle('active', isOnline);
    btnLayersBasemapOnline?.classList.toggle('dimmed', isAirGap && !isOnline);
    btnLayersBasemapOffline?.classList.toggle('active', !isOnline);
    if (layersOnlineAirgapNote) {
      layersOnlineAirgapNote.hidden = !(isAirGap && layersUiMode === 'advanced');
    }
    syncHasTerrainClass();
  };

  const isMarineActiveProfile = (): boolean =>
    currentProfile === 'marine' ||
    Boolean(activeCustomUi?.profile.layers?.marine || activeCustomUi?.profile.widgets.includes('marine_depth_card'));

  const get3dElevationMeta = (): { title: string; subtitle: string } => {
    const hasLand = picker.hasVisibleLandDem();
    const hasMarine = picker.hasVisibleMarineBathy();
    if (hasLand && hasMarine) {
      return {
        title: '3D Topo & Bathy',
        subtitle: 'Extrudes topo & seabed · More GPU/battery',
      };
    }
    if (hasMarine || (!hasLand && isMarineActiveProfile())) {
      return {
        title: '3D Bathy',
        subtitle: 'Extrudes seabed · More GPU/battery',
      };
    }
    return {
      title: '3D Topo',
      subtitle: 'Extrudes LiDAR · More GPU/battery',
    };
  };

  const computeAdvancedOverrideCount = (): number => {
    const st = picker.getLayerVisibilityState();
    let count = 0;
    if (Math.round(st.imageryOpacity * 100) !== 85) count += 1;
    if (Math.abs(st.land3dExag - 1.6) > 0.05) count += 1;
    if (Math.abs(st.landReliefExag - 2.6) > 0.05) count += 1;
    if (st.landCastShadows) count += 1;
    if (st.elevBandOverlay) count += 1;
    if (st.elevBandMinM !== 0 || st.elevBandMaxM !== 3500) count += 1;
    if (!st.footprints) count += 1;
    if (!st.aoi) count += 1;
    if (st.hiddenArchives.length > 0) count += 1;
    const ms = st.marineShader;
    const hasCustomMarineShader =
      (!ms.autoMode && ms.preset === 'custom') ||
      Math.abs(ms.terrain3dExag - 4) > 0.01 ||
      (ms.autoMode && (ms.palette !== 'spectrum' || !ms.multiDir || ms.slopeHighlight || Math.round(ms.opacity * 100) !== 92));
    if (hasCustomMarineShader) count += 1;
    return count;
  };

  const syncLayersPanelMode = () => {
    const isAdv = layersUiMode === 'advanced';
    const isMarine = isMarineActiveProfile();
    const st = picker.getLayerVisibilityState();
    const hasImagery = picker.hasMountedImageryArchive();
    const effSurface = picker.getEffectiveLandSurface();

    if (layersPanel) {
      layersPanel.dataset.uiMode = layersUiMode;
      layersPanel.dataset.primaryDomain = isMarine ? 'marine' : 'land';
    }
    const isPanelOpen = Boolean(layersPanel && !layersPanel.hidden);
    document.body.classList.toggle('layers-advanced', isPanelOpen && isAdv);
    if (btnLayersBasic) {
      btnLayersBasic.classList.toggle('active', !isAdv);
      btnLayersBasic.setAttribute('aria-selected', !isAdv ? 'true' : 'false');
      btnLayersBasic.setAttribute('aria-pressed', !isAdv ? 'true' : 'false');
    }
    if (btnLayersAdvanced) {
      btnLayersAdvanced.classList.toggle('active', isAdv);
      btnLayersAdvanced.setAttribute('aria-selected', isAdv ? 'true' : 'false');
      btnLayersAdvanced.setAttribute('aria-pressed', isAdv ? 'true' : 'false');
    }
    const overrides = computeAdvancedOverrideCount();
    const hasHiddenOverrides = !isAdv && overrides > 0;
    if (layersAdvBadge) {
      if (hasHiddenOverrides) {
        layersAdvBadge.textContent = `· ${overrides}`;
        layersAdvBadge.hidden = false;
      } else {
        layersAdvBadge.textContent = '';
        layersAdvBadge.hidden = true;
      }
    }

    // Toggle all Advanced-only elements
    layersPanel?.querySelectorAll<HTMLElement>('[data-layers-adv="1"]').forEach((el) => {
      el.hidden = !isAdv;
    });

    // Mode-aware 3D elevation label & subtitle + glanceable rail indicator
    const elevMeta = get3dElevationMeta();
    if (visTerrain3dLabel) visTerrain3dLabel.textContent = elevMeta.title;
    if (visTerrain3dSub) visTerrain3dSub.textContent = elevMeta.subtitle;
    const isGpu3d = picker.isTerrain3dEnabled();
    if (layersRailDot) {
      if (isGpu3d) {
        layersRailDot.hidden = false;
        layersRailDot.dataset.kind = 'gpu';
      } else if (hasHiddenOverrides) {
        layersRailDot.hidden = false;
        layersRailDot.dataset.kind = 'override';
      } else {
        layersRailDot.hidden = true;
        delete layersRailDot.dataset.kind;
      }
    }
    if (btnMapLayers) {
      const statusParts: string[] = [];
      if (isGpu3d) statusParts.push(`${elevMeta.title} GPU active`);
      if (hasHiddenOverrides) statusParts.push(`${overrides} advanced override${overrides === 1 ? '' : 's'}`);
      const suffix = statusParts.length > 0 ? ` (${statusParts.join(', ')})` : '';
      btnMapLayers.title = `Map Layers${suffix}`;
      btnMapLayers.setAttribute('aria-label', `Toggle map layers panel${suffix}`);
    }

    // Section 2/3 — Marine Domain Host (Primary in Marine, collapsed secondary card below Land in Land Advanced)
    const hasMarineMounted = picker.hasMarineArchive();
    const showMarineDomain = isMarine || (isAdv && hasMarineMounted);
    if (layersDomainMarine) {
      layersDomainMarine.hidden = !showMarineDomain;
    }
    if (showMarineDomain && marinePresetSection) {
      if (!isMarine && isAdv) {
        if (marineSecondaryCard && marineSecondaryCardBody) {
          marineSecondaryCard.hidden = false;
          if (marinePresetSection.parentElement !== marineSecondaryCardBody) {
            marineSecondaryCardBody.appendChild(marinePresetSection);
            marineSecondaryCard.open = false;
          }
        }
        if (marineSectionLabel) marineSectionLabel.hidden = true;
      } else {
        if (marineSecondaryCard) marineSecondaryCard.hidden = true;
        if (layersDomainMarine && marinePresetSection.parentElement !== layersDomainMarine) {
          layersDomainMarine.appendChild(marinePresetSection);
        }
        if (marineSectionLabel) marineSectionLabel.hidden = !isAdv;
        if (isMarine && isAdv && marineShaderDetails && !marineShaderDetailsAutoOpened) {
          marineShaderDetails.open = true;
          marineShaderDetailsAutoOpened = true;
        }
      }
    }
    if (!isMarine || !isAdv) {
      marineShaderDetailsAutoOpened = false;
    }
    if (marineSlopeStrRow) {
      marineSlopeStrRow.hidden = !st.marineShader.slopeHighlight;
    }

    // Section 2/3 — Land Domain Host (Primary in Land, compact coastal row in Marine Basic, collapsed secondary card in Marine Advanced)
    const hasCoastalLandInView = picker.hasMountedLandDemInViewport() || picker.hasMountedImageryInViewport();
    const hasAnyLandMounted = picker.hasTerrainArchive() || hasImagery;
    const isMarineBasicCoastal = isMarine && !isAdv && hasCoastalLandInView;
    const isMarineAdvSecondary = isMarine && isAdv && hasAnyLandMounted;
    const showLandDomain = !isMarine || isMarineBasicCoastal || isMarineAdvSecondary;
    if (layersDomainLand) {
      layersDomainLand.hidden = !showLandDomain;
    }
    if (showLandDomain && landLayersSection) {
      if (isMarineAdvSecondary) {
        if (landSecondaryCard && landSecondaryCardBody) {
          landSecondaryCard.hidden = false;
          if (landLayersSection.parentElement !== landSecondaryCardBody) {
            landSecondaryCardBody.appendChild(landLayersSection);
            landSecondaryCard.open = false;
          }
        }
        if (landSectionLabel) landSectionLabel.hidden = true;
      } else {
        if (landSecondaryCard) landSecondaryCard.hidden = true;
        if (layersDomainLand && landLayersSection.parentElement !== layersDomainLand) {
          layersDomainLand.appendChild(landLayersSection);
        }
        if (landSectionLabel) landSectionLabel.hidden = isMarineBasicCoastal;
      }
    }

    if (visTerrainLabel) {
      visTerrainLabel.textContent = isMarineBasicCoastal ? 'Land Topo & Surface' : 'Topo & Elevation';
    }
    if (btnSurfaceSatellite) {
      btnSurfaceSatellite.hidden = !hasImagery;
    }
    if (btnSurfaceLidar) {
      btnSurfaceLidar.textContent = isMarineBasicCoastal ? 'LiDAR' : 'LiDAR Mono';
    }
    if (landSurfaceRow) {
      landSurfaceRow.hidden = !st.terrain;
    }
    landSurfaceBtns.forEach((btn) => {
      const active = btn.dataset.landSurface === effSurface;
      btn.classList.toggle('active', active);
      btn.setAttribute('aria-pressed', active ? 'true' : 'false');
    });
    if (imageryOpacityRow) {
      imageryOpacityRow.hidden = !(isAdv && st.terrain && effSurface === 'satellite' && hasImagery);
    }
    if (contoursOverlayRow) {
      contoursOverlayRow.hidden = isMarineBasicCoastal || !st.terrain;
    }
    if (land3dExagRow) {
      land3dExagRow.hidden = !isAdv || !st.terrain;
    }
    if (landReliefExagRow) {
      landReliefExagRow.hidden = !isAdv || !st.terrain;
    }
    if (landShadowsRow) {
      landShadowsRow.hidden = !isAdv || !st.terrain;
    }
    if (btnSurfaceQuick) {
      const showQuick = picker.hasTerrainArchive() && hasImagery;
      btnSurfaceQuick.hidden = !showQuick;
      if (showQuick) {
        const isSat = effSurface === 'satellite';
        btnSurfaceQuick.textContent = isSat ? 'Sat' : 'Topo';
        btnSurfaceQuick.classList.toggle('active', !isSat);
        btnSurfaceQuick.title = isSat ? 'Switch to Topo Sun relief' : 'Switch to Satellite imagery';
      }
    }
    if (slopeOverlayRow) {
      slopeOverlayRow.hidden = isMarineBasicCoastal || !st.terrain;
    }
    if (slopeLegendWrap) {
      slopeLegendWrap.hidden = isMarineBasicCoastal || !st.terrain || !st.slopeOverlay;
    }
    if (elevBandRow) {
      elevBandRow.hidden = !isAdv || !st.terrain;
    }
    if (elevBandControls) {
      elevBandControls.hidden = !(isAdv && st.terrain && st.elevBandOverlay);
    }
    if (trailsOverlayRow) {
      trailsOverlayRow.hidden = isMarineBasicCoastal;
    }
    if (streetsOverlayRow) {
      const hasStreets = picker.hasMountedStreetsArchive();
      streetsOverlayRow.hidden = isMarineBasicCoastal;
      if (visStreetsChk) {
        visStreetsChk.disabled = !hasStreets;
        visStreetsChk.checked = hasStreets && st.streets;
      }
      if (btnStreetsGetPack) {
        btnStreetsGetPack.hidden = hasStreets;
      }
      if (streetsOverlaySub) {
        streetsOverlaySub.textContent = hasStreets
          ? 'Roads, creeks, rivers & place labels'
          : 'No OSM Streets & Water pack mounted';
      }
    }
    if (rfClutterOverlayRow) {
      rfClutterOverlayRow.hidden = isMarineBasicCoastal || !picker.hasMountedRfClutterArchive();
    }

    // Dynamic Team Pins / Vessel Pins label
    if (visCotLabel) {
      visCotLabel.textContent = isMarine ? 'Vessel Pins' : 'Team Pins';
    }

    // Contextual 1-tap cross-domain switch chip in Land Basic when viewing marine data
    if (btnLayersSwitchDomain) {
      if (!isAdv && !isMarine && picker.hasMountedMarineInViewport()) {
        btnLayersSwitchDomain.textContent = 'Marine charts available · Switch to Marine';
        btnLayersSwitchDomain.dataset.targetProfile = 'marine';
        btnLayersSwitchDomain.hidden = false;
      } else {
        btnLayersSwitchDomain.hidden = true;
        delete btnLayersSwitchDomain.dataset.targetProfile;
      }
    }

    if (layersOnlineAirgapNote) {
      layersOnlineAirgapNote.hidden = !(isStrictOfflineAirGap() && isAdv);
    }
    if (marineOledColorNote) {
      marineOledColorNote.hidden = !(isOledMode && isAdv && st.marineShader.palette === 'custom');
    }
  };

  const setLayersUiMode = (mode: LayersUiMode, persist = true) => {
    layersUiMode = mode === 'advanced' ? 'advanced' : 'basic';
    if (persist) {
      try { localStorage.setItem(LAYERS_UI_MODE_STORAGE_KEY, layersUiMode); } catch { /* ignore */ }
    }
    syncLayersPanelMode();
  };

  const syncPitchControls = (pitchDeg: number) => {
    const rounded = Math.round(Math.max(0, Math.min(82, pitchDeg)));
    if (slider3dPitch) slider3dPitch.value = String(rounded);
    if (val3dPitch) val3dPitch.textContent = `${rounded}°`;
    if (visView3dChk) visView3dChk.checked = rounded > 0;
    if (btnGlobe) {
      btnGlobe.classList.toggle('active', rounded > 0);
      btnGlobe.textContent = rounded > 0 ? `${rounded}°` : '3D';
    }
  };

  const setView3dPitch = (targetPitch: number, opts?: { duration?: number; persist?: boolean }) => {
    const clamped = Math.round(Math.max(0, Math.min(82, Number.isFinite(targetPitch) ? targetPitch : 0)));
    desiredPitchDeg = clamped;
    if (clamped > 0) lastNonZeroPitchDeg = clamped;
    picker.set3dPitch(clamped, opts?.duration ?? 350);
    syncPitchControls(clamped);
    if (opts?.persist !== false) {
      saveLayerVisPrefs();
    }
  };

  const fmtMarineDepth = (meters: number, unit: MarineDepthUnit): string =>
    unit === 'ft' ? `${Math.round(meters * 3.28084)} ft` : `${Math.round(meters)} m`;

  const fmtLandElev = (meters: number, unit: MarineDepthUnit): string =>
    unit === 'm'
      ? `${Math.round(meters).toLocaleString()} m`
      : `${Math.round(meters * 3.28084).toLocaleString()} ft`;

  const syncMarineUhdIndicators = () => {
    const st = picker.getMarineUhdOverlayStatus(discoveredRemotePacks);
    if (marineUhdBadge) {
      marineUhdBadge.hidden = !st.insideActiveBox;
      if (st.insideActiveBox && st.badgeLabel) {
        marineUhdBadge.textContent = st.badgeLabel;
      }
    }
    if (marineUhdPill) {
      marineUhdPill.hidden = !st.insideAvailableBox;
      if (st.insideAvailableBox && marineUhdPillText && st.pillLabel) {
        marineUhdPillText.textContent = st.pillLabel;
      }
    }
    const tst = picker.getTerrainUhdOverlayStatus(discoveredRemotePacks);
    if (terrainUhdBadge) {
      terrainUhdBadge.hidden = !tst.insideActiveBox;
      if (tst.insideActiveBox && tst.badgeLabel) {
        terrainUhdBadge.textContent = tst.badgeLabel;
      }
    }
    if (terrainUhdPill) {
      // Avoid stacking two floating pills at once if Marine UHD pill is already visible
      const showTerrainPill = tst.insideAvailableBox && !st.insideAvailableBox;
      terrainUhdPill.hidden = !showTerrainPill;
      if (showTerrainPill && terrainUhdPillText && tst.pillLabel) {
        terrainUhdPillText.textContent = tst.pillLabel;
      }
    }
  };

  picker.onMarineViewChange(() => {
    syncMarineUhdIndicators();
    syncLayersPanelMode();
  });

  terrainUhdPill?.addEventListener('click', () => {
    const tst = picker.getTerrainUhdOverlayStatus(discoveredRemotePacks);
    if (tst.needsZoomIn && map) {
      const target = tst.targetCenter ?? [map.getCenter().lng, map.getCenter().lat];
      map.easeTo({ center: target, zoom: 16.2, duration: 550 });
      showToast('Zoomed to z16.2 · 1m UHD LiDAR active');
    } else if (tst.hiddenArchiveId) {
      picker.setTerrainUhdVisible(true);
      if (layerTerrainUhdChk) layerTerrainUhdChk.checked = true;
      picker.setPaceTerrainUhdEnabled(true);
      saveLayerVisPrefs();
      syncMarineUhdIndicators();
      syncLayersPanelMode();
      showToast('1m UHD terrain overlay enabled');
    } else if (tst.availablePack) {
      openSheet('maps');
      if (layerTerrainUhdWrap) layerTerrainUhdWrap.hidden = false;
      if (layerTerrainUhdChk) {
        layerTerrainUhdChk.checked = true;
        picker.setPaceTerrainUhdEnabled(true);
      }
      updateSizeEstimate();
      const parentNote =
        tst.missingParentStates && tst.missingParentStates.length > 0
          ? ` (pairs with ${tst.missingParentStates.join(', ')} base pack)`
          : '';
      showToast(`Optional 1m UHD overlay: ${tst.availablePack.title}${parentNote}`, 4200);
    } else {
      openSheet('maps');
    }
  });

  marineUhdPill?.addEventListener('click', () => {
    const st = picker.getMarineUhdOverlayStatus(discoveredRemotePacks);
    if (st.hiddenArchiveId) {
      picker.setMarineUhdVisible(true);
      if (layerMarineUhdChk) layerMarineUhdChk.checked = true;
      picker.setPaceMarineUhdEnabled(true);
      saveLayerVisPrefs();
      syncMarinePresetVisibility();
      syncLayersPanelMode();
      showToast('1m HD bathymetry enabled');
    } else if (st.availablePack) {
      openSheet('maps');
      if (layerMarineUhdWrap) layerMarineUhdWrap.hidden = false;
      const marineChk = document.getElementById('layer-marine') as HTMLInputElement | null;
      if (marineChk && !marineChk.checked) {
        marineChk.checked = true;
        picker.toggleLayer('marinezim', true);
      }
      if (layerMarineUhdChk) {
        layerMarineUhdChk.checked = true;
        picker.setPaceMarineUhdEnabled(true);
      }
      updateSizeEstimate();
      showToast(`Optional UHD overlay: ${st.availablePack.title}`);
    } else {
      openSheet('maps');
    }
  });

  const syncMarinePresetVisibility = () => {
    syncMarineUhdIndicators();
    const st = picker.getLayerVisibilityState();
    const ms = st.marineShader;
    const unit: MarineDepthUnit = st.marineDepthUnit ?? 'ft';
    if (visMarineChk) visMarineChk.checked = st.marine;
    if (selectMarinePreset && selectMarinePreset.value !== ms.preset) {
      selectMarinePreset.value = ms.preset;
    }
    if (selectMarinePalette && selectMarinePalette.value !== ms.palette) {
      selectMarinePalette.value = ms.palette;
    }
    if (marineCustomColorsRow) {
      marineCustomColorsRow.style.display = ms.palette === 'custom' ? 'flex' : 'none';
    }
    if (marineOledColorNote) {
      marineOledColorNote.hidden = !(isOledMode && layersUiMode === 'advanced' && ms.palette === 'custom');
    }
    if (colorMarineShallow) colorMarineShallow.value = ms.customColors[0];
    if (colorMarineMid) colorMarineMid.value = ms.customColors[1];
    if (colorMarineDeep) colorMarineDeep.value = ms.customColors[2];
    marineUnitBtns.forEach((btn) => {
      const active = btn.dataset.marineUnit === unit;
      btn.classList.toggle('active', active);
      btn.setAttribute('aria-pressed', active ? 'true' : 'false');
    });
    const soundingDensity: MarineSoundingDensity = normalizeMarineSoundingDensity(st.marineSoundingDensity);
    const soundingIdx = MARINE_SOUNDING_DENSITY_LEVELS.indexOf(soundingDensity);
    if (valSoundingDensity) {
      valSoundingDensity.textContent = formatMarineSoundingDensityLabel(soundingDensity);
    }
    if (btnSoundingDec) btnSoundingDec.disabled = soundingIdx <= 0;
    if (btnSoundingInc) btnSoundingInc.disabled = soundingIdx >= MARINE_SOUNDING_DENSITY_LEVELS.length - 1;
    if (marineLegendBar) {
      marineLegendBar.style.background = isOledMode
        ? 'linear-gradient(90deg, #450a0a 0%, #991b1b 50%, #ef4444 100%)'
        : buildMarineLegendGradientCss(ms.palette, ms.customColors);
    }
    const midM = (ms.minDepthM + ms.maxDepthM) / 2;
    if (marineLegendMin) marineLegendMin.textContent = fmtMarineDepth(ms.minDepthM, unit);
    if (marineLegendMid) marineLegendMid.textContent = fmtMarineDepth(midM, unit);
    if (marineLegendMax) marineLegendMax.textContent = fmtMarineDepth(ms.maxDepthM, unit);
    if (marineAutoBadge) {
      marineAutoBadge.textContent = ms.autoMode
        ? `Auto · ${fmtMarineDepth(ms.minDepthM, unit)}–${fmtMarineDepth(ms.maxDepthM, unit)}`
        : ms.preset === 'custom'
          ? 'Custom'
          : 'Preset';
    }
    if (sliderMarineMinDepth) sliderMarineMinDepth.value = String(Math.round(ms.minDepthM));
    if (valMarineMinDepth) valMarineMinDepth.textContent = fmtMarineDepth(ms.minDepthM, unit);
    if (sliderMarineMaxDepth) sliderMarineMaxDepth.value = String(Math.round(ms.maxDepthM));
    if (valMarineMaxDepth) valMarineMaxDepth.textContent = fmtMarineDepth(ms.maxDepthM, unit);
    if (sliderMarineExag) sliderMarineExag.value = String(ms.exaggeration);
    if (valMarineExag) valMarineExag.textContent = `${ms.exaggeration.toFixed(1)}×`;
    if (sliderMarine3dExag) sliderMarine3dExag.value = String(ms.terrain3dExag);
    if (valMarine3dExag) valMarine3dExag.textContent = `${ms.terrain3dExag.toFixed(1)}×`;
    if (sliderMarineAz) sliderMarineAz.value = String(Math.round(ms.sunAzimuthDeg));
    if (valMarineAz) valMarineAz.textContent = `${Math.round(ms.sunAzimuthDeg)}°`;
    if (sliderMarineEl) sliderMarineEl.value = String(Math.round(ms.sunElevationDeg));
    if (valMarineEl) valMarineEl.textContent = `${Math.round(ms.sunElevationDeg)}°`;
    const opPct = Math.round(ms.opacity * 100);
    if (sliderMarineOpacity) sliderMarineOpacity.value = String(opPct);
    if (valMarineOpacity) valMarineOpacity.textContent = `${opPct}%`;
    if (chkMarineMultidir) chkMarineMultidir.checked = ms.multiDir;
    if (chkMarineSlopeHi) chkMarineSlopeHi.checked = ms.slopeHighlight;
    if (marineSlopeStrRow) marineSlopeStrRow.hidden = !ms.slopeHighlight;
    if (sliderMarineSlopeStr) sliderMarineSlopeStr.value = String(ms.slopeStrength);
    if (valMarineSlopeStr) valMarineSlopeStr.textContent = ms.slopeStrength.toFixed(2);
  };

  picker.onMarineShaderChange(() => {
    syncMarinePresetVisibility();
    syncLayersPanelMode();
    saveLayerVisPrefs();
  });

  const syncElevBandReadouts = (minM?: number, maxM?: number) => {
    const st = picker.getLayerVisibilityState();
    const unit: MarineDepthUnit = st.marineDepthUnit ?? 'ft';
    const lo = minM ?? st.elevBandMinM;
    const hi = maxM ?? st.elevBandMaxM;
    if (sliderElevMin) sliderElevMin.value = String(Math.round(lo));
    if (valElevMin) valElevMin.textContent = fmtLandElev(lo, unit);
    if (sliderElevMax) sliderElevMax.value = String(Math.round(hi));
    if (valElevMax) valElevMax.textContent = fmtLandElev(hi, unit);
  };

  const syncLayersPanelControls = () => {
    const st = picker.getLayerVisibilityState();
    const pct = Math.round(st.imageryOpacity * 100);
    if (visImageryOpacitySlider) visImageryOpacitySlider.value = String(pct);
    if (visImageryOpacityVal) visImageryOpacityVal.textContent = `${pct}%`;
    if (visTerrainChk) visTerrainChk.checked = st.terrain;
    if (visContoursChk) visContoursChk.checked = st.contours;
    if (sliderLand3dExag) sliderLand3dExag.value = st.land3dExag.toFixed(1);
    if (valLand3dExag) valLand3dExag.textContent = `${st.land3dExag.toFixed(1)}×`;
    if (sliderLandReliefExag) sliderLandReliefExag.value = st.landReliefExag.toFixed(1);
    if (valLandReliefExag) valLandReliefExag.textContent = `${st.landReliefExag.toFixed(1)}×`;
    if (visLandShadowsChk) visLandShadowsChk.checked = st.landCastShadows;
    if (visSlopeOverlayChk) visSlopeOverlayChk.checked = st.slopeOverlay;
    if (visElevBandOverlayChk) visElevBandOverlayChk.checked = st.elevBandOverlay;
    syncElevBandReadouts(st.elevBandMinM, st.elevBandMaxM);
    if (visMarineChk) visMarineChk.checked = st.marine;
    if (visTrailsChk) visTrailsChk.checked = st.trails;
    if (visStreetsChk) visStreetsChk.checked = st.streets;
    if (visRfClutterChk) visRfClutterChk.checked = st.rfClutter;
    if (visTerrain3dChk) visTerrain3dChk.checked = picker.isTerrain3dEnabled();
    syncPitchControls(Math.max(map?.getPitch() ?? 0, desiredPitchDeg));
    syncMarinePresetVisibility();
    if (visFootprintsChk) visFootprintsChk.checked = st.footprints;
    if (visCotChk) visCotChk.checked = st.cot;
    if (visAoiChk) visAoiChk.checked = st.aoi;
    syncOffroadTiltToggles();
    syncLayersBasemapButtons();
    syncLayersPanelMode();
  };

  const renderLayersPacksList = () => {
    syncHasTerrainClass();
    syncMarinePresetVisibility();
    syncLayersPanelMode();
    if (!layersPacksListEl) return;
    const nonBase = picker.getMountedArchives().filter((a) => !isWorldBasemapArchive(a));
    if (nonBase.length === 0) {
      layersPacksListEl.innerHTML =
        '<li style="justify-content:center;color:var(--muted);font-size:12px;">No downloaded area packs yet.</li>';
      return;
    }
    layersPacksListEl.innerHTML = nonBase
      .map((arch) => {
        const checked = picker.isArchiveVisible(arch.archiveId) ? 'checked' : '';
        const tierLabel = arch.tiers.length > 0 ? arch.tiers.join(', ') : 'offline';
        return (
          `<li>` +
          `<label class="layers-row" style="width:100%;padding:2px 4px;">` +
          `<span class="layers-row-text">` +
          `<span class="layers-row-title">${escapeHtml(arch.title || arch.filename)}</span>` +
          `<span class="layers-row-sub layers-num">${formatBytesCompact(arch.sizeBytes)} · ${escapeHtml(tierLabel)}</span>` +
          `</span>` +
          `<span class="ns-switch">` +
          `<input type="checkbox" class="ns-switch-input" data-toggle-arch="${escapeHtml(arch.archiveId)}" ${checked} />` +
          `<span class="ns-switch-track" aria-hidden="true"><span class="ns-switch-thumb"></span></span>` +
          `</span>` +
          `</label></li>`
        );
      })
      .join('');
    layersPacksListEl.querySelectorAll<HTMLInputElement>('[data-toggle-arch]').forEach((cb) => {
      cb.addEventListener('change', () => {
        const archId = cb.dataset.toggleArch;
        if (!archId) return;
        picker.setArchiveVisibility(archId, cb.checked);
        syncLayersPanelMode();
        saveLayerVisPrefs();
      });
    });
  };

  // Restore saved layer visibility preferences (with backwards-compatible landSurface, overlay & marine migration)
  try {
    const rawVis = localStorage.getItem(LAYER_VIS_STORAGE_KEY);
    if (rawVis) {
      const parsed = JSON.parse(rawVis);
      if (parsed && typeof parsed === 'object') {
        if (typeof parsed.marine !== 'boolean') {
          parsed.marine = typeof parsed.terrain === 'boolean' ? parsed.terrain : true;
        }
        if (
          parsed.landSurface !== 'satellite' &&
          parsed.landSurface !== 'topo_sun' &&
          parsed.landSurface !== 'lidar_mono'
        ) {
          parsed.landSurface =
            parsed.imagery === true && picker.hasMountedImageryArchive()
              ? 'satellite'
              : parsed.reliefMode === 'lidar_mono'
                ? 'lidar_mono'
                : 'topo_sun';
        }
        if (typeof parsed.slopeOverlay !== 'boolean') {
          parsed.slopeOverlay = parsed.reliefMode === 'slope_grade';
        }
        if (typeof parsed.elevBandOverlay !== 'boolean') {
          parsed.elevBandOverlay = parsed.reliefMode === 'elev_band';
        }
        if (typeof parsed.elevBandMinM !== 'number' || !Number.isFinite(parsed.elevBandMinM)) {
          parsed.elevBandMinM = 0;
        }
        if (typeof parsed.elevBandMaxM !== 'number' || !Number.isFinite(parsed.elevBandMaxM)) {
          parsed.elevBandMaxM = 3500;
        }
        if (typeof parsed.contours !== 'boolean') {
          parsed.contours = true;
        }
        if (typeof parsed.land3dExag !== 'number' || !Number.isFinite(parsed.land3dExag)) {
          parsed.land3dExag = 1.6;
        }
        if (typeof parsed.landReliefExag !== 'number' || !Number.isFinite(parsed.landReliefExag)) {
          parsed.landReliefExag = 2.6;
        }
        if (typeof parsed.landSunElevationDeg !== 'number' || !Number.isFinite(parsed.landSunElevationDeg)) {
          parsed.landSunElevationDeg = 26;
        }
        if (typeof parsed.landCastShadows !== 'boolean') {
          parsed.landCastShadows = false;
        }
        if (typeof parsed.marinePreset === 'string') {
          parsed.marinePreset = normalizeMarinePresetId(parsed.marinePreset);
        }
        parsed.marineSoundingDensity = normalizeMarineSoundingDensity(parsed.marineSoundingDensity);
        if (parsed.marineShader && typeof parsed.marineShader === 'object' && typeof parsed.marineShader.preset === 'string') {
          parsed.marineShader.preset = normalizeMarinePresetId(parsed.marineShader.preset);
        }
        picker.setLayerVisibility(parsed);
        if (parsed.view3d === true) {
          desiredPitchDeg = 55;
          lastNonZeroPitchDeg = 55;
          map?.jumpTo({ pitch: 55 });
        }
      }
    }
  } catch { /* ignore */ }
  syncLayersPanelControls();

  btnMapLayers?.addEventListener('click', () => {
    setLayersPanelOpen(Boolean(layersPanel?.hidden));
  });
  btnLayersBasic?.addEventListener('click', () => setLayersUiMode('basic', true));
  btnLayersAdvanced?.addEventListener('click', () => setLayersUiMode('advanced', true));
  btnLayersSwitchDomain?.addEventListener('click', () => {
    const target = btnLayersSwitchDomain.dataset.targetProfile;
    if (target) applyProfile(target);
  });
  btnLayersClose?.addEventListener('click', () => setLayersPanelOpen(false));
  btnLayersBasemapOnline?.addEventListener('click', async () => {
    if (isStrictOfflineAirGap()) {
      showToast('Strict Air-Gap active · Enable Allow Online Features in More');
      return;
    }
    await picker.setBasemapMode('online');
    syncLayersBasemapButtons();
    showToast('Online Streets active');
  });
  btnLayersBasemapOffline?.addEventListener('click', async () => {
    await picker.setBasemapMode('offline');
    syncLayersBasemapButtons();
    showToast('Offline World Base Map active');
  });
  visImageryOpacitySlider?.addEventListener('input', () => {
    const pct = Number(visImageryOpacitySlider.value) || 85;
    if (visImageryOpacityVal) visImageryOpacityVal.textContent = `${pct}%`;
    picker.setLayerVisibility({ imageryOpacity: pct / 100 });
    syncLayersPanelMode();
    saveLayerVisPrefs();
  });
  visTerrainChk?.addEventListener('change', () => {
    picker.setLayerVisibility({ terrain: visTerrainChk.checked });
    syncHasTerrainClass();
    syncLayersPanelControls();
    saveLayerVisPrefs();
  });
  visContoursChk?.addEventListener('change', () => {
    picker.setLayerVisibility({ contours: visContoursChk.checked });
    syncLayersPanelControls();
    saveLayerVisPrefs();
  });
  let landShaderSliderTimer: ReturnType<typeof setTimeout> | null = null;
  const applyLandShaderPatch = (
    patch: Partial<{ land3dExag: number; landReliefExag: number; landCastShadows: boolean }>,
    immediate = false,
  ) => {
    if (patch.land3dExag !== undefined && valLand3dExag) {
      valLand3dExag.textContent = `${patch.land3dExag.toFixed(1)}×`;
    }
    if (patch.landReliefExag !== undefined && valLandReliefExag) {
      valLandReliefExag.textContent = `${patch.landReliefExag.toFixed(1)}×`;
    }
    const run = () => {
      picker.setLayerVisibility(patch);
      syncLayersPanelMode();
      saveLayerVisPrefs();
    };
    if (immediate) {
      if (landShaderSliderTimer) clearTimeout(landShaderSliderTimer);
      landShaderSliderTimer = null;
      run();
    } else {
      if (landShaderSliderTimer) clearTimeout(landShaderSliderTimer);
      landShaderSliderTimer = setTimeout(run, 80);
    }
  };
  sliderLand3dExag?.addEventListener('input', () => {
    applyLandShaderPatch({ land3dExag: Number(sliderLand3dExag.value) || 1.6 }, false);
  });
  sliderLand3dExag?.addEventListener('change', () => {
    applyLandShaderPatch({ land3dExag: Number(sliderLand3dExag.value) || 1.6 }, true);
  });
  sliderLandReliefExag?.addEventListener('input', () => {
    applyLandShaderPatch({ landReliefExag: Number(sliderLandReliefExag.value) || 2.6 }, false);
  });
  sliderLandReliefExag?.addEventListener('change', () => {
    applyLandShaderPatch({ landReliefExag: Number(sliderLandReliefExag.value) || 2.6 }, true);
  });
  visLandShadowsChk?.addEventListener('change', () => {
    applyLandShaderPatch({ landCastShadows: visLandShadowsChk.checked }, true);
  });
  btnSurfaceQuick?.addEventListener('click', () => {
    const eff = picker.getEffectiveLandSurface();
    const next: LandSurfaceMode = eff === 'satellite' ? 'topo_sun' : 'satellite';
    picker.setLayerVisibility({ landSurface: next, terrain: true });
    syncLayersPanelControls();
    saveLayerVisPrefs();
    showToast(next === 'topo_sun' ? 'Topo Sun + Contours' : 'Satellite + Hillshade');
  });
  landSurfaceBtns.forEach((btn) => {
    btn.addEventListener('click', () => {
      const surface = btn.dataset.landSurface as LandSurfaceMode | undefined;
      if (!surface) return;
      picker.setLayerVisibility({ landSurface: surface });
      syncLayersPanelControls();
      saveLayerVisPrefs();
    });
  });
  visSlopeOverlayChk?.addEventListener('change', () => {
    picker.setLayerVisibility({ slopeOverlay: visSlopeOverlayChk.checked });
    syncLayersPanelControls();
    saveLayerVisPrefs();
  });
  visElevBandOverlayChk?.addEventListener('change', () => {
    picker.setLayerVisibility({ elevBandOverlay: visElevBandOverlayChk.checked });
    syncLayersPanelControls();
    saveLayerVisPrefs();
  });
  let elevSliderTimer: ReturnType<typeof setTimeout> | null = null;
  const applyElevBandRange = (minM: number, maxM: number, immediate = false) => {
    syncElevBandReadouts(minM, maxM);
    const run = () => {
      picker.setLayerVisibility({ elevBandMinM: minM, elevBandMaxM: maxM });
      syncLayersPanelMode();
      saveLayerVisPrefs();
    };
    if (immediate) {
      if (elevSliderTimer) clearTimeout(elevSliderTimer);
      elevSliderTimer = null;
      run();
    } else {
      if (elevSliderTimer) clearTimeout(elevSliderTimer);
      elevSliderTimer = setTimeout(run, 60);
    }
  };
  sliderElevMin?.addEventListener('input', () => {
    const lo = Number(sliderElevMin.value) || 0;
    const hi = Math.max(lo + 100, Number(sliderElevMax?.value ?? 3500));
    applyElevBandRange(lo, hi, false);
  });
  sliderElevMin?.addEventListener('change', () => {
    const lo = Number(sliderElevMin.value) || 0;
    const hi = Math.max(lo + 100, Number(sliderElevMax?.value ?? 3500));
    applyElevBandRange(lo, hi, true);
  });
  sliderElevMax?.addEventListener('input', () => {
    const hi = Number(sliderElevMax.value) || 3500;
    const lo = Math.max(0, Math.min(hi - 100, Number(sliderElevMin?.value ?? 0)));
    applyElevBandRange(lo, hi, false);
  });
  sliderElevMax?.addEventListener('change', () => {
    const hi = Number(sliderElevMax.value) || 3500;
    const lo = Math.max(0, Math.min(hi - 100, Number(sliderElevMin?.value ?? 0)));
    applyElevBandRange(lo, hi, true);
  });
  visMarineChk?.addEventListener('change', () => {
    picker.setLayerVisibility({ marine: visMarineChk.checked });
    syncLayersPanelMode();
    saveLayerVisPrefs();
  });
  visTrailsChk?.addEventListener('change', () => {
    picker.setLayerVisibility({ trails: visTrailsChk.checked });
    syncLayersPanelMode();
    saveLayerVisPrefs();
  });
  visStreetsChk?.addEventListener('change', () => {
    picker.setLayerVisibility({ streets: visStreetsChk.checked });
    syncLayersPanelMode();
    saveLayerVisPrefs();
  });
  btnStreetsGetPack?.addEventListener('click', (ev) => {
    ev.stopPropagation();
    setLayersPanelOpen(false);
    openSheet('maps');
    layerStoreCtrl?.openStoreModal('OSM Streets');
  });
  visRfClutterChk?.addEventListener('change', () => {
    picker.setLayerVisibility({ rfClutter: visRfClutterChk.checked });
    syncLayersPanelMode();
    saveLayerVisPrefs();
  });
  visFootprintsChk?.addEventListener('change', () => {
    picker.setLayerVisibility({ footprints: visFootprintsChk.checked });
    syncLayersPanelMode();
    saveLayerVisPrefs();
  });
  visView3dChk?.addEventListener('change', () => {
    if (visView3dChk.checked) {
      const target = lastNonZeroPitchDeg >= 25 ? lastNonZeroPitchDeg : 55;
      setView3dPitch(target);
      showToast(`3D View (${target}°) · Low battery`);
    } else {
      setView3dPitch(0);
      showToast('Flat 2D view (0°)');
    }
  });
  visTerrain3dChk?.addEventListener('change', () => {
    const enabled = visTerrain3dChk.checked;
    picker.setTerrain3dEnabled(enabled);
    if (enabled) {
      const curPitch = Math.max(map?.getPitch() ?? 0, desiredPitchDeg);
      if (curPitch < 25) {
        setView3dPitch(50, { duration: 400, persist: false });
      }
      showToast(`${get3dElevationMeta().title} enabled`);
    } else {
      showToast('3D Elevation off');
    }
    syncLayersPanelMode();
    saveLayerVisPrefs();
  });
  slider3dPitch?.addEventListener('input', () => {
    const deg = Number(slider3dPitch.value) || 0;
    setView3dPitch(deg, { duration: 120 });
  });
  selectMarinePreset?.addEventListener('change', () => {
    const id = normalizeMarinePresetId(selectMarinePreset.value || 'auto');
    picker.setMarinePreset(id);
    syncMarinePresetVisibility();
    syncLayersPanelMode();
    saveLayerVisPrefs();
    showToast(`Bathymetry: ${selectMarinePreset.options[selectMarinePreset.selectedIndex]?.text ?? id}`);
  });
  let marineSliderTimer: ReturnType<typeof setTimeout> | null = null;
  const applyMarineShaderPatch = (patch: Partial<MarineShaderConfig>, immediate = false) => {
    const run = () => {
      picker.setMarineShaderConfig(patch, { skipAutoTrigger: !patch.autoMode });
      syncMarinePresetVisibility();
      saveLayerVisPrefs();
    };
    if (immediate) {
      if (marineSliderTimer) clearTimeout(marineSliderTimer);
      marineSliderTimer = null;
      run();
    } else {
      if (marineSliderTimer) clearTimeout(marineSliderTimer);
      marineSliderTimer = setTimeout(run, 90);
    }
  };
  selectMarinePalette?.addEventListener('change', () => {
    const pal = (selectMarinePalette.value || 'spectrum') as MarineReliefPaletteId;
    applyMarineShaderPatch({ palette: pal, preset: 'custom', autoMode: false }, true);
  });
  const onCustomColorChange = () => {
    const cur = picker.getMarineShaderConfig().customColors;
    const next: [string, string, string] = [
      colorMarineShallow?.value || cur[0],
      colorMarineMid?.value || cur[1],
      colorMarineDeep?.value || cur[2],
    ];
    applyMarineShaderPatch({ palette: 'custom', customColors: next, preset: 'custom', autoMode: false }, true);
  };
  colorMarineShallow?.addEventListener('input', onCustomColorChange);
  colorMarineMid?.addEventListener('input', onCustomColorChange);
  colorMarineDeep?.addEventListener('input', onCustomColorChange);
  sliderMarineMinDepth?.addEventListener('input', () => {
    const v = Number(sliderMarineMinDepth.value) || 0;
    const maxV = Math.max(v + 5, Number(sliderMarineMaxDepth?.value ?? 60));
    if (sliderMarineMaxDepth) sliderMarineMaxDepth.value = String(maxV);
    applyMarineShaderPatch({ minDepthM: v, maxDepthM: maxV, preset: 'custom', autoMode: false });
  });
  sliderMarineMaxDepth?.addEventListener('input', () => {
    const v = Number(sliderMarineMaxDepth.value) || 60;
    const minV = Math.min(v - 5, Number(sliderMarineMinDepth?.value ?? 0));
    if (sliderMarineMinDepth) sliderMarineMinDepth.value = String(Math.max(0, minV));
    applyMarineShaderPatch({ minDepthM: Math.max(0, minV), maxDepthM: v, preset: 'custom', autoMode: false });
  });
  sliderMarineExag?.addEventListener('input', () => {
    applyMarineShaderPatch({ exaggeration: Number(sliderMarineExag.value) || 9, preset: 'custom', autoMode: false });
  });
  sliderMarine3dExag?.addEventListener('input', () => {
    applyMarineShaderPatch({ terrain3dExag: Number(sliderMarine3dExag.value) || 4 });
  });
  sliderMarineAz?.addEventListener('input', () => {
    applyMarineShaderPatch({ sunAzimuthDeg: Number(sliderMarineAz.value) || 325, preset: 'custom', autoMode: false });
  });
  sliderMarineEl?.addEventListener('input', () => {
    applyMarineShaderPatch({ sunElevationDeg: Number(sliderMarineEl.value) || 22, preset: 'custom', autoMode: false });
  });
  sliderMarineOpacity?.addEventListener('input', () => {
    applyMarineShaderPatch({ opacity: (Number(sliderMarineOpacity.value) || 92) / 100 });
  });
  chkMarineMultidir?.addEventListener('change', () => {
    applyMarineShaderPatch({ multiDir: chkMarineMultidir.checked, preset: 'custom', autoMode: false }, true);
  });
  chkMarineSlopeHi?.addEventListener('change', () => {
    applyMarineShaderPatch({ slopeHighlight: chkMarineSlopeHi.checked, preset: 'custom', autoMode: false }, true);
  });
  sliderMarineSlopeStr?.addEventListener('input', () => {
    applyMarineShaderPatch({ slopeStrength: Number(sliderMarineSlopeStr.value) || 0.85, preset: 'custom', autoMode: false });
  });
  btnMarineResetAuto?.addEventListener('click', () => {
    picker.setMarinePreset('auto');
    syncMarinePresetVisibility();
    syncLayersPanelMode();
    saveLayerVisPrefs();
    showToast('Bathymetry reset to Auto depth');
  });
  marineUnitBtns.forEach((btn) => {
    btn.addEventListener('click', () => {
      const unit: MarineDepthUnit = btn.dataset.marineUnit === 'm' ? 'm' : 'ft';
      picker.setMarineDepthUnit(unit);
      syncMarinePresetVisibility();
      syncElevBandReadouts();
      saveLayerVisPrefs();
      showToast(`Depth units: ${unit === 'ft' ? 'Feet (ft)' : 'Meters (m)'}`);
    });
  });
  const stepSoundingDensity = (delta: -1 | 1) => {
    const cur = normalizeMarineSoundingDensity(picker.getLayerVisibilityState().marineSoundingDensity);
    const curIdx = MARINE_SOUNDING_DENSITY_LEVELS.indexOf(cur);
    const nextIdx = Math.max(0, Math.min(MARINE_SOUNDING_DENSITY_LEVELS.length - 1, curIdx + delta));
    if (nextIdx === curIdx) return;
    const next = MARINE_SOUNDING_DENSITY_LEVELS[nextIdx];
    picker.setMarineSoundingDensity(next);
    syncMarinePresetVisibility();
    saveLayerVisPrefs();
    showToast(`Depth soundings: ${formatMarineSoundingDensityLabel(next)}`);
  };
  btnSoundingDec?.addEventListener('click', () => stepSoundingDensity(-1));
  btnSoundingInc?.addEventListener('click', () => stepSoundingDensity(1));
  visCotChk?.addEventListener('change', () => {
    picker.setLayerVisibility({ cot: visCotChk.checked });
    saveLayerVisPrefs();
  });
  visAoiChk?.addEventListener('change', () => {
    picker.setLayerVisibility({ aoi: visAoiChk.checked });
    syncLayersPanelMode();
    saveLayerVisPrefs();
  });
  btnLayersResetDefaults?.addEventListener('click', () => {
    picker.setTerrain3dEnabled(false);
    setView3dPitch(0, { duration: 250, persist: false });
    const defaultSurface: LandSurfaceMode = picker.hasMountedImageryArchive() ? 'satellite' : 'topo_sun';
    picker.setLayerVisibility({
      landSurface: defaultSurface,
      imagery: defaultSurface === 'satellite',
      imageryOpacity: 0.85,
      terrain: true,
      contours: true,
      land3dExag: 1.6,
      landReliefExag: 2.6,
      landSunElevationDeg: 26,
      landCastShadows: false,
      slopeOverlay: false,
      elevBandOverlay: false,
      elevBandMinM: 0,
      elevBandMaxM: 3500,
      marine: true,
      terrain3d: false,
      view3d: false,
      trails: true,
      streets: true,
      rfClutter: true,
      reliefMode: 'topo_sun',
      marinePreset: 'auto',
      marineDepthUnit: 'ft',
      marineSoundingDensity: 'balanced',
      marineShader: createDefaultMarineShaderConfig(),
      footprints: true,
      cot: true,
      aoi: true,
      hiddenArchives: [],
    });
    syncLayersPanelControls();
    renderLayersPacksList();
    saveLayerVisPrefs();
    showToast('Map layers reset to defaults');
  });

  const setProjection = (mode: 'mercator' | 'globe', targetPitch?: number) => {
    const enable3d = mode === 'globe';
    // Keep Mercator projection so MapLibre renders pitched 3D views cleanly
    map?.setProjection({ type: 'mercator' });
    picker.setTerrain3dEnabled(enable3d);
    const nextPitch = enable3d ? Math.max(0, Math.min(82, targetPitch ?? 55)) : 0;
    setView3dPitch(nextPitch, { duration: enable3d ? 450 : 350 });
    if (visTerrain3dChk) visTerrain3dChk.checked = enable3d;
    syncLayersPanelMode();
  };
  btnGlobe?.addEventListener('click', () => {
    // 1-tap true 3D Topo: when DEM is mounted, enables extruded 3D terrain + camera tilt (0° -> 55° -> 72° -> 0°)
    const hasDem = picker.hasTerrainArchive() || picker.hasMarineArchive();
    const curPitch = Math.max(map?.getPitch() ?? 0, desiredPitchDeg);
    if (curPitch < 25) {
      if (hasDem) {
        if (picker.getEffectiveLandSurface() === 'satellite' && !picker.hasMountedImageryInViewport()) {
          picker.setLayerVisibility({ landSurface: 'topo_sun', terrain: true });
        }
        picker.setTerrain3dEnabled(true);
        if (visTerrain3dChk) visTerrain3dChk.checked = true;
      }
      setView3dPitch(55, { duration: 350 });
      syncLayersPanelControls();
      showToast(hasDem ? `${get3dElevationMeta().title} (55°)` : '3D View (55°)');
    } else if (curPitch < 65) {
      if (hasDem && !picker.isTerrain3dEnabled()) {
        picker.setTerrain3dEnabled(true);
        if (visTerrain3dChk) visTerrain3dChk.checked = true;
      }
      setView3dPitch(72, { duration: 350 });
      syncLayersPanelControls();
      showToast(hasDem ? `${get3dElevationMeta().title} (72°)` : '3D View (72°)');
    } else {
      if (picker.isTerrain3dEnabled()) {
        picker.setTerrain3dEnabled(false);
        if (visTerrain3dChk) visTerrain3dChk.checked = false;
      }
      setView3dPitch(0, { duration: 350 });
      syncLayersPanelControls();
      showToast('Flat 2D view (0°)');
    }
  });

  // Non-overriding GPS Location toggle (never hijacks camera during area selection/download)
  const syncGpsControls = () => {
    if (chkGpsLocation) chkGpsLocation.checked = isGpsEnabled;
    btnLocateMe?.classList.toggle('active', isGpsEnabled);
  };

  const refreshGpsDot = async (recenterOnce: boolean) => {
    try {
      const fix = await nativeBridge.getCurrentPosition();
      if (!isGpsEnabled) return;
      picker.setUserGpsMarker({ lon: fix.lon, lat: fix.lat, accuracyM: fix.accuracyM });
      if (recenterOnce && map) {
        map.flyTo({ center: [fix.lon, fix.lat], zoom: Math.max(map.getZoom(), 11.5) });
        showToast(`Centered on GPS (±${Math.round(fix.accuracyM)} m)`);
      }
    } catch (err) {
      if (recenterOnce) {
        showToast(`GPS unavailable: ${(err as Error).message}`);
      }
    }
  };

  const setGpsEnabled = (enabled: boolean, recenterOnce = false) => {
    if (gpsPollTimer !== null) {
      window.clearInterval(gpsPollTimer);
      gpsPollTimer = null;
    }
    isGpsEnabled = enabled;
    syncGpsControls();
    if (!enabled) {
      picker.setUserGpsMarker(null);
      return;
    }
    if (recenterOnce) showToast('Getting GPS fix…');
    void refreshGpsDot(recenterOnce);
    gpsPollTimer = window.setInterval(() => {
      if (isGpsEnabled) void refreshGpsDot(false);
    }, 6000);
  };

  chkGpsLocation?.addEventListener('change', () => {
    setGpsEnabled(chkGpsLocation.checked, false);
    showToast(chkGpsLocation.checked ? 'My GPS dot enabled (camera unlocked)' : 'My GPS dot disabled');
  });

  // On-demand GPS Locate Me (ZERO silent startup prompt!)
  btnLocateMe?.addEventListener('click', () => {
    setGpsEnabled(true, true);
  });

  // Offline US Gazetteer Search Dropdown
  const syncGazetteerClearBtn = () => {
    if (!btnGazClear || !gazInput) return;
    btnGazClear.hidden = gazInput.value.length === 0;
  };
  const renderGazetteerMatches = (query: string, forceShow = false) => {
    syncGazetteerClearBtn();
    if (!gazResultsEl) return;
    const trimmed = query.trim();
    if (!trimmed && !forceShow) {
      gazResultsEl.hidden = true;
      return;
    }
    const hits = gazetteer.search(trimmed, 8);
    gazResultsEl.innerHTML = hits
      .map(
        (h) =>
          `<li><span>${escapeHtml(h.name)} <small class="meta">(${escapeHtml(h.state)})</small></span>` +
          `<button type="button" data-gaz-id="${escapeHtml(h.id)}">Go</button></li>`,
      )
      .join('');
    gazResultsEl.hidden = hits.length === 0;
    gazResultsEl.querySelectorAll<HTMLButtonElement>('[data-gaz-id]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const match = hits.find((x) => x.id === btn.dataset.gazId);
        if (match) {
          picker.flyToGazetteerEntry(match);
          gazResultsEl.hidden = true;
          if (gazInput) gazInput.value = match.name;
          syncGazetteerClearBtn();
          updateAreaSummary();
          showToast(`Centered on ${match.name}`);
        }
      });
    });
  };
  btnGazClear?.addEventListener('click', () => {
    if (gazInput) {
      gazInput.value = '';
      gazInput.focus();
    }
    if (gazResultsEl) gazResultsEl.hidden = true;
    syncGazetteerClearBtn();
  });
  syncGazetteerClearBtn();
  gazInput?.addEventListener('input', () => renderGazetteerMatches(gazInput.value, false));
  gazInput?.addEventListener('focus', () => renderGazetteerMatches(gazInput.value, true));
  document.addEventListener('click', (evt) => {
    const t = evt.target as Node;
    if (gazResultsEl && !gazResultsEl.contains(t) && t !== gazInput && t !== btnGazClear) {
      gazResultsEl.hidden = true;
    }
  });

  // Draw Polygon / PACE Rings Flow (Interactive Floating Tuner Bars)
  const formatSqMi = (sqMi: number): string => {
    if (sqMi <= 0) return '0 sq mi';
    if (sqMi < 10) return `${sqMi.toFixed(1)} sq mi`;
    return `${Math.round(sqMi).toLocaleString()} sq mi`;
  };

  const formatEstimatedSize = (mb: number): string => {
    if (mb >= 1024) return `Est. ~${(mb / 1024).toFixed(mb >= 10240 ? 1 : 2)} GB`;
    return `Est. ~${Math.max(1, Math.round(mb))} MB`;
  };

  const computeLayerCoreDensity = (): number => {
    const hasTerrain = Boolean((document.getElementById('layer-terrain') as HTMLInputElement | null)?.checked);
    const hasTerrainUhd = Boolean(layerTerrainUhdChk?.checked);
    const hasTrails = Boolean((document.getElementById('layer-trails') as HTMLInputElement | null)?.checked);
    const hasImagery = Boolean((document.getElementById('layer-imagery') as HTMLInputElement | null)?.checked);
    const hasMarine = Boolean((document.getElementById('layer-marine') as HTMLInputElement | null)?.checked);
    const hasMarineUhd = Boolean(layerMarineUhdChk?.checked);
    const hasHam = Boolean((document.getElementById('layer-ham') as HTMLInputElement | null)?.checked);
    const hasStreets = Boolean((document.getElementById('layer-streetzim') as HTMLInputElement | null)?.checked);
    return (
      (hasTerrain ? 0.52 : 0) +
      (hasTerrainUhd ? 1.45 : 0) +
      (hasTrails ? 0.06 : 0) +
      (hasImagery ? 2.4 : 0) +
      (hasMarine ? 0.18 : 0) +
      (hasMarineUhd ? 0.65 : 0) +
      (hasHam ? 0.012 : 0) +
      (hasStreets ? 0.14 : 0)
    );
  };

  const getSelectedLayerProjects = (): ArchiveProjectKind[] => {
    const projects = new Set<ArchiveProjectKind>(mapStoreLayerIdsToProjects(activeStoreLayerIds));
    if ((document.getElementById('layer-terrain') as HTMLInputElement | null)?.checked) projects.add('terrain');
    if ((document.getElementById('layer-trails') as HTMLInputElement | null)?.checked) projects.add('trails');
    if ((document.getElementById('layer-imagery') as HTMLInputElement | null)?.checked) projects.add('imagery');
    if ((document.getElementById('layer-marine') as HTMLInputElement | null)?.checked) projects.add('marinezim');
    if ((document.getElementById('layer-ham') as HTMLInputElement | null)?.checked) projects.add('ham');
    if ((document.getElementById('layer-streetzim') as HTMLInputElement | null)?.checked) projects.add('streetzim');
    if ((document.getElementById('layer-routing') as HTMLInputElement | null)?.checked) projects.add('routing');
    if ((document.getElementById('layer-addresses') as HTMLInputElement | null)?.checked) projects.add('addresses');
    return Array.from(projects);
  };

  const computePaceEstimatedMb = (coreDensityPerSqMi: number): number => {
    if (coreDensityPerSqMi <= 0) return 0;
    const isWideLidar = picker.getPaceLidarScope() === 'wide_25mi';
    const tierMultipliers: Record<'P' | 'A' | 'C' | 'E', number> = {
      P: 1.0,                         // z15-16 core (highest detail)
      A: 0.35,                        // z14-15 inner operational
      C: isWideLidar ? 0.30 : 0.045,  // wide_25mi extends z14-15 1m LiDAR to 25 mi C ring
      E: 0.0045,                      // z8-11 wide overview / corridor
    };
    const enabledRings = [...picker.getPaceRings().filter((r) => r.enabled)].sort((a, b) => a.radiusMi - b.radiusMi);
    let prevR = 0;
    let totalMb = 0;
    for (const ring of enabledRings) {
      const annulusSqMi = Math.max(0, Math.PI * (ring.radiusMi * ring.radiusMi - prevR * prevR));
      prevR = ring.radiusMi;
      const mult = tierMultipliers[ring.id] ?? 0.02;
      totalMb += annulusSqMi * coreDensityPerSqMi * mult;
    }
    return totalMb;
  };

  const computePolygonEstimatedMb = (coreDensityPerSqMi: number): number => {
    if (coreDensityPerSqMi <= 0 || polygonVertices.length < 3) return 0;
    const polySqMi = Math.max(1, computePolygonAreaSqMi(polygonVertices));
    const effectiveDensity = polySqMi <= 100 ? coreDensityPerSqMi * 0.45 : polySqMi <= 2000 ? coreDensityPerSqMi * 0.08 : coreDensityPerSqMi * 0.015;
    return polySqMi * effectiveDensity;
  };

  const computeViewEstimatedMb = (coreDensityPerSqMi: number): number => {
    if (coreDensityPerSqMi <= 0) return 0;
    const b = picker.getBbox();
    const avgLat = (b[1] + b[3]) / 2;
    const widthMi = Math.max(1, Math.abs(b[2] - b[0]) * 69.047 * Math.max(0.1, Math.cos((avgLat * Math.PI) / 180)));
    const heightMi = Math.max(1, Math.abs(b[3] - b[1]) * 69.047);
    const viewSqMi = widthMi * heightMi;
    const effectiveDensity = viewSqMi <= 100 ? coreDensityPerSqMi * 0.45 : viewSqMi <= 2000 ? coreDensityPerSqMi * 0.08 : coreDensityPerSqMi * 0.015;
    return viewSqMi * effectiveDensity;
  };

  interface ActiveAreaTarget {
    kind: 'pace' | 'polygon' | 'view';
    label: string;
    bbox: [number, number, number, number];
    areaSqMi: number;
    estMb: number;
  }

  const getActiveAreaTargets = (): ActiveAreaTarget[] => {
    const coreDensity = computeLayerCoreDensity();
    const targets: ActiveAreaTarget[] = [];
    const paceBbox = picker.getPaceBbox();
    if (paceBbox) {
      const enabled = picker.getPaceRings().filter((r) => r.enabled);
      const radii = enabled.map((r) => `${r.radiusMi}`).join('/');
      targets.push({
        kind: 'pace',
        label: `PACE · ${radii} mi`,
        bbox: paceBbox,
        areaSqMi: computePaceAreaSqMi(enabled),
        estMb: computePaceEstimatedMb(coreDensity),
      });
    }
    const polyBbox = picker.getPolygonBbox();
    if (polyBbox && polygonVertices.length >= 3) {
      targets.push({
        kind: 'polygon',
        label: `Polygon · ${polygonVertices.length} pts`,
        bbox: polyBbox,
        areaSqMi: computePolygonAreaSqMi(polygonVertices),
        estMb: computePolygonEstimatedMb(coreDensity),
      });
    }
    if (targets.length === 0) {
      const b = picker.getBbox();
      const avgLat = (b[1] + b[3]) / 2;
      const widthMi = Math.max(1, Math.abs(b[2] - b[0]) * 69.047 * Math.max(0.1, Math.cos((avgLat * Math.PI) / 180)));
      const heightMi = Math.max(1, Math.abs(b[3] - b[1]) * 69.047);
      targets.push({
        kind: 'view',
        label: 'Current map view',
        bbox: b,
        areaSqMi: widthMi * heightMi,
        estMb: computeViewEstimatedMb(coreDensity),
      });
    }
    return targets;
  };

  const computeEstimatedDownloadMb = (): number => {
    const coreDensityPerSqMi = computeLayerCoreDensity();
    const viewerMb = chkBundleViewer?.checked ? 1.3 : 0;
    if (coreDensityPerSqMi <= 0) {
      return Math.max(1, Math.round(viewerMb));
    }
    const targets = getActiveAreaTargets();
    const sumMb = targets.reduce((acc, t) => acc + t.estMb, 0);
    return Math.max(1, sumMb + viewerMb);
  };

  const renderPaceRingToggles = () => {
    if (!paceRingTogglesEl) return;
    const rings = picker.getPaceRings();
    paceRingTogglesEl.innerHTML = rings
      .map(
        (r) =>
          `<button type="button" class="chip-btn ${r.enabled ? 'active' : ''}" data-pace-ring="${r.id}" style="--chip-color:${r.color};">` +
          `<span class="chip-dot"></span>${r.id} · ${r.radiusMi} mi</button>`,
      )
      .join('');
    paceRingTogglesEl.querySelectorAll<HTMLButtonElement>('[data-pace-ring]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const id = btn.dataset.paceRing as 'P' | 'A' | 'C' | 'E';
        const cur = picker.getPaceRings().find((r) => r.id === id);
        if (!cur) return;
        const enabledCount = picker.getPaceRings().filter((r) => r.enabled).length;
        if (cur.enabled && enabledCount <= 1) {
          showToast('Keep at least one PACE ring enabled');
          return;
        }
        picker.setPaceRing(id, { enabled: !cur.enabled });
        renderPaceRingToggles();
        syncPaceSliderFromState();
        updateAreaSummary();
      });
    });
  };

  const syncPaceSliderFromState = () => {
    const enabled = picker.getPaceRings().filter((r) => r.enabled);
    const outer = enabled.length > 0 ? Math.round(Math.max(...enabled.map((r) => r.radiusMi))) : 100;
    if (paceRadiusSlider) paceRadiusSlider.value = String(Math.min(150, Math.max(2, outer)));
    if (paceRadiusValueEl) paceRadiusValueEl.textContent = `${outer} mi`;
  };

  const updateShareAreaBadge = () => {
    if (!shareActiveAreaBadgeEl) return;
    const pins = picker.getBullseyeLocations();
    const hasPoly = polygonVertices.length >= 3;
    const hasPace = pins.length > 0;
    if (hasPace && hasPoly) {
      shareActiveAreaBadgeEl.textContent = `Sharing: PACE + Polygon (2 areas)`;
    } else if (hasPoly) {
      const sqMi = computePolygonAreaSqMi(polygonVertices);
      shareActiveAreaBadgeEl.textContent = `Sharing: Custom polygon (${polygonVertices.length} pts · ${formatSqMi(sqMi)})`;
    } else if (hasPace) {
      const rings = picker.getPaceRings().filter((r) => r.enabled);
      const sqMi = computePaceAreaSqMi(rings);
      shareActiveAreaBadgeEl.textContent = `Sharing: PACE ${rings.map((r) => `${r.radiusMi}`).join('/')} mi (${formatSqMi(sqMi)})`;
    } else {
      shareActiveAreaBadgeEl.textContent = `Sharing: Current map view (${ACTIVITY_PROFILES[currentProfile].label})`;
    }
  };

  const setMapMode = (mode: 'none' | 'polygon' | 'bullseye') => {
    if (mode !== 'none') {
      setLayersPanelOpen(false);
      // Ensure PACE rings / polygon shapes are visible whenever entering area-selection mode
      if (!picker.getLayerVisibilityState().aoi) {
        picker.setLayerVisibility({ aoi: true });
        syncLayersPanelControls();
        saveLayerVisPrefs();
      }
    }
    mapInteractionMode = mode;
    document.body.classList.toggle('tuner-open', mode !== 'none');
    if (mapModeChip) mapModeChip.hidden = true;
    if (paceTunerBar) paceTunerBar.hidden = mode !== 'bullseye';
    if (polygonTunerBar) polygonTunerBar.hidden = mode !== 'polygon';
    if (mode === 'bullseye') {
      renderPaceRingToggles();
      syncPaceSliderFromState();
      updateAreaSummary();
    } else if (mode === 'polygon') {
      updateAreaSummary();
    }
    syncOffroadTiltHudVisibility();
  };

  const renderSelectedAreaPills = () => {
    if (!selectedAreasListEl) return;
    const pins = picker.getBullseyeLocations();
    const hasPace = pins.length > 0;
    const hasPoly = polygonVertices.length >= 3;
    if (!hasPace && !hasPoly) {
      selectedAreasListEl.innerHTML = '';
      selectedAreasListEl.hidden = true;
      return;
    }
    const pills: string[] = [];
    if (hasPace) {
      const enabled = picker.getPaceRings().filter((r) => r.enabled);
      const radiiList = enabled.map((r) => `${r.radiusMi}`).join('/');
      pills.push(
        `<span class="area-pill pace">` +
        `<button type="button" class="area-pill-edit" data-edit-area="pace"><span class="chip-dot" style="--chip-color:#22c55e;"></span>PACE · ${escapeHtml(radiiList)} mi</button>` +
        `<button type="button" class="area-pill-remove" data-remove-area="pace" aria-label="Remove PACE rings">×</button>` +
        `</span>`,
      );
    }
    if (hasPoly) {
      pills.push(
        `<span class="area-pill polygon">` +
        `<button type="button" class="area-pill-edit" data-edit-area="polygon"><span class="chip-dot" style="--chip-color:#f2b234;"></span>Polygon · ${polygonVertices.length} pts</button>` +
        `<button type="button" class="area-pill-remove" data-remove-area="polygon" aria-label="Remove custom polygon">×</button>` +
        `</span>`,
      );
    }
    selectedAreasListEl.innerHTML = pills.join('');
    selectedAreasListEl.hidden = false;

    selectedAreasListEl.querySelectorAll<HTMLButtonElement>('[data-edit-area]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const kind = btn.dataset.editArea;
        openSheet(null);
        if (kind === 'pace') {
          setMapMode('bullseye');
          picker.fitToBullseye();
        } else if (kind === 'polygon') {
          setMapMode('polygon');
        }
      });
    });
    selectedAreasListEl.querySelectorAll<HTMLButtonElement>('[data-remove-area]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const kind = btn.dataset.removeArea;
        if (kind === 'pace') {
          picker.clearBullseyePins();
          showToast('Removed PACE rings');
        } else if (kind === 'polygon') {
          polygonVertices = [];
          polygonHistory = [];
          picker.clearPolygon();
          showToast('Removed custom polygon');
        }
        updateAreaSummary();
      });
    });
  };

  const updateAreaSummary = () => {
    const coreDensity = computeLayerCoreDensity();
    const viewerMb = chkBundleViewer?.checked ? 1.3 : 0;
    const estLabel = formatEstimatedSize(computeEstimatedDownloadMb());
    const pins = picker.getBullseyeLocations();
    const hasPace = pins.length > 0;
    const hasPoly = polygonVertices.length >= 3;

    if (sizeEstimateEl) sizeEstimateEl.textContent = estLabel;
    if (paceTunerEstEl) paceTunerEstEl.textContent = formatEstimatedSize(Math.max(1, computePaceEstimatedMb(coreDensity) + viewerMb));
    if (polygonTunerEstEl) {
      polygonTunerEstEl.textContent = hasPoly
        ? formatEstimatedSize(Math.max(1, computePolygonEstimatedMb(coreDensity) + viewerMb))
        : 'Est. —';
    }
    if (btnPolyUndo) btnPolyUndo.disabled = polygonHistory.length === 0 && polygonVertices.length === 0;
    if (btnPolyUse) btnPolyUse.disabled = !hasPoly;
    if (btnAddBullseye) btnAddBullseye.textContent = hasPace ? 'Adjust PACE Rings' : 'PACE Rings';
    if (btnDrawPolygon) btnDrawPolygon.textContent = hasPoly ? 'Adjust Polygon' : 'Draw Polygon';

    if (hasPace && hasPoly) {
      const enabled = picker.getPaceRings().filter((r) => r.enabled);
      const outerMi = enabled.length > 0 ? Math.max(...enabled.map((r) => r.radiusMi)) : 0;
      const paceSqMi = computePaceAreaSqMi(enabled);
      const polySqMi = computePolygonAreaSqMi(polygonVertices);
      const combinedSqMi = paceSqMi + polySqMi;
      const radiiList = enabled.map((r) => `${r.radiusMi}`).join('/');
      const delHint = polygonVertices.length > 3 ? ' · tap corner to delete' : '';
      if (areaSummaryEl) {
        areaSummaryEl.textContent = `Downloading BOTH areas: PACE (${radiiList} mi · ${formatSqMi(paceSqMi)}) + Polygon (${polygonVertices.length} pts · ${formatSqMi(polySqMi)}) — combined ~${formatSqMi(combinedSqMi)}.`;
      }
      if (paceTunerStatsEl) {
        paceTunerStatsEl.textContent = `Outer: ${outerMi} mi · ${formatSqMi(paceSqMi)}\u00a0· +Polygon included`;
      }
      if (polygonTunerStatsEl) {
        polygonTunerStatsEl.textContent = `${polygonVertices.length} corners · ${formatSqMi(polySqMi)}${delHint}\u00a0· +PACE included`;
      }
      if (btnDownloadArea) btnDownloadArea.textContent = 'Download Both Areas (PACE + Polygon)';
    } else if (hasPoly) {
      const sqMi = computePolygonAreaSqMi(polygonVertices);
      const delHint = polygonVertices.length > 3 ? ' · tap corner to delete' : '';
      if (areaSummaryEl) areaSummaryEl.textContent = `Custom polygon (${polygonVertices.length} pts · ${formatSqMi(sqMi)}). Add PACE Rings to include both.`;
      if (polygonTunerStatsEl) polygonTunerStatsEl.textContent = `${polygonVertices.length} corners · ${formatSqMi(sqMi)}${delHint}`;
      if (btnDownloadArea) btnDownloadArea.textContent = 'Download Polygon Area';
    } else if (polygonVertices.length > 0) {
      if (polygonTunerStatsEl) polygonTunerStatsEl.textContent = `${polygonVertices.length} corner${polygonVertices.length === 1 ? '' : 's'} placed (need at least 3)`;
      if (areaSummaryEl) areaSummaryEl.textContent = `Drawing polygon (${polygonVertices.length}/3+ corners)…`;
      if (btnDownloadArea) btnDownloadArea.textContent = hasPace ? 'Download PACE Area' : 'Download Current View';
    } else if (hasPace) {
      const enabled = picker.getPaceRings().filter((r) => r.enabled);
      const outerMi = enabled.length > 0 ? Math.max(...enabled.map((r) => r.radiusMi)) : 0;
      const sqMi = computePaceAreaSqMi(enabled);
      const radiiList = enabled.map((r) => `${r.radiusMi}`).join('/');
      const lidarNote = picker.getPaceLidarScope() === 'wide_25mi' ? ' · 1m LiDAR 25 mi' : ' · 1m LiDAR 5 mi';
      if (areaSummaryEl) {
        areaSummaryEl.textContent = `PACE rings: ${radiiList} mi (${formatSqMi(sqMi)})${lidarNote} at ${pins[0].lat.toFixed(3)}, ${pins[0].lon.toFixed(3)}. Add Polygon to include both.`;
      }
      if (paceTunerStatsEl) {
        paceTunerStatsEl.textContent = `Outer: ${outerMi} mi · ${formatSqMi(sqMi)}${lidarNote}`;
      }
      if (btnDownloadArea) btnDownloadArea.textContent = 'Download PACE Area';
    } else {
      const b = picker.getBbox();
      if (areaSummaryEl) {
        areaSummaryEl.textContent = `Active view: ${b[1].toFixed(2)}°N to ${b[3].toFixed(2)}°N, ${b[0].toFixed(2)}°E to ${b[2].toFixed(2)}°E`;
      }
      if (polygonTunerStatsEl) polygonTunerStatsEl.textContent = '0 corners placed (need at least 3)';
      if (btnDownloadArea) btnDownloadArea.textContent = 'Download Current View';
    }
    renderSelectedAreaPills();
    updateShareAreaBadge();
    layerStoreCtrl?.notifyMapOrAreaChanged();
  };

  const updateSizeEstimate = () => {
    const estLabel = formatEstimatedSize(computeEstimatedDownloadMb());
    if (sizeEstimateEl) sizeEstimateEl.textContent = estLabel;
    if (paceTunerEstEl) paceTunerEstEl.textContent = estLabel;
    if (polygonTunerEstEl && polygonVertices.length >= 3) polygonTunerEstEl.textContent = estLabel;
  };

  const pushPolygonHistory = () => {
    polygonHistory.push(polygonVertices.map(([lo, la]) => [lo, la]));
    if (polygonHistory.length > 30) polygonHistory.shift();
  };

  const applyPolygonSubMode = (sub: 'sculpt' | 'tap') => {
    polygonSubMode = sub;
    btnPolyModeSculpt?.classList.toggle('active', sub === 'sculpt');
    btnPolyModeTap?.classList.toggle('active', sub === 'tap');
    if (polygonTunerTitleEl) {
      polygonTunerTitleEl.textContent =
        sub === 'sculpt'
          ? 'Box & Sculpt · Drag corners or + edges'
          : 'Tap to Plot · Tap map for custom corners';
    }
  };

  btnPolyModeSculpt?.addEventListener('click', () => {
    applyPolygonSubMode('sculpt');
    if (polygonVertices.length < 3) {
      pushPolygonHistory();
      polygonVertices = picker.createStarterBoxForView();
      updateAreaSummary();
    }
    showToast('Drag corners or pull + edges to add points');
  });
  btnPolyModeTap?.addEventListener('click', () => {
    applyPolygonSubMode('tap');
    showToast('Tap anywhere on map to drop corners');
  });

  btnDrawPolygon?.addEventListener('click', () => {
    // Allow PACE rings and Polygon to coexist so users can outline a corridor AND a basecamp ring set
    if (polygonVertices.length < 3) {
      polygonHistory = [];
      applyPolygonSubMode('sculpt');
      polygonVertices = picker.createStarterBoxForView();
    }
    openSheet(null);
    setMapMode('polygon');
    showToast(
      picker.getBullseyeLocations().length > 0
        ? 'Adjust Polygon (PACE rings also kept)'
        : 'Drag corners or pull + edges · Tap corner to delete',
    );
  });
  btnPolyUndo?.addEventListener('click', () => {
    if (polygonHistory.length > 0) {
      polygonVertices = polygonHistory.pop() ?? [];
    } else {
      polygonVertices.pop();
    }
    picker.setDraftPolygonVertices(polygonVertices);
    updateAreaSummary();
  });
  btnPolyClear?.addEventListener('click', () => {
    if (polygonVertices.length > 0) pushPolygonHistory();
    polygonVertices = [];
    picker.clearPolygon();
    updateAreaSummary();
  });
  btnPolyUse?.addEventListener('click', () => {
    setMapMode('none');
    updateAreaSummary();
    openSheet('maps');
  });

  btnMapModeDone?.addEventListener('click', () => {
    setMapMode('none');
    updateAreaSummary();
    openSheet('maps');
  });
  btnMapModeClear?.addEventListener('click', () => {
    polygonVertices = [];
    picker.clearPolygon();
    picker.clearBullseyePins();
    setMapMode('none');
    updateAreaSummary();
  });

  btnAddBullseye?.addEventListener('click', () => {
    // Allow PACE rings and Polygon to coexist so users can combine basecamp rings + trail corridor
    if (picker.getBullseyeLocations().length === 0) {
      const c = map?.getCenter() ?? { lng: -113.0263, lat: 37.2982 };
      picker.setBullseyePin({
        role: 'primary',
        name: 'PACE Center',
        lon: c.lng,
        lat: c.lat,
      });
    }
    openSheet(null);
    setMapMode('bullseye');
    picker.fitToBullseye();
    showToast(
      polygonVertices.length >= 3
        ? 'Adjust PACE rings (Polygon also kept)'
        : 'Drag center pin or adjust rings below',
    );
  });

  document.querySelectorAll<HTMLButtonElement>('[data-pace-preset]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const preset = btn.dataset.pacePreset as PacePresetId;
      document.querySelectorAll<HTMLButtonElement>('[data-pace-preset]').forEach((b) => {
        b.classList.toggle('active', b === btn);
      });
      picker.applyPacePreset(preset);
      renderPaceRingToggles();
      syncPaceSliderFromState();
      updateAreaSummary();
    });
  });

  paceRadiusSlider?.addEventListener('input', () => {
    const val = Number(paceRadiusSlider.value);
    if (paceRadiusValueEl) paceRadiusValueEl.textContent = `${val} mi`;
    document.querySelectorAll<HTMLButtonElement>('[data-pace-preset]').forEach((b) => b.classList.remove('active'));
    picker.scalePaceRings(val);
    renderPaceRingToggles();
    updateAreaSummary();
  });
  paceRadiusSlider?.addEventListener('change', () => {
    picker.fitToBullseye();
  });

  btnPaceClear?.addEventListener('click', () => {
    picker.clearBullseyePins();
    setMapMode('none');
    updateAreaSummary();
    showToast('PACE rings cleared');
  });
  paceLidarBtns.forEach((btn) => {
    btn.addEventListener('click', () => {
      const scope = btn.dataset.paceLidar === 'wide_25mi' ? 'wide_25mi' : 'core_5mi';
      picker.setPaceLidarScope(scope);
      paceLidarBtns.forEach((b) => b.classList.toggle('active', b === btn));
      updateAreaSummary();
      showToast(scope === 'wide_25mi' ? '1m LiDAR extended to 25 mi C ring' : '1m LiDAR set to inner 5 mi rings');
    });
  });
  btnPaceUse?.addEventListener('click', () => {
    setMapMode('none');
    updateAreaSummary();
    openSheet('maps');
  });

  btnClearArea?.addEventListener('click', () => {
    polygonVertices = [];
    picker.clearPolygon();
    picker.clearBullseyePins();
    setMapMode('none');
    updateAreaSummary();
    showToast('Selection cleared');
  });

  const layerBindings: Array<[string, ArchiveProjectKind | null, StoreLayerId[]]> = [
    ['layer-terrain', 'terrain', ['terrain_base', 'terrain_lidar']],
    ['layer-trails', 'trails', ['trails_fed', 'trails_osm']],
    ['layer-imagery', 'imagery', ['imagery']],
    ['layer-marine', 'marinezim', ['marine_charts', 'marine_bathy']],
    ['layer-ham', 'ham', ['ham']],
    ['layer-streetzim', 'streetzim', ['streetzim']],
    ['layer-routing', 'routing', ['routing']],
    ['layer-addresses', 'addresses', ['addresses']],
  ];
  for (const [elId, kind, mappedStoreIds] of layerBindings) {
    const el = document.getElementById(elId) as HTMLInputElement | null;
    el?.addEventListener('change', () => {
      if (kind) picker.toggleLayer(kind, el.checked);
      for (const sid of mappedStoreIds) {
        if (el.checked) activeStoreLayerIds.add(sid);
        else activeStoreLayerIds.delete(sid);
      }
      if (elId === 'layer-marine' && layerMarineUhdWrap) {
        layerMarineUhdWrap.hidden = !el.checked;
        if (!el.checked && layerMarineUhdChk?.checked) {
          layerMarineUhdChk.checked = false;
          activeStoreLayerIds.delete('marine_s102_uhd');
          picker.setPaceMarineUhdEnabled(false);
        }
      }
      updateSizeEstimate();
    });
  }
  layerMarineUhdChk?.addEventListener('change', () => {
    if (layerMarineUhdChk.checked) activeStoreLayerIds.add('marine_s102_uhd');
    else activeStoreLayerIds.delete('marine_s102_uhd');
    picker.setPaceMarineUhdEnabled(layerMarineUhdChk.checked);
    updateSizeEstimate();
  });
  layerTerrainUhdChk?.addEventListener('change', () => {
    if (layerTerrainUhdChk.checked) activeStoreLayerIds.add('terrain_uhd');
    else activeStoreLayerIds.delete('terrain_uhd');
    picker.setPaceTerrainUhdEnabled(layerTerrainUhdChk.checked);
    updateSizeEstimate();
  });
  chkBundleViewer?.addEventListener('change', () => {
    picker.setBundleViewer(chkBundleViewer.checked);
    updateSizeEstimate();
  });

  const updateSetupBannerVisibility = () => {
    if (!setupBannerEl) return;
    const hasWorld = picker.hasOfflineWorldBasemap();
    const shouldHide = hasWorld || setupBannerDismissed || isStrictOfflineAirGap();
    setupBannerEl.hidden = shouldHide;
  };

  const isBundledArchive = (archiveId: string, filename: string): boolean => {
    const low = `${archiveId} ${filename}`.toLowerCase();
    return low.includes('nosignal_basemap_world');
  };

  window.addEventListener('offline', () => {
    if (picker.hasOfflineWorldBasemap()) {
      void picker.setBasemapMode('offline');
      syncLayersBasemapButtons();
      showToast('Offline — switched to built-in World Base Map');
    }
  });

  const isUiPackArchive = (arch: { isUiPack?: boolean; filename?: string }): boolean => {
    if (arch.isUiPack) return true;
    const fn = String(arch.filename ?? '').toLowerCase();
    return fn.startsWith('nosignal_ui_') || fn.startsWith('openmapzim_viewer') || fn.startsWith('nosignal_viewer');
  };

  let activeUiPackOverlayEl: HTMLElement | null = null;
  const closeMountedUiPackOverlay = () => {
    if (!activeUiPackOverlayEl) return;
    activeUiPackOverlayEl.remove();
    activeUiPackOverlayEl = null;
  };

  const openMountedUiPack = async (archiveId: string, title?: string) => {
    if (!loopbackBaseUrl) {
      showToast('Local tile server not ready yet');
      return;
    }
    const baseUiUrl = `${loopbackBaseUrl.replace(/\/+$/, '')}/ui/${encodeURIComponent(archiveId)}/`;
    // If the UI pack ships a declarative ui-profile.json, offer instant profile install;
    // otherwise launch the full offline web UI inside an escapable full-screen overlay iframe
    // so Capacitor mobile users never lose the native shell or Back control.
    try {
      const profResp = await fetch(`${baseUiUrl}ui-profile.json`, { headers: { Accept: 'application/json' } });
      if (profResp.ok) {
        const text = await profResp.text();
        const uiRes = await customUiStore.installFromInput(text);
        if (uiRes.ok) {
          applyProfile(uiRes.installed.id);
          renderCustomUiLists();
          showToast(`Applied UI pack "${uiRes.installed.profile.name}"`);
        }
      }
    } catch {
      // Optional declarative ui-profile.json; standalone HTML UI ZIMs open directly below.
    }
    closeMountedUiPackOverlay();
    const isOled = document.body.classList.contains('theme-oled') || document.body.classList.contains('theme-red-light');
    const overlay = document.createElement('div');
    overlay.id = 'ui-pack-overlay';
    overlay.setAttribute('role', 'dialog');
    overlay.setAttribute('aria-modal', 'true');
    overlay.setAttribute('aria-label', title || archiveId);
    overlay.style.cssText = [
      'position:fixed',
      'inset:0',
      'z-index:2000',
      'display:flex',
      'flex-direction:column',
      `background:${isOled ? '#000000' : '#0a0e12'}`,
    ].join(';');

    const header = document.createElement('div');
    header.style.cssText = [
      'display:flex',
      'align-items:center',
      'justify-content:space-between',
      'gap:10px',
      'padding:calc(var(--safe-top, 0px) + 8px) calc(var(--safe-right, 0px) + 12px) 8px calc(var(--safe-left, 0px) + 12px)',
      `background:${isOled ? '#000000' : '#11181c'}`,
      `border-bottom:1px solid ${isOled ? '#7f1d1d' : 'rgba(148,175,200,0.22)'}`,
      `color:${isOled ? '#fca5a5' : '#e8eef4'}`,
      'flex-shrink:0',
    ].join(';');

    const backBtn = document.createElement('button');
    backBtn.type = 'button';
    backBtn.className = 'btn';
    backBtn.textContent = '← Back to NoSignalMaps';
    backBtn.style.cssText = 'min-height:44px;padding:0 12px;font-size:13px;font-weight:700;white-space:nowrap;';
    backBtn.addEventListener('click', closeMountedUiPackOverlay);

    const titleSpan = document.createElement('span');
    titleSpan.textContent = title || archiveId;
    titleSpan.style.cssText = 'font-size:13px;font-weight:700;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1;text-align:right;';

    header.appendChild(backBtn);
    header.appendChild(titleSpan);

    const frame = document.createElement('iframe');
    frame.src = baseUiUrl;
    frame.title = title || archiveId;
    frame.setAttribute('allow', 'geolocation');
    frame.style.cssText = 'flex:1;width:100%;border:0;background:#0a0e12;';

    overlay.appendChild(header);
    overlay.appendChild(frame);
    document.body.appendChild(overlay);
    activeUiPackOverlayEl = overlay;

    const onEsc = (ev: KeyboardEvent) => {
      if (ev.key === 'Escape') {
        closeMountedUiPackOverlay();
        window.removeEventListener('keydown', onEsc);
      }
    };
    window.addEventListener('keydown', onEsc);
    showToast(`Opened ${title || archiveId}`);
  };

  const renderOfflineArchives = async () => {
    if (!listEl) return;
    if (nativeBridge.isNative) {
      registeredArchives = await nativeBridge.getRegisteredArchives().catch(() => registeredArchives);
    }
    const uiArchives = registeredArchives.filter((a) => isUiPackArchive(a));
    if (uiPacksWrapEl && uiPacksListEl) {
      if (uiArchives.length === 0) {
        uiPacksWrapEl.hidden = true;
        uiPacksListEl.innerHTML = '';
      } else {
        uiPacksWrapEl.hidden = false;
        uiPacksListEl.innerHTML = uiArchives
          .map(
            (u) =>
              `<li>` +
              `<div style="min-width:0;flex:1;"><strong style="display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(u.title || u.filename)}</strong>` +
              `<span class="meta telemetry-num">${formatBytesCompact(u.sizeBytes)} · Swappable UI Pack</span></div>` +
              `<button type="button" class="btn primary" style="min-height:36px;padding:0 10px;font-size:12px;white-space:nowrap;" data-open-ui-zim="${escapeHtml(u.archiveId)}">Open UI</button>` +
              `</li>`,
          )
          .join('');
        uiPacksListEl.querySelectorAll<HTMLButtonElement>('[data-open-ui-zim]').forEach((btn) => {
          btn.addEventListener('click', () => {
            const id = btn.dataset.openUiZim;
            if (!id) return;
            const found = uiArchives.find((a) => a.archiveId === id);
            void openMountedUiPack(id, found?.title || found?.filename);
          });
        });
      }
    }

    const items: Array<{
      id: string;
      title: string;
      filename: string;
      sizeBytes: number;
      bounds?: [number, number, number, number];
      tileCount?: number;
      tiers: string[];
      tierZooms?: Record<string, [number, number]>;
      isUiPack?: boolean;
      isNative: boolean;
    }> = registeredArchives.map((a) => ({
      id: a.archiveId,
      title: a.title || a.filename,
      filename: a.filename,
      sizeBytes: a.sizeBytes,
      bounds: a.bounds,
      tileCount: a.tileCount,
      tiers: a.tiers,
      tierZooms: a.tierZooms,
      isUiPack: isUiPackArchive(a),
      isNative: true,
    }));

    if (items.length === 0) {
      const missions = await catalog.listMissions();
      for (const m of missions) {
        items.push({
          id: m.id,
          title: m.missionName,
          filename: m.filename,
          sizeBytes: m.sizeBytes,
          bounds: m.bounds,
          tiers: [],
          isNative: false,
        });
      }
    }

    const nonBundled = items.filter((m) => !isBundledArchive(m.id, m.filename));
    const sliceItems = nonBundled.filter((m) => m.filename.toLowerCase().includes('_slice_'));
    const totalDownloadedBytes = nonBundled.reduce((acc, m) => acc + (m.sizeBytes || 0), 0);
    if (offlineStorageSummaryEl) {
      const hasBuiltIn = items.some((m) => isBundledArchive(m.id, m.filename));
      offlineStorageSummaryEl.textContent = nonBundled.length === 0
        ? hasBuiltIn ? '0 downloaded areas · Built-In World ready' : '0 offline areas'
        : `${nonBundled.length} downloaded area${nonBundled.length === 1 ? '' : 's'} · ${formatBytesCompact(totalDownloadedBytes)}${sliceItems.length > 0 ? ` (${sliceItems.length} slice${sliceItems.length === 1 ? '' : 's'})` : ''}`;
    }
    if (btnClearSlices) {
      btnClearSlices.hidden = sliceItems.length === 0;
      btnClearSlices.textContent = `Clear Slices (${sliceItems.length})`;
    }

    if (items.length === 0) {
      listEl.innerHTML = '<li style="justify-content:center;color:var(--muted);">No high-detail maps downloaded yet.</li>';
      return;
    }

    listEl.innerHTML = items
      .map((m) => {
        const builtIn = isBundledArchive(m.id, m.filename);
        const isSlice = m.filename.toLowerCase().includes('_slice_');
        const kindBadge = builtIn ? ' · <strong>Built-In</strong>' : isSlice ? ' · <strong>Slice</strong>' : ' · Full';
        const parts: string[] = [formatBytesCompact(m.sizeBytes)];
        if (m.tierZooms?.['terrain-lidar']) {
          const [z0, z1] = m.tierZooms['terrain-lidar'];
          parts.push(`1m LiDAR z${z0}–${z1}`);
        } else if (m.tiers.includes('terrain-lidar')) {
          parts.push('1m LiDAR');
        }
        if (m.tiers.includes('terrain-base')) parts.push('30m');
        if (m.tiers.includes('imagery')) parts.push('Imagery');
        if (m.tiers.includes('streets')) parts.push('Streets');
        if (m.tiers.includes('rf-clutter')) parts.push('RF Clutter');
        if (m.isUiPack) parts.push('UI Pack');
        if (typeof m.tileCount === 'number' && m.tileCount > 0) {
          parts.push(`${m.tileCount.toLocaleString()} tiles`);
        }
        const primaryActionBtn = m.isUiPack
          ? `<button type="button" class="btn primary" style="min-height:34px;padding:0 8px;font-size:12px;white-space:nowrap;" data-open-ui-zim="${escapeHtml(m.id)}">Open UI</button>`
          : `<button type="button" class="btn" style="min-height:34px;padding:0 8px;font-size:12px;" data-view-zim="${escapeHtml(m.id)}">View</button>`;
        return (
          `<li>` +
          `<div style="min-width:0;flex:1;"><strong style="display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(m.title)}</strong>` +
          `<span class="meta telemetry-num">${parts.join(' · ')}${kindBadge}</span></div>` +
          `<div class="row" style="gap:4px;flex-wrap:nowrap;">` +
          primaryActionBtn +
          `<button type="button" class="btn" style="min-height:34px;padding:0 8px;font-size:12px;" data-share-zim="${escapeHtml(m.filename)}">Share</button>` +
          `${m.isNative && !builtIn ? `<button type="button" class="btn" style="min-height:34px;padding:0 8px;font-size:12px;" data-del-zim="${escapeHtml(m.id)}">Del</button>` : ''}` +
          `</div></li>`
        );
      })
      .join('');

    listEl.querySelectorAll<HTMLButtonElement>('[data-open-ui-zim]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const id = btn.dataset.openUiZim;
        if (!id) return;
        const target = items.find((x) => x.id === id);
        void openMountedUiPack(id, target?.title || target?.filename);
      });
    });
    listEl.querySelectorAll<HTMLButtonElement>('[data-view-zim]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const target = items.find((x) => x.id === btn.dataset.viewZim);
        if (!target || !map) return;
        const arch = registeredArchives.find((a) => a.archiveId === target.id);
        if (arch && isWorldBasemapArchive(arch)) {
          void picker.setBasemapMode('offline');
          syncLayersBasemapButtons();
          map.flyTo({ center: [-98, 39], zoom: 3.5 });
        } else if (target.bounds && (target.bounds[2] - target.bounds[0]) < 180) {
          map.fitBounds([[target.bounds[0], target.bounds[1]], [target.bounds[2], target.bounds[3]]], { padding: 36, duration: 500, maxZoom: 13 });
        } else {
          const fallbackBox = picker.getPaceBbox() ?? picker.getPolygonBbox();
          if (fallbackBox) {
            map.fitBounds([[fallbackBox[0], fallbackBox[1]], [fallbackBox[2], fallbackBox[3]]], { padding: 36, duration: 500, maxZoom: 12 });
          } else {
            map.flyTo({ center: [-113.0263, 37.2982], zoom: 8.5, duration: 500 });
          }
        }
        openSheet(null);
      });
    });
    listEl.querySelectorAll<HTMLButtonElement>('[data-share-zim]').forEach((btn) => {
      btn.addEventListener('click', () => openSheet('share'));
    });
    listEl.querySelectorAll<HTMLButtonElement>('[data-del-zim]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const id = btn.dataset.delZim;
        if (!id) return;
        const ok = await nativeBridge.deleteDownloadedArchive(id);
        if (ok) {
          picker.unmountLoopbackArchive(id);
          renderLayersPacksList();
          await renderOfflineArchives();
          updateSetupBannerVisibility();
          showToast('Deleted offline map');
        }
      });
    });
  };

  interface ActiveSliceSpecPayload {
    paceCenter?: { lon: number; lat: number };
    paceRings?: Array<{ id: string; radiusMi: number; minZoom: number; maxZoom: number }>;
    polygon?: Array<[number, number]>;
    bbox: [number, number, number, number];
    labelSuffix: string;
    slugHash: string;
  }

  const buildActiveSliceSpec = (): ActiveSliceSpecPayload => {
    const pins = picker.getBullseyeLocations();
    const enabledRings = picker.getPaceRings().filter((r) => r.enabled);
    const hasPace = pins.length > 0 && enabledRings.length > 0;
    const hasPoly = polygonVertices.length >= 3;
    const bbox = picker.getCombinedBbox();
    let labelSuffix = 'Area Slice';
    if (hasPace && hasPoly) {
      labelSuffix = 'PACE+Poly Slice';
    } else if (hasPace) {
      const outer = Math.round(Math.max(...enabledRings.map((r) => r.radiusMi)));
      labelSuffix = `${outer}mi PACE Slice`;
    } else if (hasPoly) {
      labelSuffix = `${polygonVertices.length}pt Poly Slice`;
    }
    const sig = JSON.stringify([
      hasPace ? [Number(pins[0].lon.toFixed(3)), Number(pins[0].lat.toFixed(3)), enabledRings.map((r) => `${r.id}${r.radiusMi}`)] : null,
      hasPoly ? polygonVertices.map(([lo, la]) => [Number(lo.toFixed(3)), Number(la.toFixed(3))]) : null,
      bbox.map((n) => Number(n.toFixed(3))),
    ]);
    let hash = 2166136261;
    for (let i = 0; i < sig.length; i++) {
      hash ^= sig.charCodeAt(i);
      hash = Math.imul(hash, 16777619);
    }
    const slugHash = (hash >>> 0).toString(16).slice(0, 8);
    return {
      paceCenter: hasPace ? { lon: pins[0].lon, lat: pins[0].lat } : undefined,
      paceRings: hasPace
        ? enabledRings.map((r) => ({ id: r.id, radiusMi: r.radiusMi, minZoom: r.minZoom, maxZoom: r.maxZoom }))
        : undefined,
      polygon: hasPoly ? polygonVertices.map(([lo, la]) => [lo, la]) : undefined,
      bbox,
      labelSuffix,
      slugHash,
    };
  };

  const makeSliceFilename = (originalFilename: string, slugHash: string): string => {
    const stem = originalFilename.replace(/\.zim$/i, '').replace(/[^A-Za-z0-9._-]/g, '_');
    return `${stem}_slice_${slugHash}.zim`;
  };

  const formatTransportBadge = (transportPath: string | undefined, fallbackLabel: string): string => {
    const tp = String(transportPath ?? '').trim().toLowerCase();
    if (tp === 'iroh_direct' || tp === 'direct') return 'Iroh Direct';
    if (tp === 'iroh_relay' || tp === 'relay') return 'Iroh Relay';
    if (tp === 'iroh_p2p' || tp === 'p2p') return 'Iroh P2P';
    if (tp === 'lan_direct' || tp === 'lan') return 'LAN Direct';
    return fallbackLabel;
  };

  const pollActiveDownloadJob = async (
    jobId: string,
    effectiveFilename: string,
    title: string,
    showProgress: (pct: number, label: string, telemetry?: { bytesPerSec?: number; sourceLabel?: string }) => void,
    tierLabel: string,
    isSlice: boolean,
  ): Promise<{ ok: boolean; error?: string; mountedFilename: string }> => {
    let missingPolls = 0;
    let lastBytes = 0;
    let lastSampleMs = Date.now();
    let ewmaBytesPerSec = 0;
    // P2-6: No arbitrary 5-minute poll cap — keep polling while status is active
    // (`queued`, `starting`, `running`, `downloading`, `downloading_index`) and always honor Cancel.
    while (true) {
      if (downloadQueueCancelled) {
        await nativeBridge.cancelDownload(jobId).catch(() => false);
        updateMobileLiveDownloadPill({ active: false });
        return { ok: false, error: 'Download cancelled', mountedFilename: effectiveFilename };
      }
      await new Promise((r) => window.setTimeout(r, 500));
      if (downloadQueueCancelled) {
        await nativeBridge.cancelDownload(jobId).catch(() => false);
        updateMobileLiveDownloadPill({ active: false });
        return { ok: false, error: 'Download cancelled', mountedFilename: effectiveFilename };
      }
      const st = await nativeBridge.getDownloadStatus(jobId);
      if (!st || !st.state) {
        missingPolls += 1;
        if (missingPolls >= 60) {
          updateMobileLiveDownloadPill({ active: false });
          return { ok: false, error: 'Download status unavailable', mountedFilename: effectiveFilename };
        }
        continue;
      }
      missingPolls = 0;
      const nowMs = Date.now();
      const dtSec = Math.max(0.1, (nowMs - lastSampleMs) / 1000);
      const curBytes = Math.max(0, st.bytesWritten || 0);
      if (curBytes > lastBytes) {
        const instRate = (curBytes - lastBytes) / dtSec;
        ewmaBytesPerSec = ewmaBytesPerSec > 0 ? ewmaBytesPerSec * 0.65 + instRate * 0.35 : instRate;
        lastBytes = curBytes;
        lastSampleMs = nowMs;
      }
      const badge = formatTransportBadge(st.transportPath, tierLabel);
      const srcTag = resolveSourceKind(badge).text;
      if (st.state === 'queued' || st.state === 'starting') {
        showProgress(3, `${srcTag} · connecting (${title})…`, { bytesPerSec: 0, sourceLabel: badge });
      } else if (st.state === 'downloading_index') {
        showProgress(
          5,
          isSlice
            ? `${srcTag} · planning area slice (${title})…`
            : `${srcTag} · tile index (${effectiveFilename})…`,
          { bytesPerSec: ewmaBytesPerSec, sourceLabel: badge },
        );
      } else if (st.state === 'downloading' || st.state === 'running') {
        const pct = st.totalBytes > 0 ? Math.round((curBytes / st.totalBytes) * 100) : 15;
        const speedStr = formatTransferSpeed(ewmaBytesPerSec);
        const verb = isSlice ? 'slicing ' : '';
        showProgress(
          pct,
          `${srcTag} · ${speedStr} · ${verb}${title} ${pct}% (${formatBytesCompact(curBytes)})`,
          { bytesPerSec: ewmaBytesPerSec, sourceLabel: badge },
        );
      } else if (st.state === 'completed') {
        updateMobileLiveDownloadPill({ active: false });
        return { ok: true, mountedFilename: effectiveFilename };
      } else if (st.state === 'cancelled') {
        updateMobileLiveDownloadPill({ active: false });
        return { ok: false, error: 'Download cancelled', mountedFilename: effectiveFilename };
      } else if (st.state === 'failed') {
        updateMobileLiveDownloadPill({ active: false });
        return { ok: false, error: st.error ?? 'Download failed', mountedFilename: effectiveFilename };
      }
    }
  };

  const executeSingleDownloadAttempt = async (
    jobId: string,
    targetUrl: string,
    filename: string,
    idxUrl: string | undefined,
    title: string,
    showProgress: (pct: number, label: string) => void,
    tierLabel: string,
    rangeSlice?: ActiveSliceSpecPayload,
    requiresUnmetered?: boolean,
  ): Promise<{ ok: boolean; error?: string; mountedFilename: string }> => {
    const isSlice = Boolean(rangeSlice && idxUrl);
    const effectiveFilename = isSlice && rangeSlice ? makeSliceFilename(filename, rangeSlice.slugHash) : filename;
    if (isSlice && rangeSlice && idxUrl) {
      showProgress(2, `${tierLabel}: fetching tile index for ${title}…`);
      await nativeBridge.startRangeSliceDownload({
        id: jobId,
        url: targetUrl,
        idxUrl,
        sliceFilename: effectiveFilename,
        sliceTitle: `${title} · ${rangeSlice.labelSuffix}`,
        paceCenter: rangeSlice.paceCenter,
        paceRings: rangeSlice.paceRings,
        polygon: rangeSlice.polygon,
        bbox: rangeSlice.bbox,
        ...(requiresUnmetered ? { requiresUnmetered: true } : {}),
      });
    } else {
      showProgress(2, `${tierLabel}: fetching ${title}…`);
      await nativeBridge.startBackgroundDownload({
        id: jobId,
        url: targetUrl,
        filename,
        idxUrl,
        ...(requiresUnmetered ? { requiresUnmetered: true } : {}),
      });
    }
    return pollActiveDownloadJob(jobId, effectiveFilename, title, showProgress, tierLabel, isSlice);
  };

  const executeMeshBlobPullAttempt = async (
    jobId: string,
    pack: RemoteCatalogPack,
    meshSeeds: Array<{ endpointId: string; relayUrl?: string; directAddrs?: string[] }>,
    showProgress: (pct: number, label: string) => void,
  ): Promise<{ ok: boolean; error?: string; mountedFilename: string }> => {
    if (!pack.blake3Root || meshSeeds.length === 0) {
      return { ok: false, error: 'Missing BLAKE3 root or mesh seeds', mountedFilename: pack.filename };
    }
    showProgress(2, `Iroh P2P: connecting to mesh swarm for ${pack.title}…`);
    try {
      const nodeStatus = await nativeBridge.startMeshNode('default');
      renderMeshStatus(nodeStatus);
    } catch {
      // Proceed — pullMeshBlob ensures the embedded mesh node natively
    }
    try {
      const started = await nativeBridge.pullMeshBlob({
        id: jobId,
        blake3Root: pack.blake3Root,
        filename: pack.filename,
        sizeBytes: pack.sizeBytes ?? 0,
        meshSeeds,
      });
      if (started.status.startsWith('unsupported') || started.status === 'failed') {
        return { ok: false, error: `Iroh P2P pull unavailable (${started.status})`, mountedFilename: pack.filename };
      }
      return pollActiveDownloadJob(started.id || jobId, pack.filename, pack.title, showProgress, 'Iroh P2P', false);
    } catch (err) {
      return {
        ok: false,
        error: err instanceof Error ? err.message : String(err),
        mountedFilename: pack.filename,
      };
    }
  };

  const downloadAndMountPack = async (
    pack: RemoteCatalogPack,
    opts?: { isSetupBanner?: boolean; rangeSlice?: ActiveSliceSpecPayload; requiresUnmetered?: boolean },
  ): Promise<boolean> => {
    const showProgress = (
      pct: number,
      label: string,
      telemetry?: { bytesPerSec?: number; sourceLabel?: string },
    ) => {
      const clamped = Math.max(0, Math.min(100, pct));
      if (opts?.isSetupBanner) {
        if (setupProgressTrack) setupProgressTrack.hidden = false;
        if (setupProgressFill) setupProgressFill.style.width = `${clamped}%`;
        if (setupBannerSubEl) setupBannerSubEl.textContent = label;
      }
      if (mapsDownloadStatusEl) {
        mapsDownloadStatusEl.hidden = false;
        mapsDownloadStatusEl.textContent = label;
      }
      if (mapsProgressTrack) mapsProgressTrack.hidden = false;
      if (mapsProgressFill) mapsProgressFill.style.width = `${clamped}%`;
      if (telemetry || clamped > 0) {
        updateMobileLiveDownloadPill({
          active: clamped < 100,
          pct: clamped,
          bytesPerSec: telemetry?.bytesPerSec ?? 0,
          sourceLabel: telemetry?.sourceLabel ?? label,
        });
      }
    };

    downloadQueueCancelled = false;
    isDownloadRunning = true;
    if (btnMapsCancelDownload) btnMapsCancelDownload.hidden = false;

    try {
      if (!nativeBridge.isNative) {
        showProgress(0, `Web preview: native app required to save ${pack.filename}`);
        showToast('Open in the mobile app to download offline .zim maps');
        return false;
      }

      const jobBase = `dl_${pack.filename.replace(/[^A-Za-z0-9._-]/g, '_')}`;
      const sortedMirrors = [...(activeSeedBootstrap?.httpMirrors ?? [])].sort((a, b) => a.priority - b.priority);

      const seenUrls = new Set<string>();
      const lanCandidates: Array<{ tierLabel: string; url: string; idxUrl?: string }> = [];
      const pushLan = (url: string, idxUrl?: string) => {
        if (!isValidDownloadUrl(url) || seenUrls.has(url)) return;
        seenUrls.add(url);
        lanCandidates.push({ tierLabel: 'LAN Direct', url, idxUrl });
      };

      // Tier 1: Local LAN Direct — prioritize explicitly configured LAN/cross-VLAN server, pack URL, & discovered servers
      const discoveredBases = new Set(
        discoveredLanServers
          .filter((srv) => !srv.authRequired)
          .map((srv) => srv.baseUrl.replace(/\/+$/, '')),
      );
      const savedLanBase = getMapServerUrl().trim().replace(/\/+$/, '');
      if (isValidDownloadUrl(pack.url) && isLocalOrLanUrl(pack.url)) {
        pushLan(pack.url, pack.idxUrl ?? undefined);
      }
      if (
        savedLanBase &&
        savedLanBase !== DEFAULT_MAP_SERVER_URL &&
        (isLocalOrLanUrl(savedLanBase) || discoveredBases.has(savedLanBase))
      ) {
        pushLan(
          `${savedLanBase}/downloads/${pack.filename}`,
          pack.idxUrl === null ? undefined : `${savedLanBase}/downloads/${pack.filename}.idx`,
        );
      }
      for (const base of discoveredBases) {
        pushLan(
          `${base}/downloads/${pack.filename}`,
          pack.idxUrl === null ? undefined : `${base}/downloads/${pack.filename}.idx`,
        );
      }

      let succeeded = false;
      let mountedFilename = pack.filename;
      let lastError = 'Download failed';

      for (let i = 0; i < lanCandidates.length; i++) {
        if (downloadQueueCancelled) break;
        const c = lanCandidates[i];
        const res = await executeSingleDownloadAttempt(
          `${jobBase}_lan${i}`,
          c.url,
          pack.filename,
          c.idxUrl,
          pack.title,
          showProgress,
          c.tierLabel,
          opts?.rangeSlice,
          opts?.requiresUnmetered,
        );
        if (res.ok) {
          succeeded = true;
          mountedFilename = res.mountedFilename;
          break;
        }
        lastError = res.error ?? lastError;
      }

      // Off-LAN Tiers: Direct HTTPS R2 / Public Mirrors + Iroh QUIC P2P Swarm fallback.
      // When explicit HTTPS mirrors / pack.url exist, prefer direct HTTPS R2 first (fast edge +
      // zero cold-start Iroh Local Network prompt on iOS) and fall back to Iroh P2P if mirrors fail.
      const publicCandidates = buildPublicHttpMirrorCandidates(pack, sortedMirrors, seenUrls);
      const meshSeeds = (activeSeedBootstrap?.meshSeeds ?? [])
        .filter((s) => Boolean(s.endpointId && s.endpointId.trim()))
        .map((s) => ({
          endpointId: s.endpointId.trim(),
          relayUrl: s.relayUrl,
          directAddrs: s.directAddrs,
        }));
      const offLanOrder = resolveOffLanDownloadOrder({
        hasPublicHttpCandidates: publicCandidates.length > 0,
        hasMeshSeeds: meshSeeds.length > 0,
        hasBlake3Root: Boolean(pack.blake3Root),
        isRangeSlice: Boolean(opts?.rangeSlice),
      });

      for (const tier of offLanOrder) {
        if (succeeded || downloadQueueCancelled) break;
        if (tier === 'http_mirror') {
          for (let i = 0; i < publicCandidates.length; i++) {
            if (downloadQueueCancelled) break;
            const c = publicCandidates[i];
            const res = await executeSingleDownloadAttempt(
              `${jobBase}_pub${i}`,
              c.url,
              pack.filename,
              c.idxUrl,
              pack.title,
              showProgress,
              c.tierLabel,
              opts?.rangeSlice,
              opts?.requiresUnmetered,
            );
            if (res.ok) {
              succeeded = true;
              mountedFilename = res.mountedFilename;
              break;
            }
            lastError = res.error ?? lastError;
          }
        } else if (tier === 'iroh_p2p') {
          const p2pRes = await executeMeshBlobPullAttempt(
            `${jobBase}_iroh`,
            pack,
            meshSeeds,
            showProgress,
          );
          if (p2pRes.ok) {
            succeeded = true;
            mountedFilename = p2pRes.mountedFilename;
          } else {
            lastError = p2pRes.error ?? lastError;
          }
        }
      }

      // Tier 4: Private R2 Seed-Gate Lease (short-lived Ed25519-signed single-object GET)
      if (!succeeded && !downloadQueueCancelled && activeSeedBootstrap?.seedGate && pack.blake3Root) {
        showProgress(3, `Requesting private R2 lease for ${pack.title}…`);
        const inviteToken = (seedInviteTokenInput?.value ?? '').trim() || undefined;
        const relayUrl = activeSeedBootstrap.meshSeeds.find((s) => s.relayUrl)?.relayUrl;
        const lease = await nativeBridge.requestSeedGateLease({
          seedGateUrl: activeSeedBootstrap.seedGate.url,
          filename: pack.filename,
          blake3Root: pack.blake3Root,
          inviteToken,
          relayUrl,
        });
        if (lease.status === 'granted' && lease.presignedUrl) {
          const res = await executeSingleDownloadAttempt(
            `${jobBase}_sg`,
            lease.presignedUrl,
            pack.filename,
            pack.idxUrl ?? undefined,
            pack.title,
            showProgress,
            'Seed-Gate R2',
            opts?.rangeSlice,
            opts?.requiresUnmetered,
          );
          if (res.ok) {
            succeeded = true;
            mountedFilename = res.mountedFilename;
          } else {
            lastError = res.error ?? lastError;
          }
        } else if (lease.status === 'swarm_healthy' && !opts?.rangeSlice && lease.activePeers.length > 0) {
          const leaseSeeds = lease.activePeers.map((s) => ({
            endpointId: s.endpointId,
            relayUrl: s.relayUrl,
            directAddrs: s.directAddrs,
          }));
          const retryP2p = await executeMeshBlobPullAttempt(`${jobBase}_iroh2`, pack, leaseSeeds, showProgress);
          if (retryP2p.ok) {
            succeeded = true;
            mountedFilename = retryP2p.mountedFilename;
          } else {
            lastError = retryP2p.error ?? lastError;
          }
        } else if (lease.message) {
          lastError = lease.message;
        }
      }

      if (downloadQueueCancelled) {
        showProgress(0, 'Download cancelled');
        return false;
      }
      if (!succeeded) {
        const displayErr = savedLanBase ? formatLanServerError(savedLanBase, lastError) : lastError;
        showProgress(0, displayErr);
        showToast(displayErr, 4000);
        return false;
      }

      showProgress(100, `Mounted ${pack.title}`);
      const archList = await nativeBridge.getRegisteredArchives();
      registeredArchives = archList;
      const mounted = archList.find((a) => a.filename === mountedFilename) ?? archList.find((a) => a.filename === pack.filename);
      if (mounted && loopbackBaseUrl) {
        picker.mountLoopbackArchive(loopbackBaseUrl, mounted);
        renderLayersPacksList();
        if (isWorldBasemapArchive(mounted)) {
          await picker.setBasemapMode('offline');
          syncLayersBasemapButtons();
          const tileCountStr = mounted.tileCount ? `${mounted.tileCount.toLocaleString()} tiles` : 'ready';
          showToast(`Offline World Base Map ready (${tileCountStr})`, 3600);
        } else {
          const focusBox = opts?.rangeSlice?.bbox
            ?? (mounted.bounds && (mounted.bounds[2] - mounted.bounds[0]) < 180 ? mounted.bounds : undefined);
          if (focusBox) {
            focusCameraOnMountedArea(
              focusBox,
              opts?.rangeSlice?.paceCenter ? [opts.rangeSlice.paceCenter.lon, opts.rangeSlice.paceCenter.lat] : undefined,
              Boolean(opts?.rangeSlice),
            );
          }
          showToast(`${mounted.title} mounted (${formatBytesCompact(mounted.sizeBytes)})`, 3600);
        }
      }
      await renderOfflineArchives();
      updateSetupBannerVisibility();
      if (opts?.isSetupBanner && setupProgressTrack) setupProgressTrack.hidden = true;
      if (mapsProgressTrack) mapsProgressTrack.hidden = true;
      updateMobileLiveDownloadPill({ active: false });
      return true;
    } catch (err) {
      const msg = (err as Error).message;
      showProgress(0, `Error: ${msg}`);
      showToast(`Download failed: ${msg}`, 3600);
      return false;
    } finally {
      isDownloadRunning = false;
      if (btnMapsCancelDownload) btnMapsCancelDownload.hidden = true;
    }
  };

  const focusCameraOnMountedArea = (
    focusBox: [number, number, number, number],
    preferredCenter?: [number, number],
    isSliceMount = false,
  ) => {
    if (!map || focusBox[2] - focusBox[0] >= 180) return;
    if (isSliceMount) {
      // Hide draft amber/red AOI shapes after a slice mounts so fresh terrain relief renders cleanly.
      picker.setLayerVisibility({ aoi: false });
      syncLayersPanelControls();
      saveLayerVisPrefs();
      if (activeTab === 'maps') openSheet(null);
    }
    const cam = map.cameraForBounds(
      [[focusBox[0], focusBox[1]], [focusBox[2], focusBox[3]]],
      { padding: 36, maxZoom: 12 },
    );
    const computedZoom = cam?.zoom ?? 9;
    // Terrain base starts at z8; if wide PACE/polygon box fits below z9.5, zoom into core at z10.5.
    if (computedZoom < 9.5) {
      const pacePins = picker.getBullseyeLocations();
      const center: [number, number] = preferredCenter
        ?? (pacePins.length > 0
          ? [pacePins[0].lon, pacePins[0].lat]
          : [(focusBox[0] + focusBox[2]) / 2, (focusBox[1] + focusBox[3]) / 2]);
      map.flyTo({ center, zoom: 10.5, duration: 500 });
    } else {
      map.fitBounds([[focusBox[0], focusBox[1]], [focusBox[2], focusBox[3]]], { padding: 36, duration: 500, maxZoom: 12 });
    }
  };

  const renderCatalogBrowseView = () => {
    if (!mapsCatalogListEl) return;
    const center = map?.getCenter() ?? { lng: -113.0263, lat: 37.2982 };
    const browse = filterAndPaginateRemoteCatalog(rawDiscoveredPacks, {
      category: catalogFilterCategory,
      query: catalogSearchQuery,
      center: { lat: center.lat, lng: center.lng },
      limit: catalogVisibleLimit,
    });
    discoveredRemotePacks = browse.allMapPacks;
    syncMarineUhdIndicators();

    if (browse.allMapPacks.length === 0) {
      if (mapsCatalogControlsEl) mapsCatalogControlsEl.hidden = true;
      if (mapsCatalogPagerEl) {
        mapsCatalogPagerEl.hidden = true;
        mapsCatalogPagerEl.innerHTML = '';
      }
      mapsCatalogListEl.innerHTML = browse.hiddenKnowledgeCount > 0
        ? `<li style="justify-content:center;color:var(--muted);">No map packs found (${browse.hiddenKnowledgeCount} knowledge archive${browse.hiddenKnowledgeCount === 1 ? '' : 's'} hidden).</li>`
        : '<li style="justify-content:center;color:var(--muted);">No maps found at this server yet.</li>';
      return;
    }

    if (mapsCatalogControlsEl) mapsCatalogControlsEl.hidden = false;
    if (mapsCatalogSearchEl && mapsCatalogSearchEl.placeholder !== `Search ${browse.allMapPacks.length} packs (e.g. routing, Utah, Zion)…`) {
      mapsCatalogSearchEl.placeholder = `Search ${browse.allMapPacks.length} packs (e.g. routing, Utah, Zion)…`;
    }

    if (mapsCatalogFiltersEl) {
      const visibleChips = CATALOG_FILTER_CHIPS.filter(
        (c) => c.id === 'all' || c.id === catalogFilterCategory || (browse.categoryCounts[c.id] ?? 0) > 0,
      );
      mapsCatalogFiltersEl.innerHTML = visibleChips
        .map((c) => {
          const count = browse.categoryCounts[c.id] ?? 0;
          const active = c.id === catalogFilterCategory;
          return (
            `<button type="button" class="chip-btn${active ? ' active' : ''}" data-catalog-cat="${escapeHtml(c.id)}" aria-pressed="${active ? 'true' : 'false'}">` +
            `${escapeHtml(c.label)} <span class="meta telemetry-num">(${count})</span>` +
            `</button>`
          );
        })
        .join('');
      mapsCatalogFiltersEl.querySelectorAll<HTMLButtonElement>('[data-catalog-cat]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const cat = btn.dataset.catalogCat as CatalogFilterCategoryId | undefined;
          if (!cat) return;
          catalogFilterCategory = cat;
          catalogVisibleLimit = DEFAULT_CATALOG_PAGE_SIZE;
          renderCatalogBrowseView();
        });
      });
    }

    if (mapsCatalogMetaEl) {
      const catLabel = catalogFilterCategory === 'all' ? 'packs' : `${getCatalogProjectLabel(catalogFilterCategory)} packs`;
      const queryPart = catalogSearchQuery.trim() ? ` matching “${catalogSearchQuery.trim()}”` : '';
      mapsCatalogMetaEl.textContent = browse.filtered.length === 0
        ? `0 ${catLabel}${queryPart}`
        : `Showing ${browse.visible.length} of ${browse.filtered.length} ${catLabel}${queryPart}`;
    }

    if (browse.visible.length === 0) {
      mapsCatalogListEl.innerHTML =
        `<li style="justify-content:center;color:var(--muted);">No matching packs. Try clearing your search or switching category.</li>`;
    } else {
      mapsCatalogListEl.innerHTML = browse.visible
        .map((p) => {
          const projectLabel = getCatalogProjectLabel(p.project);
          const sizeLabel = p.sizeBytes ? formatBytesCompact(p.sizeBytes) : projectLabel;
          return (
            `<li data-catalog-project="${escapeHtml(p.project)}" data-catalog-file="${escapeHtml(p.filename)}">` +
            `<div style="min-width:0;flex:1;"><strong style="display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(p.title)}</strong>` +
            `<span class="meta telemetry-num">${escapeHtml(projectLabel)} · ${escapeHtml(sizeLabel)}</span></div>` +
            `<button type="button" class="btn primary" style="min-height:44px;padding:0 12px;font-size:12px;" data-remote-dl="${escapeHtml(p.filename)}">Get</button>` +
            `</li>`
          );
        })
        .join('');
      mapsCatalogListEl.querySelectorAll<HTMLButtonElement>('[data-remote-dl]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const target = browse.allMapPacks.find((x) => x.filename === btn.dataset.remoteDl);
          if (target) void downloadAndMountPack(target);
        });
      });
    }

    if (mapsCatalogPagerEl) {
      if (browse.hasMore) {
        const nextStep = Math.min(DEFAULT_CATALOG_PAGE_SIZE, browse.remainingCount);
        mapsCatalogPagerEl.hidden = false;
        mapsCatalogPagerEl.innerHTML =
          `<button type="button" id="btn-catalog-show-more" class="btn" style="flex:1;">Show ${nextStep} more</button>` +
          `<button type="button" id="btn-catalog-show-all" class="btn" style="flex:1;">Show all (${browse.filtered.length})</button>`;
        mapsCatalogPagerEl.querySelector<HTMLButtonElement>('#btn-catalog-show-more')?.addEventListener('click', () => {
          catalogVisibleLimit += DEFAULT_CATALOG_PAGE_SIZE;
          renderCatalogBrowseView();
        });
        mapsCatalogPagerEl.querySelector<HTMLButtonElement>('#btn-catalog-show-all')?.addEventListener('click', () => {
          catalogVisibleLimit = browse.filtered.length;
          renderCatalogBrowseView();
        });
      } else {
        mapsCatalogPagerEl.hidden = true;
        mapsCatalogPagerEl.innerHTML = '';
      }
    }
  };

  mapsCatalogSearchEl?.addEventListener('input', () => {
    catalogSearchQuery = mapsCatalogSearchEl.value;
    catalogVisibleLimit = DEFAULT_CATALOG_PAGE_SIZE;
    renderCatalogBrowseView();
  });

  const renderDiscoveredMaps = (packs: RemoteCatalogPack[]) => {
    rawDiscoveredPacks = packs.map(normalizeRemoteCatalogPack);
    catalogVisibleLimit = DEFAULT_CATALOG_PAGE_SIZE;
    renderCatalogBrowseView();
  };

  const loadMapsFromServer = async (urlRaw?: string): Promise<RemoteCatalogPack[]> => {
    const serverUrl = urlRaw ? urlRaw.trim().replace(/\/+$/, '') : getMapServerUrl();
    setMapServerUrl(serverUrl);
    if (mapsDownloadStatusEl) {
      mapsDownloadStatusEl.hidden = false;
      mapsDownloadStatusEl.textContent = `Loading catalog from ${serverUrl}…`;
    }
    const packs = await nativeBridge.fetchRemoteCatalog(serverUrl);
    renderDiscoveredMaps(packs);
    const sorted = [...packs].filter((p) => p.project !== 'knowledge');
    if (mapsDownloadStatusEl) {
      const hiddenCount = packs.length - sorted.length;
      mapsDownloadStatusEl.textContent = hiddenCount > 0
        ? `Found ${sorted.length} offline map packs (${hiddenCount} non-map archive${hiddenCount === 1 ? '' : 's'} hidden).`
        : `Found ${sorted.length} offline map packs.`;
    }
    return sorted;
  };

  const renderDiscoveredServers = (servers: DiscoveredLanServer[]) => {
    discoveredLanServers = servers;
    if (!mapsDiscoveredServersEl) return;
    if (servers.length === 0) {
      mapsDiscoveredServersEl.innerHTML = '';
      mapsDiscoveredServersEl.hidden = true;
      return;
    }
    mapsDiscoveredServersEl.innerHTML = servers
      .map((s) => {
        const meta = s.authRequired
          ? 'Mesh Node · Auth'
          : typeof s.packCount === 'number'
            ? `${s.packCount} maps`
            : s.kind === 'bonjour'
              ? 'Bonjour'
              : 'LAN';
        return (
          `<button type="button" class="server-chip ${s.authRequired ? 'auth' : ''}" data-lan-url="${escapeHtml(s.baseUrl)}" data-lan-auth="${s.authRequired ? '1' : '0'}">` +
          `<span class="chip-dot" style="--chip-color:${s.authRequired ? '#f59e0b' : '#22c55e'};"></span>` +
          `<span>${escapeHtml(s.host)}:${s.port}</span>` +
          `<span class="meta">${escapeHtml(meta)}</span>` +
          `</button>`
        );
      })
      .join('');
    mapsDiscoveredServersEl.hidden = false;
    mapsDiscoveredServersEl.querySelectorAll<HTMLButtonElement>('[data-lan-url]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const url = btn.dataset.lanUrl;
        const authReq = btn.dataset.lanAuth === '1';
        if (!url) return;
        setMapServerUrl(url);
        if (authReq) {
          if (mapsDownloadStatusEl) {
            mapsDownloadStatusEl.hidden = false;
            mapsDownloadStatusEl.textContent = `Selected ${url} (API auth required). Expose /downloads/ or enter your web downloads URL to browse maps.`;
          }
          showToast('Node requires auth — enter web downloads URL');
          return;
        }
        try {
          const packs = await loadMapsFromServer(url);
          showToast(`Loaded ${packs.length} maps from ${url}`);
        } catch {
          showToast('Selected server unreachable');
        }
      });
    });
  };

  const runLanServerScan = async (triggerBtn?: HTMLButtonElement | null) => {
    const prevText = triggerBtn?.textContent ?? 'Scan LAN';
    if (triggerBtn) {
      triggerBtn.disabled = true;
      triggerBtn.textContent = 'Scanning…';
    }
    if (mapsDownloadStatusEl) {
      mapsDownloadStatusEl.hidden = false;
      mapsDownloadStatusEl.textContent = 'Scanning local Wi-Fi (Bonjour + LAN)…';
    }
    try {
      if (!nativeBridge.isNative) {
        if (mapsDownloadStatusEl) {
          mapsDownloadStatusEl.textContent = 'LAN discovery requires the mobile app.';
        }
        showToast('Open in the mobile app to scan LAN servers');
        return;
      }
      const servers = await nativeBridge.discoverLanServers(3.5);
      renderDiscoveredServers(servers);
      if (servers.length === 0) {
        if (mapsDownloadStatusEl) {
          mapsDownloadStatusEl.textContent = isAndroidPlatform()
            ? 'No LAN NoSignalMesh servers found. Ensure Wi-Fi is connected to your local network and tap Scan LAN again.'
            : 'No LAN NoSignalMesh servers found. If iOS just asked for Local Network permission, tap Allow and tap Scan LAN once more.';
        }
        showToast('No LAN NoSignalMesh servers found');
        return;
      }
      const downloadable = servers.filter((s) => !s.authRequired && (s.kind === 'catalog' || s.kind === 'downloads' || s.kind === 'mesh_node'));
      if (downloadable.length === 1) {
        const chosen = downloadable[0];
        setMapServerUrl(chosen.baseUrl);
        const packs = await loadMapsFromServer(chosen.baseUrl).catch(() => [] as RemoteCatalogPack[]);
        showToast(`Connected to ${chosen.host}:${chosen.port} (${packs.length} maps)`);
      } else if (downloadable.length > 1) {
        if (mapsDownloadStatusEl) {
          mapsDownloadStatusEl.textContent = `Found ${servers.length} servers — tap one above to load its maps.`;
        }
        showToast(`Found ${servers.length} LAN servers`);
      } else {
        const first = servers[0];
        setMapServerUrl(first.baseUrl);
        if (mapsDownloadStatusEl) {
          mapsDownloadStatusEl.textContent = first.authRequired
            ? `Found NoSignalMesh node at ${first.host}:${first.port} (API auth required). Enter your web/HTTPS downloads URL or expose /downloads/ on LAN.`
            : `Found ${servers.length} LAN service${servers.length === 1 ? '' : 's'} — tap above to select.`;
        }
        showToast(`Found node at ${first.host}:${first.port}`);
      }
    } catch {
      if (mapsDownloadStatusEl) {
        mapsDownloadStatusEl.textContent = isAndroidPlatform()
          ? 'LAN scan failed. Check Wi-Fi connection and Nearby Wi-Fi permission.'
          : 'LAN scan failed. Check Local Network permission in Settings.';
      }
      showToast('LAN scan failed');
    } finally {
      if (triggerBtn) {
        triggerBtn.disabled = false;
        triggerBtn.textContent = prevText;
      }
    }
  };

  const renderSeedBootstrapSummary = (bootstrap: SeedNetworkBootstrap | null) => {
    activeSeedBootstrap = bootstrap;
    if (!bootstrap) {
      if (mapsSeedSummaryEl) mapsSeedSummaryEl.hidden = true;
      if (seedNetworkStatusEl) {
        seedNetworkStatusEl.textContent = 'Not synced · Tap Refresh Seed Network to fetch signed bootstrap config.';
        seedNetworkStatusEl.classList.add('warn');
      }
      return;
    }
    const seedCount = bootstrap.meshSeeds.length;
    const mirrorCount = bootstrap.httpMirrors.length;
    const sgLabel = bootstrap.seedGate
      ? bootstrap.seedGate.requiresToken ? 'R2 Seed-Gate (token)' : 'R2 Seed-Gate'
      : 'no Seed-Gate';
    const summary = `Seed Network (${bootstrap.channel}) seq #${bootstrap.catalogSeq} · ${seedCount} mesh seed${seedCount === 1 ? '' : 's'} · ${mirrorCount} mirror${mirrorCount === 1 ? '' : 's'} · ${sgLabel}`;
    if (mapsSeedSummaryEl) {
      mapsSeedSummaryEl.hidden = false;
      mapsSeedSummaryEl.textContent = summary;
    }
    if (seedNetworkStatusEl) {
      seedNetworkStatusEl.textContent = `Verified Ed25519 · ${summary}`;
      seedNetworkStatusEl.classList.remove('warn');
    }
  };

  const applyVerifiedSeedBootstrap = (bootstrap: SeedNetworkBootstrap) => {
    renderSeedBootstrapSummary(bootstrap);
    if (bootstrap.transferPolicy) {
      allowR2OnMeteredPolicy = Boolean(bootstrap.transferPolicy.allow_r2_for_metered);
      evaluateMeteredState();
    }
    if (bootstrap.clientVersions && !appUpdateDismissed && appUpdateBannerEl) {
      const ua = navigator.userAgent || '';
      const isAndroid = /android/i.test(ua);
      const policy = isAndroid
        ? bootstrap.clientVersions.map_android
        : bootstrap.clientVersions.map_ios;
      const status = evaluateAppUpdateStatus(CURRENT_APP_VERSION, policy);
      if (status.updateAvailable || status.upgradeRecommended || status.upgradeRequired) {
        if (appUpdateTitleEl) {
          appUpdateTitleEl.textContent = status.upgradeRequired
            ? `Required Update (${status.currentVersion} → ${status.latestVersion ?? 'latest'})`
            : `NoSignalMaps Update Available (${status.currentVersion} → ${status.latestVersion ?? 'latest'})`;
        }
        if (appUpdateSubEl) {
          appUpdateSubEl.textContent =
            status.notes ||
            (status.upgradeRequired
              ? 'Offline maps & LAN P2P remain available. Update to use R2 Seed-Gate.'
              : 'Tap Update App for the latest performance and sync fixes.');
        }
        if (appUpdateLinkEl && status.releaseUrl) {
          appUpdateLinkEl.href = status.releaseUrl;
        }
        appUpdateBannerEl.hidden = false;
      }
    }
  };

  let inflightBackgroundBootstrapRefresh: Promise<RemoteCatalogPack[]> | null = null;

  const refreshSeedBootstrapInBackground = (): Promise<RemoteCatalogPack[]> => {
    if (!nativeBridge.isNative || isStrictOfflineAirGap()) {
      return Promise.resolve([]);
    }
    if (inflightBackgroundBootstrapRefresh) {
      return inflightBackgroundBootstrapRefresh;
    }
    const bootstrapUrl = (seedBootstrapUrlInput?.value ?? '').trim() || SEED_CHANNEL_URLS.prod;
    const customPubkey = (seedPubkeyInput?.value ?? '').trim();
    const isOfficialBootstrapUrl = /^https:\/\/bootstrap\.nosignalmaps\.com\//i.test(bootstrapUrl);
    const trustedPubkeyHex = customPubkey || (isOfficialBootstrapUrl ? OFFICIAL_BOOTSTRAP_PUBKEY_HEX : undefined);
    inflightBackgroundBootstrapRefresh = (async () => {
      try {
        const res = await nativeBridge.fetchSeedBootstrap({ bootstrapUrl, trustedPubkeyHex });
        applyVerifiedSeedBootstrap(res.bootstrap);
        let packs = res.catalogPacks;
        if (packs.length === 0 && res.bootstrap.httpMirrors.length > 0) {
          const sorted = [...res.bootstrap.httpMirrors].sort((a, b) => a.priority - b.priority);
          for (const m of sorted) {
            packs = await nativeBridge.fetchRemoteCatalog(m.url).catch(() => []);
            if (packs.length > 0) break;
          }
        }
        if (packs.length > 0 && discoveredRemotePacks.length === 0) {
          renderDiscoveredMaps(packs);
        }
        return packs;
      } catch {
        // Silent background refresh — stay gracefully on cached bootstrap when offline/airplane mode.
        return [];
      } finally {
        inflightBackgroundBootstrapRefresh = null;
      }
    })();
    return inflightBackgroundBootstrapRefresh;
  };

  const syncSeedNetwork = async (triggerBtn?: HTMLButtonElement | null): Promise<RemoteCatalogPack[]> => {
    if (isStrictOfflineAirGap()) {
      if (mapsDownloadStatusEl) {
        mapsDownloadStatusEl.hidden = false;
        mapsDownloadStatusEl.textContent = 'Strict Air-Gap active · Enable Allow Online Features in More to sync Seed Network.';
      }
      showToast('Strict Air-Gap active · Enable Allow Online Features in More');
      return [];
    }
    const prevText = triggerBtn?.textContent ?? 'Sync Seed';
    if (triggerBtn) {
      triggerBtn.disabled = true;
      triggerBtn.textContent = 'Syncing…';
    }
    const bootstrapUrl = (seedBootstrapUrlInput?.value ?? '').trim() || SEED_CHANNEL_URLS.prod;
    const customPubkey = (seedPubkeyInput?.value ?? '').trim();
    const isOfficialBootstrapUrl = /^https:\/\/bootstrap\.nosignalmaps\.com\//i.test(bootstrapUrl);
    const trustedPubkeyHex = customPubkey || (isOfficialBootstrapUrl ? OFFICIAL_BOOTSTRAP_PUBKEY_HEX : undefined);
    try { localStorage.setItem(SEED_URL_STORAGE_KEY, bootstrapUrl); } catch { /* ignore */ }
    if (customPubkey) {
      try { localStorage.setItem(SEED_PUBKEY_STORAGE_KEY, customPubkey); } catch { /* ignore */ }
    }
    try {
      if (!nativeBridge.isNative) {
        if (mapsDownloadStatusEl) {
          mapsDownloadStatusEl.hidden = false;
          mapsDownloadStatusEl.textContent = 'Signed seed sync runs inside the iPhone/Android app.';
        }
        showToast('Open in the mobile app to sync Seed Network');
        return [];
      }
      const res = await nativeBridge.fetchSeedBootstrap({ bootstrapUrl, trustedPubkeyHex });
      applyVerifiedSeedBootstrap(res.bootstrap);
      let packs = res.catalogPacks;
      if (packs.length === 0 && res.bootstrap.httpMirrors.length > 0) {
        const sorted = [...res.bootstrap.httpMirrors].sort((a, b) => a.priority - b.priority);
        for (const m of sorted) {
          packs = await nativeBridge.fetchRemoteCatalog(m.url).catch(() => []);
          if (packs.length > 0) break;
        }
      }
      if (packs.length > 0) {
        renderDiscoveredMaps(packs);
        if (mapsDownloadStatusEl) {
          mapsDownloadStatusEl.hidden = false;
          mapsDownloadStatusEl.textContent = `Seed Network synced: ${packs.length} maps available.`;
        }
      }
      showToast(`Seed Network verified (seq #${res.bootstrap.catalogSeq})`);
      return packs;
    } catch (err) {
      const msg = (err as Error).message;
      if (seedNetworkStatusEl) {
        seedNetworkStatusEl.textContent = `Sync failed: ${msg}`;
        seedNetworkStatusEl.classList.add('warn');
      }
      if (mapsDownloadStatusEl) {
        mapsDownloadStatusEl.hidden = false;
        mapsDownloadStatusEl.textContent = `Seed sync unavailable: ${msg}`;
      }
      showToast(`Seed sync failed: ${msg}`, 3600);
      return [];
    } finally {
      if (triggerBtn) {
        triggerBtn.disabled = false;
        triggerBtn.textContent = prevText;
      }
    }
  };

  /**
   * Zero-config catalog resolver:
   * 1) Reuse already loaded catalog
   * 2) Try local/configured Map Server first (so LAN servers win when reachable)
   * 3) Automatically fall back to Signed Bootstrap / Public R2 mirrors for new beta testers
   */
  const resolveCatalogForDownload = async (serverUrlRaw?: string): Promise<RemoteCatalogPack[]> => {
    if (discoveredRemotePacks.length > 0) return discoveredRemotePacks;
    if (!nativeBridge.isNative) {
      throw new Error('Open in the mobile app to download offline .zim maps.');
    }

    const serverUrl = (serverUrlRaw ?? getMapServerUrl()).trim().replace(/\/+$/, '');
    if (serverUrl) {
      try {
        const lanPacks = await loadMapsFromServer(serverUrl);
        if (lanPacks.length > 0) return lanPacks;
      } catch {
        // LAN/configured server unreachable — automatically try signed Seed Network / R2
      }
    }

    if (mapsDownloadStatusEl) {
      mapsDownloadStatusEl.hidden = false;
      mapsDownloadStatusEl.textContent = 'No LAN server detected — checking Seed Network / R2…';
    }
    const seedPacks = await syncSeedNetwork();
    if (seedPacks.length > 0) return seedPacks;

    throw new Error('No LAN server or Seed Network reachable yet. Tap Scan LAN on home Wi-Fi or check Internet connection.');
  };

  try {
    const savedChannel = localStorage.getItem(SEED_CHANNEL_STORAGE_KEY);
    if (savedChannel && seedChannelSelect) seedChannelSelect.value = savedChannel;
    const savedSeedUrl = localStorage.getItem(SEED_URL_STORAGE_KEY);
    if (savedSeedUrl && seedBootstrapUrlInput) seedBootstrapUrlInput.value = savedSeedUrl;
    const savedPubkey = localStorage.getItem(SEED_PUBKEY_STORAGE_KEY);
    if (savedPubkey && seedPubkeyInput) seedPubkeyInput.value = savedPubkey;
    const savedToken = localStorage.getItem(SEED_TOKEN_STORAGE_KEY);
    if (savedToken && seedInviteTokenInput) seedInviteTokenInput.value = savedToken;
  } catch { /* ignore */ }

  seedChannelSelect?.addEventListener('change', () => {
    const ch = seedChannelSelect.value;
    try { localStorage.setItem(SEED_CHANNEL_STORAGE_KEY, ch); } catch { /* ignore */ }
    if (ch in SEED_CHANNEL_URLS && seedBootstrapUrlInput) {
      seedBootstrapUrlInput.value = SEED_CHANNEL_URLS[ch];
      try { localStorage.setItem(SEED_URL_STORAGE_KEY, SEED_CHANNEL_URLS[ch]); } catch { /* ignore */ }
    }
  });
  seedInviteTokenInput?.addEventListener('change', () => {
    try { localStorage.setItem(SEED_TOKEN_STORAGE_KEY, seedInviteTokenInput.value.trim()); } catch { /* ignore */ }
  });
  seedPubkeyInput?.addEventListener('change', () => {
    try { localStorage.setItem(SEED_PUBKEY_STORAGE_KEY, seedPubkeyInput.value.trim()); } catch { /* ignore */ }
  });
  btnMapsSyncSeed?.addEventListener('click', () => {
    void syncSeedNetwork(btnMapsSyncSeed);
  });
  btnSeedSync?.addEventListener('click', () => {
    void syncSeedNetwork(btnSeedSync);
  });

  btnMapsScanLan?.addEventListener('click', () => {
    void runLanServerScan(btnMapsScanLan);
  });
  btnOriginScanLan?.addEventListener('click', () => {
    void runLanServerScan(btnOriginScanLan);
  });

  btnMapsLoadCatalog?.addEventListener('click', async () => {
    const enteredUrl = (mapsServerUrlInput?.value ?? '').trim() || getMapServerUrl();
    try {
      const packs = await loadMapsFromServer(enteredUrl);
      showToast(`Loaded ${packs.length} available maps from ${enteredUrl}`);
    } catch (err) {
      const msg = formatLanServerError(enteredUrl, err);
      if (mapsDownloadStatusEl) {
        mapsDownloadStatusEl.hidden = false;
        mapsDownloadStatusEl.textContent = msg;
      }
      showToast(msg, 4000);
    }
  });

  btnSetupDownloadBasemap?.addEventListener('click', async () => {
    const serverUrl = setupServerUrlInput?.value.trim() || getMapServerUrl();
    setMapServerUrl(serverUrl);
    if (btnSetupDownloadBasemap) btnSetupDownloadBasemap.disabled = true;
    try {
      const packs = await resolveCatalogForDownload(serverUrl);
      const worldPack = packs.find((p) => p.filename.includes('world_base') || p.project === 'basemap');
      if (!worldPack) {
        if (setupBannerSubEl) setupBannerSubEl.textContent = 'World base map not found on server.';
        showToast('No world_base.zim found on server');
        return;
      }
      await downloadAndMountPack(worldPack, { isSetupBanner: true });
    } catch (err) {
      const msg = (err as Error).message;
      if (setupBannerSubEl) setupBannerSubEl.textContent = msg;
      showToast(msg, 3800);
    } finally {
      if (btnSetupDownloadBasemap) btnSetupDownloadBasemap.disabled = false;
    }
  });

  btnMapsCancelDownload?.addEventListener('click', async () => {
    downloadQueueCancelled = true;
    btnMapsCancelDownload.disabled = true;
    btnMapsCancelDownload.textContent = 'Cancelling…';
    try {
      await nativeBridge.cancelAllDownloads();
    } catch { /* ignore */ }
    isDownloadRunning = false;
    if (btnMapsCancelDownload) {
      btnMapsCancelDownload.hidden = true;
      btnMapsCancelDownload.disabled = false;
      btnMapsCancelDownload.textContent = 'Cancel Download';
    }
    if (mapsProgressTrack) mapsProgressTrack.hidden = true;
    updateMobileLiveDownloadPill({ active: false });
    if (mapsDownloadStatusEl) {
      mapsDownloadStatusEl.hidden = false;
      mapsDownloadStatusEl.textContent = 'Download cancelled.';
    }
    if (btnDownloadArea) btnDownloadArea.disabled = false;
    showToast('Download cancelled');
  });

  const updateConfirmStartLabel = () => {
    if (!btnConfirmStart || !mapsConfirmListEl) return;
    const useSlice = Boolean(chkConfirmRangeSlice?.checked && mapsConfirmSliceRowEl && !mapsConfirmSliceRowEl.hidden);
    const checked = Array.from(mapsConfirmListEl.querySelectorAll<HTMLInputElement>('input[type="checkbox"]:checked'));
    let totalBytes = 0;
    let sliceCount = 0;
    const activeMirrors = activeSeedBootstrap?.httpMirrors ?? [];
    for (const inp of checked) {
      const p = pendingDownloadQueue.find((x) => x.filename === inp.value);
      if (useSlice && p && packSupportsRangeSlice(p, activeMirrors)) {
        sliceCount += 1;
      } else if (p?.sizeBytes) {
        totalBytes += p.sizeBytes;
      }
    }
    btnConfirmStart.disabled = checked.length === 0;
    if (checked.length === 0) {
      btnConfirmStart.textContent = 'Select a Pack';
    } else if (useSlice && sliceCount === checked.length) {
      btnConfirmStart.textContent = `Start Area Slice (${checked.length} pack${checked.length === 1 ? '' : 's'})`;
    } else if (useSlice && sliceCount > 0) {
      const extra = totalBytes > 0 ? ` + ${formatBytesCompact(totalBytes)}` : '';
      btnConfirmStart.textContent = `Start Slice (${checked.length} pack${checked.length === 1 ? '' : 's'}${extra})`;
    } else {
      const sizeStr = totalBytes > 0 ? ` · ${formatBytesCompact(totalBytes)}` : '';
      btnConfirmStart.textContent = `Start Download (${checked.length} pack${checked.length === 1 ? '' : 's'}${sizeStr})`;
    }
  };

  const renderConfirmListItems = (defaultChecked: Set<string>) => {
    if (!mapsConfirmListEl) return;
    const MAX_AUTO_SMALL_BYTES = 500 * 1024 * 1024;
    const useSlice = Boolean(chkConfirmRangeSlice?.checked && mapsConfirmSliceRowEl && !mapsConfirmSliceRowEl.hidden);
    mapsConfirmListEl.innerHTML = pendingDownloadQueue
      .map((p) => {
        const checked = defaultChecked.has(p.filename) ? 'checked' : '';
        const projectLabel = getCatalogProjectLabel(p.project);
        const sizeLabel = p.sizeBytes ? formatBytesCompact(p.sizeBytes) : projectLabel;
        const locTag = pendingConfirmTags.get(p.filename);
        const locBadge = locTag
          ? locTag === 'Covers center' || locTag === 'CONUS highway backbone'
            ? ` · <strong>${escapeHtml(locTag)}</strong>`
            : ` · ${escapeHtml(locTag)}`
          : '';
        const uhdBadge = isMarineUhdOverlayArchive(p)
          ? ' · <strong>UHD S-102</strong>'
          : isTerrainUhdOverlayArchive(p)
            ? ` · <strong>1m UHD${p.tierZooms?.['terrain-lidar']?.[1] === 17 ? ' z16–17' : ' z16'}</strong>${
                Array.isArray(p.overlaysBasePacks) && p.overlaysBasePacks.length > 0
                  ? ` · pairs w/ ${escapeHtml(p.overlaysBasePacks.join(', '))}`
                  : ''
              }`
            : '';
        const canSlicePack = packSupportsRangeSlice(p, activeSeedBootstrap?.httpMirrors ?? []);
        const meta = useSlice && canSlicePack
          ? `${escapeHtml(projectLabel)} · <strong>Area Slice</strong> (from ${escapeHtml(sizeLabel)})${uhdBadge}${locBadge}`
          : `${escapeHtml(projectLabel)} · ${escapeHtml(sizeLabel)}${(p.sizeBytes ?? 0) > MAX_AUTO_SMALL_BYTES ? ' · <strong>Large</strong>' : ''}${uhdBadge}${locBadge}`;
        return (
          `<li style="padding:0 6px;">` +
          `<label class="ns-switch-row" style="width:100%;padding:4px 4px;">` +
          `<span class="ns-switch-row-text">` +
          `<strong style="display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(p.title)}</strong>` +
          `<span class="meta telemetry-num">${meta}</span>` +
          `</span>` +
          `<span class="ns-switch">` +
          `<input type="checkbox" class="ns-switch-input" value="${escapeHtml(p.filename)}" ${checked} />` +
          `<span class="ns-switch-track" aria-hidden="true"><span class="ns-switch-thumb"></span></span>` +
          `</span>` +
          `</label>` +
          `</li>`
        );
      })
      .join('');
    mapsConfirmListEl.querySelectorAll<HTMLInputElement>('input[type="checkbox"]').forEach((inp) => {
      inp.addEventListener('change', updateConfirmStartLabel);
    });
    updateConfirmStartLabel();
  };

  chkConfirmRangeSlice?.addEventListener('change', () => {
    const selected = mapsConfirmListEl
      ? new Set(Array.from(mapsConfirmListEl.querySelectorAll<HTMLInputElement>('input[type="checkbox"]:checked')).map((i) => i.value))
      : new Set<string>();
    renderConfirmListItems(selected);
  });

  btnConfirmCancel?.addEventListener('click', () => {
    if (mapsDownloadConfirmEl) mapsDownloadConfirmEl.hidden = true;
    pendingDownloadQueue = [];
  });

  btnConfirmStart?.addEventListener('click', async () => {
    if (!mapsConfirmListEl) return;
    const selectedNames = new Set(
      Array.from(mapsConfirmListEl.querySelectorAll<HTMLInputElement>('input[type="checkbox"]:checked')).map((i) => i.value),
    );
    const queue = pendingDownloadQueue.filter((p) => selectedNames.has(p.filename));
    const useSlice = Boolean(chkConfirmRangeSlice?.checked && mapsConfirmSliceRowEl && !mapsConfirmSliceRowEl.hidden);
    const sliceSpec = useSlice ? buildActiveSliceSpec() : undefined;
    if (mapsDownloadConfirmEl) mapsDownloadConfirmEl.hidden = true;
    if (queue.length === 0) return;

    downloadQueueCancelled = false;
    if (btnDownloadArea) btnDownloadArea.disabled = true;
    if (btnMapsCancelDownload) btnMapsCancelDownload.hidden = false;
    let mountedCount = 0;
    try {
      for (let i = 0; i < queue.length; i++) {
        if (downloadQueueCancelled) break;
        const pack = queue[i];
        const packSliceable = packSupportsRangeSlice(pack, activeSeedBootstrap?.httpMirrors ?? []);
        if (queue.length > 1 && mapsDownloadStatusEl) {
          mapsDownloadStatusEl.hidden = false;
          mapsDownloadStatusEl.textContent = `${sliceSpec && packSliceable ? 'Slicing' : 'Downloading'} ${i + 1}/${queue.length}: ${pack.title}…`;
        }
        const ok = await downloadAndMountPack(pack, {
          rangeSlice: sliceSpec && packSliceable ? sliceSpec : undefined,
          requiresUnmetered: pendingRequiresUnmetered,
        });
        if (ok) mountedCount += 1;
        if (downloadQueueCancelled) break;
      }
      if (!downloadQueueCancelled && mountedCount > 0) {
        const fitBox = sliceSpec?.bbox ?? picker.getCombinedBbox();
        if (fitBox && (fitBox[2] - fitBox[0]) < 180) {
          openSheet(null);
          focusCameraOnMountedArea(
            fitBox,
            sliceSpec?.paceCenter ? [sliceSpec.paceCenter.lon, sliceSpec.paceCenter.lat] : undefined,
            Boolean(sliceSpec),
          );
        }
        if (queue.length > 1) {
          showToast(`Mounted ${mountedCount}/${queue.length} packs covering your selected area`, 4000);
        }
      }
    } finally {
      if (btnDownloadArea) btnDownloadArea.disabled = false;
      if (btnMapsCancelDownload) btnMapsCancelDownload.hidden = !isDownloadRunning;
    }
  });

  btnDownloadArea?.addEventListener('click', async () => {
    const serverUrl = getMapServerUrl();
    const targets = getActiveAreaTargets();
    const desiredProjects = new Set<ArchiveProjectKind>(getSelectedLayerProjects());
    try {
      const packs = await resolveCatalogForDownload(serverUrl);
      // Compute focus point (PACE center -> Polygon centroid -> map center) for smart pack ranking
      const pacePins = picker.getBullseyeLocations();
      if (pacePins.length > 0) {
        gpsFocusPoint = [pacePins[0].lon, pacePins[0].lat];
      } else if (polygonVertices.length >= 3) {
        const avgLon = polygonVertices.reduce((s, v) => s + v[0], 0) / polygonVertices.length;
        const avgLat = polygonVertices.reduce((s, v) => s + v[1], 0) / polygonVertices.length;
        gpsFocusPoint = [avgLon, avgLat];
      } else {
        const mc = map?.getCenter() ?? { lng: -113.0263, lat: 37.2982 };
        gpsFocusPoint = [mc.lng, mc.lat];
      }
      const focusPt = gpsFocusPoint;
      const targetBox = picker.getCombinedBbox();
      const activeMirrors = activeSeedBootstrap?.httpMirrors ?? [];
      const selection = selectAreaDownloadPacks({
        packs,
        targets,
        focusPoint: focusPt,
        combinedBbox: targetBox,
        activeStoreLayerIds,
        desiredProjects,
        wantsTerrainUhd: Boolean(layerTerrainUhdChk?.checked),
        wantsMarineUhd: Boolean(layerMarineUhdChk?.checked),
        isMarineProfile: currentProfile === 'marine',
        packSupportsRangeSlice: (p) => packSupportsRangeSlice(p, activeMirrors),
      });

      if (selection.sorted.length === 0) {
        showToast('No matching map packs found on server.');
        return;
      }

      const { sorted, defaultChecked, tags, canSlice } = selection;
      pendingConfirmTags.clear();
      for (const [k, v] of tags.entries()) {
        pendingConfirmTags.set(k, v);
      }

      if (mapsConfirmSliceRowEl) mapsConfirmSliceRowEl.hidden = !canSlice;
      if (chkConfirmRangeSlice) chkConfirmRangeSlice.checked = canSlice;
      if (mapsConfirmSliceHintEl) {
        const spec = buildActiveSliceSpec();
        mapsConfirmSliceHintEl.textContent = `Downloads only tiles for ${spec.labelSuffix} via HTTP Range instead of full multi-GB state packs.`;
      }

      const totalAreaSqMi = targets.reduce((acc, t) => acc + (t.areaSqMi || 0), 0);
      const isOversizedSlice = canSlice && totalAreaSqMi > 2500;
      const MAX_AUTO_SMALL_BYTES = 500 * 1024 * 1024; // 500 MB
      const hasLargeDefault = !canSlice && sorted.some((p) => defaultChecked.has(p.filename) && (p.sizeBytes ?? 0) > MAX_AUTO_SMALL_BYTES);

      pendingDownloadQueue = sorted;
      if (mapsConfirmTitleEl) {
        mapsConfirmTitleEl.textContent = `Confirm Download (${sorted.length} matching pack${sorted.length === 1 ? '' : 's'})`;
      }
      if (mapsConfirmSubEl) {
        mapsConfirmSubEl.textContent = isOversizedSlice
          ? `Large area (~${Math.round(totalAreaSqMi).toLocaleString()} sq mi) — slicing z14–15 LiDAR may exceed 500 MB. Reduce radius or polygon for a smaller slice.`
          : canSlice
            ? 'HTTP Range slicing is enabled — only tiles inside your selected area will download.'
            : hasLargeDefault
              ? 'Note: Only full-state pack(s) cover this area (>500 MB). Check only what you want before starting.'
              : 'Review and select the packs you want to save on your phone.';
      }
      renderConfirmListItems(defaultChecked);
      if (mapsDownloadConfirmEl) {
        mapsDownloadConfirmEl.hidden = false;
        mapsDownloadConfirmEl.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      }
    } catch (err) {
      const msg = (err as Error).message || 'No LAN server or Seed Network reachable yet. Tap Scan LAN on home Wi-Fi or check Internet connection.';
      if (mapsDownloadStatusEl) {
        mapsDownloadStatusEl.hidden = false;
        mapsDownloadStatusEl.textContent = msg;
      }
      showToast(msg, 4000);
    }
  });

  // Share QR Code (native encodeMeshQr with pure-TS SVG fallback)
  const buildCurrentShareUri = (): string => {
    const c = map?.getCenter() ?? { lng: -113.0263, lat: 37.2982 };
    const bbox = picker.getCombinedBbox();
    return encodeMissionQrUri({
      n: currentProfile === 'hiking' ? 'Trail Area' : `${ACTIVITY_PROFILES[currentProfile].label} Map`,
      b: bbox,
      p: [[0, c.lat, c.lng, 7]],
      l: picker.getSelectedLayers().slice(0, 3),
      z: 14,
      r: 'offline',
      ...(activeDropWifiTuple ? { w: activeDropWifiTuple } : {}),
      ...(activeDropManifestRoot ? { m: activeDropManifestRoot } : {}),
      ...(lastMeshEndpointId ? { iroh: lastMeshEndpointId } : {}),
      ...(activeDropShareUrl ? { s: activeDropShareUrl } : {}),
    });
  };

  const renderShareQrCode = async () => {
    if (!shareQrSvgEl) return;
    const uri = buildCurrentShareUri();
    lastShareUri = uri;
    try {
      const svg = encodeQrSvg(uri, 176);
      shareQrSvgEl.innerHTML = svg;
      if (shareQrCaptionEl) {
        shareQrCaptionEl.textContent = `${ACTIVITY_PROFILES[currentProfile].label} area · ${uri.length} B offline QR`;
      }
    } catch {
      shareQrSvgEl.textContent = 'QR unavailable for current area size';
    }
  };

  btnShareText?.addEventListener('click', async () => {
    const uri = lastShareUri || buildCurrentShareUri();
    try {
      await Share.share({
        title: 'NoSignalMaps Offline Area',
        text: `Open this offline map area in NoSignalMaps:\n${uri}`,
        dialogTitle: 'Share Offline Map',
      });
    } catch {
      try {
        await navigator.clipboard.writeText(uri);
        showToast(isAndroidPlatform() ? 'Map link copied — paste in Messages or Share' : 'Map link copied — paste in Messages or AirDrop');
      } catch {
        showToast('Use the QR code above to share offline');
      }
    }
  });

  // NoSignalDrop Share & Receive UI
  const renderStockQrFallback = () => {
    if (!dropStockQrPanel) return;
    dropStockQrPanel.hidden = !chkDropStockQr?.checked;
    if (dropWifiQrTextEl) {
      dropWifiQrTextEl.textContent = lastDropWifiQr || 'Start hotspot or scan a QR with Wi-Fi credentials.';
    }
    if (dropFallbackUrlTextEl) {
      dropFallbackUrlTextEl.textContent = lastDropFallbackUrl || '/drop';
    }
  };

  const renderDropChecklist = (checklist: ReceiverLayerChecklist | null) => {
    lastDropChecklist = checklist;
    if (!dropChecklistEl) return;
    if (!checklist || checklist.items.length === 0) {
      dropChecklistEl.innerHTML = '';
      return;
    }
    dropChecklistEl.innerHTML = checklist.items
      .map((item, idx) => {
        const badge = item.required ? ' (req)' : item.heavyOptional ? ' (opt, heavy)' : ' (opt)';
        const sizeLabel = formatBytesCompact(item.sizeBytes + item.idxSizeBytes);
        return (
          `<li style="padding:0 6px;">` +
          `<label class="ns-switch-row" style="width:100%;padding:4px 4px;">` +
          `<span class="ns-switch-row-text">` +
          `<span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:600;">${escapeHtml(item.filename)}${badge}</span>` +
          `<small class="meta telemetry-num">${sizeLabel}</small>` +
          `</span>` +
          `<span class="ns-switch">` +
          `<input type="checkbox" class="ns-switch-input" data-drop-layer-idx="${idx}" ${item.selected ? 'checked' : ''} ${item.lockedOn ? 'disabled' : ''} />` +
          `<span class="ns-switch-track" aria-hidden="true"><span class="ns-switch-thumb"></span></span>` +
          `</span>` +
          `</label>` +
          `</li>`
        );
      })
      .join('');
    dropChecklistEl.querySelectorAll<HTMLInputElement>('[data-drop-layer-idx]').forEach((cb) => {
      cb.addEventListener('change', () => {
        const idx = Number(cb.dataset.dropLayerIdx);
        if (lastDropChecklist && lastDropChecklist.items[idx] && !lastDropChecklist.items[idx].lockedOn) {
          lastDropChecklist.items[idx].selected = cb.checked;
          const total = lastDropChecklist.items
            .filter((i) => i.selected)
            .reduce((acc, i) => acc + i.sizeBytes + i.idxSizeBytes, 0);
          lastDropChecklist.totalSelectedBytes = total;
          if (dropStatusEl) dropStatusEl.textContent = `Selected ${formatBytesCompact(total)} for offline transfer.`;
        }
      });
    });
  };

  const refreshDropTransportBanner = async () => {
    if (!dropTransportBannerEl) return;
    try {
      const [transportState, batteryState] = await Promise.all([
        nativeBridge.getDropTransportState(),
        nativeBridge.getDropBatteryState(),
      ]);
      const plat =
        transportState.platform === 'android' || transportState.platform === 'ios'
          ? transportState.platform
          : 'server';
      const plan = selectFieldTransport(plat, transportState.onSharedLan, transportState.hasCellSignal);
      const guard = evaluateShareGuardrails(batteryState.idleSeconds, batteryState.batteryPct, batteryState.charging);
      const label =
        plan.transport === 'lan_direct'
          ? 'Same Wi-Fi ready'
          : plan.transport === 'android_local_only_hotspot'
            ? 'Direct Hotspot ready'
            : 'AirDrop / Local Multipeer ready';
      const battText = `${Math.round(batteryState.batteryPct)}%${batteryState.charging ? '⚡' : ''}`;
      dropTransportBannerEl.textContent = guard.should_stop
        ? `${label} · ${battText} · Paused (${guard.reasons.join(', ')})`
        : `${label} · Battery ${battText}`;
      dropTransportBannerEl.classList.toggle('warn', guard.should_stop || batteryState.lowBatteryWarning);
    } catch {
      dropTransportBannerEl.textContent = 'Offline share ready · QR & Text available';
    }
  };

  const androidDevice = isAndroidPlatform();
  if (androidDevice && btnDropMultipeer) {
    btnDropMultipeer.hidden = true;
  }
  const hotspotInactiveLabel = androidDevice ? 'Start Hotspot' : 'Hotspot Guide';
  if (btnDropHotspot && !isDropHotspotActive) {
    btnDropHotspot.textContent = hotspotInactiveLabel;
  }

  const pickShareableLocalArchive = (): LoopbackArchiveSummary | undefined => {
    const candidates = registeredArchives.filter((a) => !isBundledArchive(a.archiveId, a.filename) && !isUiPackArchive(a));
    return candidates[0] ?? registeredArchives.find((a) => !isUiPackArchive(a)) ?? registeredArchives[0];
  };

  btnDropHotspot?.addEventListener('click', async () => {
    if (!isDropHotspotActive) {
      const missionName = currentProfile === 'hiking' ? 'Trail Area' : `${ACTIVITY_PROFILES[currentProfile].label} Map`;
      try {
        // 1. Ensure embedded mesh node is running so we have our real EndpointId
        if (nativeBridge.isNative) {
          const curMesh = await nativeBridge.getMeshStatus().catch(() => null);
          if (!curMesh?.running) {
            const started = await nativeBridge.startMeshNode(isStrictOfflineAirGap() ? 'disabled' : 'default').catch(() => null);
            if (started) renderMeshStatus(started);
          } else {
            renderMeshStatus(curMesh);
          }
        }

        // 2. Obtain a real manifestRoot via startMeshLanDrop (if local archive exists) -> startMeshDropSession
        let manifestRoot = activeDropManifestRoot || '';
        let sessionDropPort = 0;
        const shareArch = pickShareableLocalArchive();
        if (nativeBridge.isNative && shareArch) {
          const lanDropPath = shareArch.localPath || shareArch.archiveId;
          const lanDrop = await nativeBridge.startMeshLanDrop(lanDropPath, missionName).catch(() => null);
          if (lanDrop?.blake3Root) {
            manifestRoot = lanDrop.blake3Root;
          } else if (shareArch.sha256 && /^[0-9a-f]{64}$/i.test(shareArch.sha256)) {
            manifestRoot = shareArch.sha256;
          }
        }
        if (nativeBridge.isNative && manifestRoot) {
          const sess = await nativeBridge.startMeshDropSession({ manifestRoot }).catch(() => null);
          if (sess?.manifestRoot) manifestRoot = sess.manifestRoot;
          if (typeof sess?.dropPort === 'number' && sess.dropPort > 0) {
            sessionDropPort = sess.dropPort;
          }
        }

        // 3. Start LocalOnlyHotspot passing manifestRoot so Kotlin binds & returns the actual dropPort
        const res = await nativeBridge.startLocalDropHotspot({
          missionName,
          manifestRoot: manifestRoot || undefined,
        });
        isDropHotspotActive = res.active;
        const actualPort = (typeof res.dropPort === 'number' && res.dropPort > 0) ? res.dropPort : sessionDropPort;

        if (res.active) {
          if (res.wifiQrString) {
            lastDropWifiQr = res.wifiQrString;
          } else if (res.ssid) {
            lastDropWifiQr = formatWifiQrString(res.ssid, res.password ?? '', (res.security as 'WPA2' | 'WPA3' | 'nopass') ?? 'WPA2');
          }
          if (Array.isArray(res.wifiTuple) && res.wifiTuple.length >= 2) {
            activeDropWifiTuple = [
              String(res.wifiTuple[0] ?? ''),
              String(res.wifiTuple[1] ?? ''),
              String(res.wifiTuple[2] ?? res.security ?? 'WPA2'),
            ];
          } else if (res.ssid) {
            activeDropWifiTuple = [res.ssid, res.password ?? '', res.security ?? 'WPA2'];
          }
          activeDropManifestRoot = manifestRoot;
          if (res.gatewayIp && actualPort > 0) {
            activeDropShareUrl = `http://${res.gatewayIp}:${actualPort}/drop`;
            lastDropFallbackUrl = activeDropShareUrl;
          } else if (res.gatewayIp) {
            activeDropShareUrl = '';
            lastDropFallbackUrl = `http://${res.gatewayIp}/drop`;
          }
        }
        if (btnDropHotspot) btnDropHotspot.textContent = res.active ? 'Stop Hotspot' : hotspotInactiveLabel;
        if (dropStatusEl) {
          dropStatusEl.textContent = res.active
            ? `Hotspot active: ${res.ssid ?? 'ready'}${actualPort > 0 ? ` · port ${actualPort}` : ''}`
            : res.error ?? (androidDevice
              ? 'Allow Nearby Wi-Fi / Location permission to start Local-Only Hotspot.'
              : 'Enable Personal Hotspot in iOS Settings or use Local Transfer.');
        }
        renderStockQrFallback();
        await renderShareQrCode();
      } catch (err) {
        isDropHotspotActive = false;
        if (btnDropHotspot) btnDropHotspot.textContent = hotspotInactiveLabel;
        if (dropStatusEl) dropStatusEl.textContent = `Hotspot unavailable: ${(err as Error).message}`;
      }
    } else {
      await nativeBridge.stopLocalDropHotspot().catch(() => ({ active: false }));
      await nativeBridge.stopMeshDropSession().catch(() => ({ active: false }));
      isDropHotspotActive = false;
      activeDropWifiTuple = undefined;
      activeDropManifestRoot = '';
      activeDropShareUrl = '';
      lastDropFallbackUrl = '/drop';
      if (btnDropHotspot) btnDropHotspot.textContent = hotspotInactiveLabel;
      if (dropStatusEl) dropStatusEl.textContent = 'Hotspot stopped.';
      renderStockQrFallback();
      await renderShareQrCode();
    }
    await refreshDropTransportBanner();
  });

  btnDropMultipeer?.addEventListener('click', async () => {
    if (androidDevice) {
      showToast('Use Start Hotspot for direct phone-to-phone transfer on Android');
      return;
    }
    try {
      if (!isDropMultipeerActive) {
        const res = await nativeBridge.startMultipeerDrop({ missionName: lastDropManifest?.mission_name });
        isDropMultipeerActive = Boolean(res?.active);
        if (btnDropMultipeer) btnDropMultipeer.textContent = isDropMultipeerActive ? 'Stop Local Transfer' : 'Enable Local Transfer';
        btnDropMultipeer?.classList.toggle('active', isDropMultipeerActive);
        showToast(isDropMultipeerActive ? `Local transfer active (${res.peerCount ?? 0} peers)` : 'Requires native iOS app');
      } else {
        await nativeBridge.stopMultipeerDrop();
        isDropMultipeerActive = false;
        if (btnDropMultipeer) btnDropMultipeer.textContent = 'Enable Local Transfer';
        btnDropMultipeer?.classList.remove('active');
        showToast('Local transfer stopped');
      }
      await refreshDropTransportBanner();
    } catch (err) {
      isDropMultipeerActive = false;
      if (btnDropMultipeer) btnDropMultipeer.textContent = 'Enable Local Transfer';
      btnDropMultipeer?.classList.remove('active');
      const msg = (err as Error)?.message || 'Local transfer unavailable — check Local Network permission.';
      showToast(msg, 3600);
    }
  });

  btnDropScanQr?.addEventListener('click', async () => {
    try {
      const raw = await nativeBridge.scanQrTicket(dropQrInput?.value);
      if (dropQrInput) dropQrInput.value = raw;
      const parsed = await parseMissionDropQr(raw);
      if (parsed.wifiQrString) lastDropWifiQr = parsed.wifiQrString;
      if (parsed.s) lastDropFallbackUrl = parsed.s;
      renderStockQrFallback();
      if (dropStatusEl) dropStatusEl.textContent = `Scanned map link (${parsed.uriBytes} B). Tap Download.`;
      showToast('QR code scanned');
    } catch (err) {
      if (dropStatusEl) dropStatusEl.textContent = `${(err as Error).message}`;
    }
  });

  btnDropReceive?.addEventListener('click', async () => {
    const rawUri = dropQrInput?.value.trim() ?? '';
    if (!rawUri) {
      if (dropStatusEl) dropStatusEl.textContent = 'Scan a QR code or paste a map link first.';
      return;
    }
    if (/^(?:nosignalmaps|terrazim):\/\/ui\?/i.test(rawUri)) {
      const uiRes = await customUiStore.installFromInput(rawUri);
      if (!uiRes.ok) {
        if (dropStatusEl) dropStatusEl.textContent = `Custom UI error: ${uiRes.errors.join(' · ')}`;
        return;
      }
      applyProfile(uiRes.installed.id);
      renderCustomUiLists();
      if (dropStatusEl) {
        dropStatusEl.textContent = `Installed Custom UI "${uiRes.installed.profile.name}" v${uiRes.installed.profile.version}`;
      }
      showToast(`Installed ${uiRes.installed.profile.name}`);
      return;
    }
    try {
      if (dropStatusEl) dropStatusEl.textContent = 'Joining offline map transfer…';
      const selectedLayers = lastDropChecklist
        ? lastDropChecklist.items.filter((i) => i.selected || i.lockedOn).map((i) => i.layer)
        : undefined;
      const result: OneScanReceiveResult = await executeOneScanReceive(rawUri, nativeBridge, {
        catalog,
        selectedLayers,
        onProgress: (filename, written, total) => {
          if (dropStatusEl && total > 0) {
            dropStatusEl.textContent = `Downloading ${filename}: ${Math.round((written / total) * 100)}%`;
          }
        },
      });
      if (result.qr.wifiQrString) lastDropWifiQr = result.qr.wifiQrString;
      if (result.dropUrl) lastDropFallbackUrl = result.dropUrl;
      lastDropManifest = result.manifest;
      if (btnDropExportAtak) btnDropExportAtak.disabled = !result.manifest;
      renderDropChecklist(result.checklist);
      renderStockQrFallback();
      if (dropStatusEl) {
        dropStatusEl.textContent = result.manifest
          ? `${result.manifest.mission_name} · ${result.downloadedPacks.length} map layer(s) ready`
          : `Map link verified (${result.qr.uriBytes} B)`;
      }
    } catch (err) {
      if (dropStatusEl) dropStatusEl.textContent = `Could not join map: ${(err as Error).message}`;
    }
  });

  btnDropExportAtak?.addEventListener('click', async () => {
    if (!lastDropManifest) {
      showToast('Receive a NoSignalDrop mission manifest first to export for ATAK');
      return;
    }
    try {
      const exported = await exportForAtak({
        manifest: lastDropManifest,
        confirmed: true,
        exportFn: async (allowedPacks) => {
          const slug = lastDropManifest!.mission_name.replace(/[^A-Za-z0-9._-]/g, '_') || 'mission';
          const filename = `${slug}_atak_manifest.json`;
          const payload = JSON.stringify(
            {
              schema: 'nosignal.atak-handoff.v1',
              mission_name: lastDropManifest!.mission_name,
              aoi: lastDropManifest!.aoi,
              packs: allowedPacks.map((p) => ({
                filename: p.filename,
                layer: p.layer,
                size_bytes: p.size_bytes,
                blake3_root: p.blake3_root,
              })),
            },
            null,
            2,
          );
          try {
            await Share.share({
              title: `ATAK Handoff: ${lastDropManifest!.mission_name}`,
              text: payload,
              dialogTitle: 'Export ATAK Data Package Manifest',
            });
          } catch {
            const blob = new Blob([payload], { type: 'application/json' });
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = filename;
            a.click();
            window.setTimeout(() => URL.revokeObjectURL(url), 1000);
          }
          return { filename };
        },
      });
      showToast(`Exported ${exported.filename}`);
    } catch (err) {
      showToast(`ATAK export blocked: ${(err as Error).message}`);
    }
  });
  chkDropStockQr?.addEventListener('change', renderStockQrFallback);

  // Team & Live CoT Swarm
  btnTeamShareToggle?.addEventListener('click', async () => {
    isSharingMyLocation = !isSharingMyLocation;
    btnTeamShareToggle.textContent = isSharingMyLocation ? 'Stop Sharing Location' : 'Share My Location';
    btnTeamShareToggle.classList.toggle('recording', isSharingMyLocation);
    const callsign = teamCallsignInput?.value.trim() || 'TRAIL-1';
    const role = teamRoleSelect?.value || 'hiker';
    if (isSharingMyLocation) {
      let lat = (map?.getCenter() ?? { lat: 37.2982, lng: -113.0263 }).lat;
      let lon = (map?.getCenter() ?? { lat: 37.2982, lng: -113.0263 }).lng;
      let altM = 0;
      let speedMps = 0;
      let fixLabel = 'Map center';
      try {
        const fix = await nativeBridge.getCurrentPosition();
        lat = fix.lat;
        lon = fix.lon;
        altM = fix.altM ?? 0;
        speedMps = fix.speedMps ?? 0;
        fixLabel = `GPS ±${Math.round(fix.accuracyM)}m`;
      } catch {
        // Keep map center fallback with explicit label
      }
      const batt = await nativeBridge.getDropBatteryState().catch(() => ({ batteryPct: 100 }));
      const beaconId = (lastMeshEndpointId.replace(/[^0-9a-f]/gi, '').slice(0, 16) || '0000000000000001').padEnd(16, '0');
      const frame = encodeCompactBeaconFrame(beaconId, {
        lat,
        lon,
        altM,
        speedMps,
        headingDeg: 0,
        batteryPct: Math.round(batt.batteryPct),
        callsign,
      });
      if (teamBeaconStatusEl) {
        teamBeaconStatusEl.textContent = `Local check-in active as ${callsign} (${role} · ${fixLabel}) · ${frame.byteLength} B TZB1 frame prepared (local preview; live mesh broadcast requires active peer swarm).`;
      }
      picker.setSelfBeaconMarker({ lon, lat, callsign });
      showToast(`Check-in pin active as ${callsign} (${fixLabel})`);
    } else {
      picker.setSelfBeaconMarker(null);
      if (teamBeaconStatusEl) {
        teamBeaconStatusEl.textContent = 'Location sharing is off. Personal tracks stay private on your phone.';
      }
      showToast('Location sharing stopped');
    }
  });

  btnLoadDemoConvoy?.addEventListener('click', () => {
    const c = map?.getCenter() ?? { lng: -113.0263, lat: 37.2982 };
    const snapped = picker.sampleTrailConvoyPositions(c.lng, c.lat);
    const nowIso = new Date().toISOString();
    const demo: CotSnapshotFeatureCollection = snapped
      ? {
          type: 'FeatureCollection',
          features: snapped.members.map((m) => ({
            type: 'Feature',
            geometry: { type: 'Point', coordinates: [m.lon, m.lat] },
            properties: {
              uid: m.uid,
              callsign: m.callsign,
              type: m.type,
              affiliation: 'friendly',
              color: '#38bdf8',
              haeM: 1320,
              groupName: m.role,
              groupRole: m.remarks.includes('Bluetooth') ? 'Bluetooth Mesh (Planned)' : m.remarks.includes('Multipeer') ? 'Multipeer' : 'NoSignalMesh',
              how: 'm-g',
              time: nowIso,
              stale: new Date(Date.now() + 10 * 60_000).toISOString(),
              remarks: m.remarks,
            },
          })),
        }
      : buildDemoConvoyGeoJson(c.lng, c.lat);
    renderCotSnapshot(demo);
    if (map && demo.features.length > 0) {
      let w = Infinity, s = Infinity, e = -Infinity, n = -Infinity;
      for (const f of demo.features) {
        const [lo, la] = f.geometry.coordinates;
        if (lo < w) w = lo;
        if (lo > e) e = lo;
        if (la < s) s = la;
        if (la > n) n = la;
      }
      openSheet(null);
      map.fitBounds([[w, s], [e, n]], {
        padding: { top: 110, right: 112, bottom: 110, left: 96 },
        maxZoom: snapped ? 14.0 : 12.5,
        duration: 450,
      });
    }
    showToast(
      snapped
        ? `4 convoy pins snapped to ${snapped.trailName}`
        : '4 demo team pins on map · Tap Team for roster',
    );
  });

  // Embedded NoSignalMesh (inside More -> Mesh & Advanced Sources)
  const renderMeshStatus = (status: {
    available: boolean;
    running: boolean;
    endpointId?: string;
    relayMode: string;
    error?: string;
  }) => {
    isMeshNodeRunning = status.running;
    lastMeshEndpointId = status.endpointId ?? '';
    if (btnMeshToggle) btnMeshToggle.textContent = status.running ? 'Stop Node' : 'Start Node';
    if (btnMeshCopyId) btnMeshCopyId.disabled = !lastMeshEndpointId;
    if (btnMeshShareDrop) btnMeshShareDrop.disabled = !status.running;
    if (meshEndpointIdEl) {
      meshEndpointIdEl.textContent = lastMeshEndpointId
        ? `EndpointId: ${lastMeshEndpointId}`
        : status.available
          ? 'EndpointId: stopped'
          : 'EndpointId: native app required';
      meshEndpointIdEl.title = lastMeshEndpointId;
    }
    if (meshStatusBannerEl) {
      if (status.running) {
        const modeLabel = (status.relayMode === 'default' || status.relayMode === 'public_relay') ? 'Internet Mesh' : 'LAN-Only';
        meshStatusBannerEl.textContent = `Node running (${modeLabel}) · Verified P2P ready.`;
        meshStatusBannerEl.classList.remove('warn');
      } else if (!status.available) {
        meshStatusBannerEl.textContent = 'Web preview mode · Embedded node runs in iOS/Android app.';
        meshStatusBannerEl.classList.add('warn');
      } else {
        meshStatusBannerEl.textContent = status.error ? `Stopped · ${status.error}` : 'Node stopped · Tap Start Node.';
        meshStatusBannerEl.classList.toggle('warn', Boolean(status.error));
      }
    }
  };

  btnMeshToggle?.addEventListener('click', async () => {
    const wantsRelay = meshRelaySelect?.value === 'public_relay' || meshRelaySelect?.value === 'default';
    const relayMode: MeshRelayMode = wantsRelay ? 'default' : 'disabled';
    if (!isMeshNodeRunning && wantsRelay && isStrictOfflineAirGap()) {
      if (meshDetailLineEl) {
        meshDetailLineEl.textContent = 'Strict Air-Gap active · Enable Allow Online Features in More for Internet Mesh, or use LAN-Only (Off-Grid).';
      }
      showToast('Strict Air-Gap active · Use LAN-Only or enable Allow Online Features in More');
      return;
    }
    try {
      const status = isMeshNodeRunning
        ? await nativeBridge.stopMeshNode()
        : await nativeBridge.startMeshNode(relayMode);
      renderMeshStatus(status);
    } catch (err) {
      if (meshDetailLineEl) meshDetailLineEl.textContent = `Mesh error: ${(err as Error).message}`;
    }
  });
  btnMeshCopyId?.addEventListener('click', async () => {
    if (!lastMeshEndpointId) return;
    await navigator.clipboard.writeText(lastMeshEndpointId).catch(() => {});
    showToast('EndpointId copied');
  });
  btnMeshShareDrop?.addEventListener('click', async () => {
    try {
      if (nativeBridge.isNative) {
        registeredArchives = await nativeBridge.getRegisteredArchives().catch(() => registeredArchives);
        const target = pickShareableLocalArchive();
        if (!target) {
          if (meshDetailLineEl) meshDetailLineEl.textContent = 'Download a local .zim map before sharing over NoSignalMesh.';
          return;
        }
        const drop = await nativeBridge.startMeshLanDrop(target.localPath || target.archiveId, target.title || target.filename);
        activeDropManifestRoot = drop.blake3Root;
        if (dropQrInput) dropQrInput.value = drop.qrUri;
        if (meshTicketInput) meshTicketInput.value = drop.blobTicket;
        if (meshDetailLineEl) meshDetailLineEl.textContent = `Sharing ${target.filename} (${formatBytesCompact(drop.sizeBytes)}).`;
        await renderShareQrCode();
        showToast(`Sharing ${target.filename}`);
        return;
      }
      const missions = await catalog.listMissions();
      const target = missions[0];
      if (!target) {
        if (meshDetailLineEl) meshDetailLineEl.textContent = 'Download a local .zim map before sharing over NoSignalMesh.';
        return;
      }
      const drop = await nativeBridge.startMeshLanDrop(target.relativePath, target.missionName);
      if (dropQrInput) dropQrInput.value = drop.qrUri;
      if (meshTicketInput) meshTicketInput.value = drop.blobTicket;
      if (meshDetailLineEl) meshDetailLineEl.textContent = `Sharing ${target.filename} (${formatBytesCompact(drop.sizeBytes)}).`;
    } catch (err) {
      if (meshDetailLineEl) meshDetailLineEl.textContent = `Share failed: ${(err as Error).message}`;
    }
  });
  btnMeshPullRanges?.addEventListener('click', async () => {
    const ticket = meshTicketInput?.value.trim() ?? '';
    if (!ticket) {
      if (meshDetailLineEl) meshDetailLineEl.textContent = 'Paste a NoSignalMesh ticket or nosignalmaps:// URI first.';
      return;
    }
    if (/^(?:nosignalmaps|nosignalmesh|terrazim):\/\//i.test(ticket)) {
      if (dropQrInput) dropQrInput.value = ticket;
      openSheet('share');
      btnDropReceive?.click();
      return;
    }
    // Check if ticket matches a known pack's blake3Root for full P2P blob pull
    const matchingPack = discoveredRemotePacks.find(
      (p) => p.blake3Root && p.blake3Root.toLowerCase() === ticket.toLowerCase(),
    );
    if (matchingPack) {
      openSheet('maps');
      void downloadAndMountPack(matchingPack);
      return;
    }
    if (meshDetailLineEl) {
      meshDetailLineEl.textContent = 'Paste a nosignalmaps:// drop URI (uses Share -> Receive) or select a pack in Maps to pull via Mesh P2P.';
    }
    showToast('Use Maps -> Get or Share -> Receive for verified P2P pulls');
  });

  // Origin catalog (inside More -> Mesh & Advanced Sources)
  const renderOriginPacks = (packs: OriginPackEntry[]) => {
    if (!originPackListEl) return;
    originPackListEl.innerHTML = packs
      .slice(0, 10)
      .map(
        (p) =>
          `<li><span class="telemetry-num" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(p.filename)}</span>` +
          `<button type="button" class="btn" style="min-height:36px;" data-dl-id="${escapeHtml(p.id)}">Get</button></li>`,
      )
      .join('');
    originPackListEl.querySelectorAll<HTMLButtonElement>('[data-dl-id]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const pack = packs.find((x) => x.id === btn.dataset.dlId);
        if (!pack) return;
        const remotePack: RemoteCatalogPack = {
          id: pack.id,
          filename: pack.filename,
          title: pack.title,
          region: pack.region,
          project: pack.project,
          url: pack.url,
          idxUrl: pack.idxUrl,
          sizeBytes: pack.sizeBytes,
          bounds: pack.bounds,
          tileCount: pack.tileCount,
          blake3Root: pack.blake3Root,
          layerKind: pack.layerKind,
          coverageUrl: pack.coverageUrl,
          uhdCoverageBoxes: pack.uhdCoverageBoxes,
          tierZooms: pack.tierZooms,
          sourceKind: isLocalOrLanUrl(pack.url) ? 'lan' : 'mirror',
        };
        openSheet('maps');
        await downloadAndMountPack(remotePack);
      });
    });
  };
  btnLoadOrigin?.addEventListener('click', async () => {
    const url = originUrlInput?.value.trim() || originCatalog.getLanOrigin();
    originCatalog.setLanOrigin(url);
    setMapServerUrl(url);
    try {
      const remotePacks = await nativeBridge.fetchRemoteCatalog(url);
      renderDiscoveredMaps(remotePacks);
      const originPacks: OriginPackEntry[] = remotePacks.map((p) => ({
        id: `lan:${p.filename}`,
        filename: p.filename,
        title: p.title,
        region: p.region,
        project: (p.project as ArchiveProjectKind) || 'terrain',
        originKind: 'lan_nomad',
        originLabel: 'LAN Node',
        url: p.url,
        idxUrl: p.idxUrl ?? null,
        bounds: p.bounds,
        sizeBytes: p.sizeBytes,
        tileCount: p.tileCount,
        blake3Root: p.blake3Root,
        supportsRange: true,
        layerKind: p.layerKind,
        coverageUrl: p.coverageUrl,
        uhdCoverageBoxes: p.uhdCoverageBoxes,
        tierZooms: p.tierZooms,
      }));
      renderOriginPacks(originPacks);
      showToast(`Found ${originPacks.length} maps on local node`);
    } catch {
      showToast('No local node reachable — offline mode active.');
    }
  });
  btnArchiveFlagship?.addEventListener('click', () => {
    const packs = originCatalog.getArchiveOrgFlagshipPacks();
    renderOriginPacks(packs);
    showToast(`Showing ${packs.length} flagship packs`);
  });

  // Privacy modal
  btnPrivacyInfo?.addEventListener('click', () => {
    if (privacyModal) privacyModal.hidden = false;
  });
  btnPrivacyClose?.addEventListener('click', () => {
    if (privacyModal) privacyModal.hidden = true;
  });
  privacyModal?.addEventListener('click', (evt) => {
    if (evt.target === privacyModal && privacyModal) privacyModal.hidden = true;
  });

  // Offline GPS Track Recording (backed by native TrackForegroundService on Android/iOS)
  const stopTrackStatusPolling = () => {
    if (trackStatusPollTimer !== null) {
      window.clearInterval(trackStatusPollTimer);
      trackStatusPollTimer = null;
    }
  };

  const startTrackStatusPolling = () => {
    stopTrackStatusPolling();
    trackStatusPollTimer = window.setInterval(async () => {
      if (!isRecordingTrack || !nativeBridge.isNative) return;
      try {
        const st = await nativeBridge.getTrackRecordingStatus();
        if (btnTrackToggle) {
          const distKm = (st.distanceMeters / 1000).toFixed(2);
          btnTrackToggle.title = `Recording GPS Track · ${st.pointCount} pts · ${distKm} km`;
        }
        if (!st.recording) {
          isRecordingTrack = false;
          stopTrackStatusPolling();
          btnTrackToggle?.classList.remove('recording');
        }
      } catch { /* ignore transient poll errors */ }
    }, 3000);
  };

  btnTrackToggle?.addEventListener('click', async () => {
    if (!isRecordingTrack) {
      if (nativeBridge.isNative) {
        const trackId = `trk_${Date.now()}`;
        try {
          const started = await nativeBridge.startTrackRecording(trackId);
          if (!started.recording) {
            showToast('Location permission required to record GPS track');
            return;
          }
          activeNativeTrackId = started.trackId || trackId;
          isRecordingTrack = true;
          btnTrackToggle.classList.add('recording');
          startTrackStatusPolling();
          showToast('Recording native GPS track locally');
        } catch (err) {
          showToast(`Track recording unavailable: ${(err as Error).message}`);
        }
      } else {
        await trackRecorder.startTrack(`Field Track ${new Date().toLocaleTimeString()}`);
        try {
          const fix = await nativeBridge.getCurrentPosition();
          trackRecorder.recordPoint({ lat: fix.lat, lon: fix.lon, altM: fix.altM ?? 0, accuracyM: fix.accuracyM });
        } catch {
          const c = map?.getCenter() ?? { lng: -113.0263, lat: 37.2982 };
          trackRecorder.recordPoint({ lat: c.lat, lon: c.lng, altM: 0 });
        }
        isRecordingTrack = true;
        btnTrackToggle.classList.add('recording');
        showToast('Recording GPS track locally');
      }
    } else {
      stopTrackStatusPolling();
      isRecordingTrack = false;
      btnTrackToggle.classList.remove('recording');
      btnTrackToggle.title = 'Record Track';
      if (nativeBridge.isNative) {
        const statusBeforeStop = await nativeBridge.getTrackRecordingStatus().catch(() => null);
        const stopped = await nativeBridge.stopTrackRecording().catch(() => ({ recording: false, gpxPath: undefined }));
        const exported = await nativeBridge.exportTrackGpx(
          activeNativeTrackId ? { trackId: activeNativeTrackId } : undefined,
        ).catch(() => ({ ok: false, gpx: undefined, gpxPath: undefined, pointCount: undefined, error: undefined }));
        lastNativeGpxXml = exported.gpx ?? null;
        lastNativeGpxPath = exported.gpxPath ?? stopped.gpxPath ?? statusBeforeStop?.gpxPath ?? null;
        const pts = exported.pointCount ?? statusBeforeStop?.pointCount ?? 0;
        if (btnTrackExport) btnTrackExport.disabled = !(lastNativeGpxXml || lastNativeGpxPath);
        showToast(
          lastNativeGpxXml || lastNativeGpxPath
            ? `Saved GPS track (${pts} pts)`
            : 'Track stopped (no GPS fixes recorded yet)',
        );
      } else {
        lastSavedTrack = await trackRecorder.stopAndSaveTrack();
        if (btnTrackExport) btnTrackExport.disabled = !lastSavedTrack;
        showToast(lastSavedTrack ? `Saved track (${lastSavedTrack.points.length} pts)` : 'Track stopped');
      }
    }
  });
  btnTrackExport?.addEventListener('click', async () => {
    if (nativeBridge.isNative) {
      const exported = await nativeBridge.exportTrackGpx(
        activeNativeTrackId ? { trackId: activeNativeTrackId } : undefined,
      );
      const gpxText = exported.gpx ?? lastNativeGpxXml;
      const gpxPath = exported.gpxPath ?? lastNativeGpxPath;
      if (!gpxText && !gpxPath) {
        showToast(exported.error ?? 'No recorded GPX track found');
        return;
      }
      try {
        await Share.share({
          title: 'Export NoSignalMaps GPS Track (.gpx)',
          text: gpxText ? gpxText : `GPX saved at ${gpxPath}`,
          ...(gpxPath ? { files: [gpxPath] } : {}),
          dialogTitle: 'Share .GPX Track',
        });
        showToast(`Exported GPX track${typeof exported.pointCount === 'number' ? ` (${exported.pointCount} pts)` : ''}`);
      } catch {
        showToast(gpxPath ? `GPX saved: ${gpxPath}` : 'GPX export ready');
      }
      return;
    }
    if (!lastSavedTrack) return;
    try {
      await trackRecorder.shareTrackExport(lastSavedTrack, 'gpx');
      showToast(`Exported GPX track (${lastSavedTrack.points.length} pts)`);
    } catch {
      const gpx = trackRecorder.toGpxXml(lastSavedTrack);
      const blob = new Blob([gpx], { type: 'application/gpx+xml' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `${lastSavedTrack.name.replace(/[^a-zA-Z0-9._-]+/g, '_') || 'nosignal_track'}.gpx`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1500);
      showToast(`Downloaded GPX track (${lastSavedTrack.points.length} pts)`);
    }
  });

  // P1-4: Native Android/iOS Deep Link handler (`nosignalmaps://`, `nosignalmesh://`, `terrazim://`)
  // Always validates incoming BROWSABLE links and requires explicit user confirmation before
  // triggering outbound fetches or applying Custom UI profiles.
  const handleIncomingDeepLink = async (rawUri: string) => {
    const checked = validateIncomingDeepLink(rawUri);
    if (!checked.ok) {
      showToast(`Blocked invalid link: ${checked.reason}`);
      return;
    }
    if (checked.kind === 'custom_ui') {
      openSheet('more');
      if (panelCustomUis instanceof HTMLDetailsElement) panelCustomUis.open = true;
      if (customUiSourceInput) customUiSourceInput.value = checked.uri;
      panelCustomUis?.scrollIntoView({ behavior: 'smooth', block: 'start' });
      const reviewMsg = checked.hasRemoteSource
        ? `Review remote Custom UI source (${checked.sourceRef ?? 'external URL'}) and tap Install to fetch & apply.`
        : `Review ${checked.summary} and tap Install to apply.`;
      setCustomUiStatus(reviewMsg);
      showToast('Opened Custom UI link — review and tap Install to confirm');
      return;
    }
    const uri = checked.uri;
    openSheet('share');
    if (dropQrInput) dropQrInput.value = uri;
    try {
      const parsed = await parseMissionDropQr(uri);
      if (parsed.wifiQrString) lastDropWifiQr = parsed.wifiQrString;
      if (parsed.s) lastDropFallbackUrl = parsed.s;
      renderStockQrFallback();
      if (dropStatusEl) dropStatusEl.textContent = `Opened map link (${parsed.uriBytes} B). Tap Download.`;
      showToast('Opened NoSignalMaps link — tap Download to join');
    } catch (err) {
      if (dropStatusEl) dropStatusEl.textContent = `${(err as Error).message}`;
    }
  };

  window.addEventListener('nosignalDeepLink', (evt: Event) => {
    const detail = (evt as CustomEvent<unknown>).detail;
    let uri = '';
    if (typeof detail === 'string') {
      try {
        const parsed = JSON.parse(detail) as { uri?: string };
        uri = typeof parsed?.uri === 'string' ? parsed.uri : detail;
      } catch {
        uri = detail;
      }
    } else if (detail && typeof detail === 'object' && 'uri' in detail) {
      uri = String((detail as { uri?: unknown }).uri ?? '');
    }
    if (uri) void handleIncomingDeepLink(uri);
  });

  // P1-4: Sonim XP10 Hardware Side Keys (`MainActivity.kt` emits `side_key_<keyCode>` where F1=131, F2=132, F3=133, F4=134)
  window.addEventListener('nosignalHardwareKey', (evt: Event) => {
    const detail = (evt as CustomEvent<unknown>).detail;
    let keyName = '';
    if (typeof detail === 'string') {
      try {
        const parsed = JSON.parse(detail) as { key?: string };
        keyName = typeof parsed?.key === 'string' ? parsed.key : detail;
      } catch {
        keyName = detail;
      }
    } else if (detail && typeof detail === 'object' && 'key' in detail) {
      keyName = String((detail as { key?: unknown }).key ?? '');
    }
    const norm = keyName.trim().toUpperCase();
    if (norm === 'SIDE_KEY_131' || norm === 'SIDE_KEY_F1' || norm === 'F1') {
      btnOledToggle?.click();
    } else if (norm === 'SIDE_KEY_132' || norm === 'SIDE_KEY_F2' || norm === 'F2') {
      btnLocateMe?.click();
    } else if (norm === 'SIDE_KEY_133' || norm === 'SIDE_KEY_F3' || norm === 'F3') {
      btnTrackToggle?.click();
    } else if (norm === 'SIDE_KEY_134' || norm === 'SIDE_KEY_F4' || norm === 'F4') {
      btnMapLayers?.click();
    }
  });

  // Import CoT / KML / ZIP
  inputPkg?.addEventListener('change', async () => {
    const file = inputPkg.files?.[0];
    if (!file) return;
    const lower = file.name.toLowerCase();
    if (lower.endsWith('.kml')) {
      renderKmlOverlay(parseKmlToGeoJson(await file.text()));
      showToast(`Loaded KML: ${file.name}`);
    } else if (lower.endsWith('.cot') || lower.endsWith('.xml')) {
      renderCotSnapshot(parseCotXml(await file.text()));
      showToast(`Loaded team markers: ${file.name}`);
    } else if (lower.endsWith('.zip')) {
      const bytes = new Uint8Array(await file.arrayBuffer());
      const artifacts = await syncCoordinator.ingestMissionZip({
        missionName: file.name.replace(/\.zip$/i, ''),
        zipBytes: bytes,
        source: 'sideload',
      });
      lastArtifacts = artifacts;
      renderCotSnapshot(artifacts.cotSnapshot);
      renderKmlOverlay(artifacts.kmlPreviewFeatures);
      if (btnHandoff) {
        btnHandoff.disabled = artifacts.mbtilesFiles.length === 0 && artifacts.kmlFiles.length === 0;
      }
      showToast(`Imported ${file.name}`);
    }
    inputPkg.value = '';
  });
  btnHandoff?.addEventListener('click', async () => {
    if (!lastArtifacts) return;
    await syncCoordinator.handoffOverlaysToTak(lastArtifacts);
  });

  btnClearSlices?.addEventListener('click', async () => {
    const slices = registeredArchives.filter((a) => a.filename.toLowerCase().includes('_slice_'));
    if (slices.length === 0) return;
    let deleted = 0;
    for (const s of slices) {
      const ok = await nativeBridge.deleteDownloadedArchive(s.archiveId).catch(() => false);
      if (ok) {
        picker.unmountLoopbackArchive(s.archiveId);
        deleted += 1;
      }
    }
    renderLayersPacksList();
    await renderOfflineArchives();
    showToast(`Cleared ${deleted} saved slice${deleted === 1 ? '' : 's'}`);
  });

  const renderSafDirectories = async (): Promise<SafDirectoryEntry[]> => {
    if (!safFoldersListEl) return [];
    let dirs: SafDirectoryEntry[] = [];
    try {
      dirs = await nativeBridge.listSafDirectories();
    } catch {
      dirs = [];
    }
    const anyFat32 = dirs.some((d) => Boolean(d.isFat32));
    if (safFat32WarningEl) safFat32WarningEl.hidden = !anyFat32;
    if (dirs.length === 0) {
      safFoldersListEl.hidden = true;
      safFoldersListEl.innerHTML = '';
      return dirs;
    }
    safFoldersListEl.hidden = false;
    safFoldersListEl.innerHTML = dirs
      .map((d) => {
        const fatBadge = d.isFat32 ? ' · FAT32 (<4 GB)' : '';
        return (
          `<li>` +
          `<div style="min-width:0;flex:1;"><strong style="display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(d.displayName)}</strong>` +
          `<span class="meta telemetry-num">${d.zimCount} map${d.zimCount === 1 ? '' : 's'} · microSD/USB${fatBadge}</span></div>` +
          `<button type="button" class="btn" style="min-height:36px;padding:0 10px;font-size:12px;" data-remove-saf="${escapeHtml(d.treeUri)}">Unmount</button>` +
          `</li>`
        );
      })
      .join('');
    safFoldersListEl.querySelectorAll<HTMLButtonElement>('[data-remove-saf]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const uri = btn.dataset.removeSaf;
        if (!uri) return;
        const res = await nativeBridge.removeSafDirectory(uri);
        if (res.removed) {
          registeredArchives = await nativeBridge.getRegisteredArchives();
          await renderSafDirectories();
          await renderOfflineArchives();
          renderLayersPacksList();
          showToast('Removed external map folder');
        }
      });
    });
    return dirs;
  };

  btnAddSafFolder?.addEventListener('click', async () => {
    try {
      const res = await nativeBridge.pickZimDirectory();
      if (!res.picked) {
        if (res.error) showToast(res.error);
        return;
      }
      if (res.isFat32 && safFat32WarningEl) safFat32WarningEl.hidden = false;
      registeredArchives = await nativeBridge.getRegisteredArchives();
      for (const arch of registeredArchives) {
        if (loopbackBaseUrl) picker.mountLoopbackArchive(loopbackBaseUrl, arch);
      }
      await renderSafDirectories();
      await renderOfflineArchives();
      renderLayersPacksList();
      showToast(res.warning || `Mounted ${res.registeredCount} offline map${res.registeredCount === 1 ? '' : 's'} from external storage`);
    } catch (err) {
      showToast(`Folder mount failed: ${(err as Error).message}`);
    }
  });

  // Initial offline hydration (zero permission prompts!)
  renderCustomUiLists();
  let initialProfileId = 'hiking';
  try {
    const savedProfile = localStorage.getItem(ACTIVE_PROFILE_STORAGE_KEY);
    if (savedProfile && (savedProfile in ACTIVITY_PROFILES || customUiStore.getById(savedProfile))) {
      initialProfileId = savedProfile;
    }
  } catch { /* ignore */ }
  // Wire Unified Top + Offline CTA, Live Download Pill, Compass Reset North, & 5-Mode Floating View Dock
  btnTopOffline?.addEventListener('click', () => {
    openSheet('maps');
  });
  mobileLiveDlPill?.addEventListener('click', () => {
    openSheet('maps');
  });
  btnResetNorth?.addEventListener('click', () => {
    picker.resetNorth();
    showToast('Compass reset to North');
  });
  picker.onViewModeChange((mode) => {
    syncViewModeDockUi(mode);
    syncLayersPanelMode();
  });
  for (const btn of viewModeButtons) {
    btn.addEventListener('click', () => {
      const m = btn.dataset.viewMode as MobileViewMode | undefined;
      if (!m) return;
      picker.applyViewMode(m);
      syncViewModeDockUi(m);
      syncLayersPanelMode();
      const labels: Record<MobileViewMode, string> = {
        streets: 'Streets (2D)',
        topo: 'Topo & Contours (2D)',
        '3d-hybrid': '3D Hybrid Satellite',
        '3d-lidar': '3D LiDAR Relief',
        marine: 'Marine S-102 & NOAA ENC (Day)',
      };
      showToast(labels[m]);
    });
  }
  if (viewModeDockEl) {
    syncViewModeDockUi(picker.getViewMode());
  }

  applyProfile(initialProfileId, false);
  renderCustomUiLists();
  await gazetteer.load().catch(() => []);
  renderOriginPacks(originCatalog.getArchiveOrgFlagshipPacks());
  updateAreaSummary();
  updateSetupBannerVisibility();
  await refreshDropTransportBanner();
  renderStockQrFallback();
  try {
    renderMeshStatus(await nativeBridge.getMeshStatus());
  } catch {
    renderMeshStatus({ available: false, running: false, relayMode: 'disabled' });
  }
  try {
    const cachedSeed = await nativeBridge.getCachedSeedBootstrap();
    if (cachedSeed.cached && cachedSeed.bootstrap) {
      applyVerifiedSeedBootstrap(cachedSeed.bootstrap);
    }
  } catch { /* offline cache optional */ }
  // Non-blocking background refresh so cached seq #3 upgrades cleanly to seq #4+ on launch.
  if (nativeBridge.isNative && !isStrictOfflineAirGap()) {
    void refreshSeedBootstrapInBackground();
  }
  if (nativeBridge.isNative) {
    try {
      const activeCount = await nativeBridge.getActiveDownloadCount();
      if (activeCount > 0) {
        if (mapsDownloadStatusEl) {
          mapsDownloadStatusEl.hidden = false;
          mapsDownloadStatusEl.textContent = `Background download active (${activeCount}) — tap Cancel Download to stop.`;
        }
        if (btnMapsCancelDownload) btnMapsCancelDownload.hidden = false;
      }
    } catch { /* ignore */ }
  }
  await renderSafDirectories();
  await renderOfflineArchives();

  const companionApi = {
    nativeBridge,
    catalog,
    syncCoordinator,
    originCatalog,
    gazetteer,
    picker,
    backgroundSync,
    trackRecorder,
    privateSync,
    openSheet,
    applyProfile,
    customUiStore,
    isStrictOfflineAirGap,
    isOnlineOptInEnabled,
    setOnlineOptInEnabled: (enabled: boolean) => {
      setOnlineOptInEnabled(enabled);
      if (chkAllowOnlineMode) chkAllowOnlineMode.checked = enabled;
      if (!enabled && picker.getBasemapMode() === 'online') {
        void picker.setBasemapMode('offline');
      }
      if (nativeBridge.isNative) {
        void nativeBridge.startMeshNode(enabled ? 'default' : 'disabled')
          .then((status) => renderMeshStatus(status))
          .catch(() => {});
      }
      syncLayersBasemapButtons();
      syncLayersPanelMode();
    },
    setGlovedMode: (enabled: boolean) => {
      glovedUserOverride = true;
      isGlovedMode = enabled;
      applyDisplayModes();
    },
    renderSafDirectories,
    openProfileDropdown: (open = true) => setProfileDropdownOpen(open),
    getActiveCustomUi: () => activeCustomUi,
    setOffroadAttitude,
    applyViewMode: (mode: MobileViewMode) => {
      const res = picker.applyViewMode(mode);
      syncViewModeDockUi(res);
      syncLayersPanelMode();
      return res;
    },
    getViewMode: () => picker.getViewMode(),
    getLayerOrder: () => picker.getLayerOrder(),
    getMountedMarineEncIds: () => picker.getMountedMarineEncIds(),
    getGpuReliefActive: () => picker.getGpuReliefActive(),
    setDownloadTelemetryPreview: (state: { active: boolean; pct?: number; bytesPerSec?: number; sourceLabel?: string; speedText?: string }) => {
      updateMobileLiveDownloadPill(state);
    },
    getTrailStatus: () => picker.getMountedTrailStats(),
    setDaylightMode: () => {
      isOledMode = false;
      applyDisplayModes();
    },
    missionDrop: {
      parseMissionDropQr,
      selectFieldTransport,
      evaluateShareGuardrails,
      buildReceiverLayerChecklist,
      executeOneScanReceive,
      exportForAtak,
      formatWifiQrString,
    },
    renderCotSnapshot,
    renderKmlOverlay,
    setProjection,
    setView3dPitch,
    setTerrain3d: (enabled: boolean) => {
      picker.setTerrain3dEnabled(enabled);
      if (visTerrain3dChk) visTerrain3dChk.checked = enabled;
      syncLayersPanelMode();
      saveLayerVisPrefs();
    },
    setLayersUiMode,
    getLayersUiMode: () => layersUiMode,
    setPitch: (deg: number) => {
      setView3dPitch(deg);
    },
    getMaxPitch: () => map?.getMaxPitch?.() ?? 85,
    setMarinePreset: (id: MarineReliefPresetId) => {
      picker.setMarinePreset(id);
      syncMarinePresetVisibility();
      syncLayersPanelMode();
      saveLayerVisPrefs();
    },
    setMarineShader: (patch: Partial<MarineShaderConfig>) => {
      const next = picker.setMarineShaderConfig(patch, { skipAutoTrigger: !patch.autoMode });
      syncMarinePresetVisibility();
      syncLayersPanelMode();
      saveLayerVisPrefs();
      return next;
    },
    getMarineShader: () => picker.getMarineShaderConfig(),
    runAutoMarineRange: async (force = true) => {
      picker.setMarineShaderConfig({ preset: 'auto', autoMode: true }, { skipAutoTrigger: true });
      const res = await picker.applyAutoMarineDepthRange(force);
      syncMarinePresetVisibility();
      syncLayersPanelMode();
      saveLayerVisPrefs();
      return res;
    },
    setMarineDepthUnit: (unit: MarineDepthUnit) => {
      picker.setMarineDepthUnit(unit);
      syncMarinePresetVisibility();
      saveLayerVisPrefs();
    },
    setMarineSoundingDensity: (density: MarineSoundingDensity) => {
      picker.setMarineSoundingDensity(density);
      syncMarinePresetVisibility();
      saveLayerVisPrefs();
    },
    getMarineSoundingDensity: () => normalizeMarineSoundingDensity(picker.getLayerVisibilityState().marineSoundingDensity),
    setMarineUhdEnabled: (enabled: boolean) => {
      picker.setMarineUhdVisible(enabled);
      picker.setPaceMarineUhdEnabled(enabled);
      if (layerMarineUhdChk) layerMarineUhdChk.checked = enabled;
      syncMarinePresetVisibility();
      syncLayersPanelMode();
      saveLayerVisPrefs();
      return picker.getMarineUhdOverlayStatus(discoveredRemotePacks);
    },
    mountArchive: (base: string, archive: LoopbackArchiveSummary) => {
      loopbackBaseUrl = base.replace(/\/+$/, '');
      const existingIdx = registeredArchives.findIndex((a) => a.archiveId === archive.archiveId);
      if (existingIdx >= 0) registeredArchives[existingIdx] = archive;
      else registeredArchives.push(archive);
      picker.mountLoopbackArchive(loopbackBaseUrl, archive);
      syncLayersPanelControls();
      syncMarineUhdIndicators();
      renderLayersPacksList();
      void renderOfflineArchives();
    },
    getMarineUhdStatus: () => picker.getMarineUhdOverlayStatus(discoveredRemotePacks),
    parseCotXml,
    parseKmlToGeoJson,
    createMartiClient: (martiBaseUrl: string, bearerToken?: string) =>
      new TakMartiClient({ martiBaseUrl, bearerToken }),
    cloudAuth: {
      validateGoogleDriveScope,
      evaluateGoogleStorageQuotaWarning,
      buildGoogleDriveOAuthUrl,
      createGooglePickerSessionConfig,
      parseGooglePickerSelection,
      validateOneDriveScope,
      buildMicrosoftGraphOAuthUrl,
      validateS3CompatibleConfig,
      validateGoogleDriveConfig,
      validateOneDriveConfig,
      validateRemoteProviderConfig,
    },
    remoteRange: {
      createRemoteRangeReader,
      S3RangeReader,
      GoogleDriveRangeReader,
      OneDriveRangeReader,
      SidecarRemoteBridge,
      ZimIdxCache,
      coalesceByteSpans,
      buildRemoteSlicePlan,
    },
  };
  // Mount Proposal 2 Dedicated Layer Store, Persistent Cart, Presets & Area Scope Switcher
  const layerStoreMountEl = document.getElementById('layer-store-mount') as HTMLElement | null;
  if (layerStoreMountEl) {
    const bridgeAny = nativeBridge as unknown as {
      getDeviceStorageInfo?: () => Promise<BridgeStorageInfo>;
      getNetworkStatus?: () => Promise<BridgeNetworkStatus>;
    };
    const fetchStorageInfo = async (): Promise<BridgeStorageInfo> => {
      if (typeof bridgeAny.getDeviceStorageInfo === 'function') {
        try {
          return await bridgeAny.getDeviceStorageInfo();
        } catch {
          // Fall through to browser quota estimate
        }
      }
      try {
        if (navigator.storage?.estimate) {
          const est = await navigator.storage.estimate();
          const total = Math.max(est.quota ?? 32 * 1024 ** 3, 4 * 1024 ** 3);
          const avail = Math.max(0, total - (est.usage ?? 0));
          return {
            availableBytes: avail,
            totalBytes: total,
            safeReserveBytes: Math.min(2 * 1024 ** 3, Math.max(500 * 1024 ** 2, Math.round(total * 0.1))),
            isFat32: false,
            maxSingleFileBytes: total,
            volumeLabel: 'Device Storage',
            source: 'browser_storage_estimate',
          };
        }
      } catch {
        // Fallback below
      }
      return {
        availableBytes: 24 * 1024 ** 3,
        totalBytes: 128 * 1024 ** 3,
        safeReserveBytes: 2 * 1024 ** 3,
        isFat32: false,
        maxSingleFileBytes: 128 * 1024 ** 3,
        volumeLabel: 'Internal Storage',
        source: 'fallback',
      };
    };

    const fetchNetworkStatus = async (): Promise<BridgeNetworkStatus> => {
      if (typeof bridgeAny.getNetworkStatus === 'function') {
        try {
          return await bridgeAny.getNetworkStatus();
        } catch {
          // Fall through to navigator.connection
        }
      }
      const conn = (navigator as unknown as {
        connection?: { type?: string; effectiveType?: string; saveData?: boolean; downlink?: number };
      }).connection;
      if (!navigator.onLine) {
        return { connectionType: 'none', isExpensive: false, isConstrained: false, isMetered: false, connected: false };
      }
      const rawType = (conn?.type ?? '').toLowerCase();
      const isCell = rawType === 'cellular' || (rawType === '' && Boolean(conn?.saveData));
      return {
        connectionType: isCell ? 'cellular' : rawType === 'ethernet' ? 'ethernet' : 'wifi',
        isExpensive: isCell,
        isConstrained: Boolean(conn?.saveData),
        isMetered: isCell || Boolean(conn?.saveData),
        connected: true,
        downlinkMbps: typeof conn?.downlink === 'number' && conn.downlink > 0 ? conn.downlink : isCell ? 14 : 65,
      };
    };

    layerStoreCtrl = new LayerStoreController(layerStoreMountEl, {
      getViewBbox: () => {
        if (map) {
          const b = map.getBounds();
          return [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()];
        }
        return picker.getBbox();
      },
      getMapZoom: () => map?.getZoom() ?? 13.0,
      zoomInMap: (targetZoom = 14.2) => {
        if (map) {
          map.easeTo({ zoom: targetZoom, duration: 300 });
          window.setTimeout(() => layerStoreCtrl?.notifyMapOrAreaChanged(), 340);
        }
      },
      getPacePins: () =>
        picker.getBullseyeLocations().map((p) => ({ lat: p.lat, lon: p.lon, label: p.name })),
      getPaceRings: () =>
        picker.getPaceRings().map((r) => ({ id: r.id, radiusMi: r.radiusMi, enabled: r.enabled })),
      getPaceWideLidar: () => picker.getPaceLidarScope() === 'wide_25mi',
      ensurePacePin: () => {
        if (picker.getBullseyeLocations().length === 0) {
          const c = map?.getCenter() ?? { lng: -119.5936, lat: 37.7459 };
          picker.setBullseyePin({ role: 'primary', name: 'PACE Center', lon: c.lng, lat: c.lat });
        }
      },
      openPaceTuner: () => {
        btnAddBullseye?.click();
      },
      getPolygonVertices: () => polygonVertices,
      getPolygonAreaKm2: () =>
        polygonVertices.length >= 3 ? computePolygonAreaSqMi(polygonVertices) * 2.58999 : 0,
      ensureStarterPolygon: () => {
        if (polygonVertices.length < 3) {
          polygonVertices = picker.createStarterBoxForView();
        }
      },
      openPolygonTuner: () => {
        btnDrawPolygon?.click();
      },
      getMapServerUrl: () => getMapServerUrl(),
      getDeviceStorageInfo: fetchStorageInfo,
      getNetworkStatus: fetchNetworkStatus,
      onCartChanged: (activeIds, est, bundleViewer) => {
        activeStoreLayerIds = new Set(activeIds);
        const setChk = (id: string, val: boolean) => {
          const el = document.getElementById(id) as HTMLInputElement | null;
          if (el) el.checked = val;
        };
        const hasTerrain = activeIds.has('terrain_base') || activeIds.has('terrain_lidar');
        const hasTerrainUhd = activeIds.has('terrain_uhd');
        const hasTrails = activeIds.has('trails_fed') || activeIds.has('trails_osm');
        const hasImagery = activeIds.has('imagery');
        const hasMarine = activeIds.has('marine_charts') || activeIds.has('marine_bathy');
        const hasMarineUhd = activeIds.has('marine_s102_uhd');
        const hasHam = activeIds.has('ham');
        const hasStreets = activeIds.has('streetzim');
        const hasRouting = activeIds.has('routing');
        const hasAddresses = activeIds.has('addresses');
        const hasPois = activeIds.has('pois_core') || activeIds.has('pois_osm');
        const hasBoundaries = activeIds.has('boundaries');
        const hasLandcover = activeIds.has('landcover') || activeIds.has('rf_clutter');

        setChk('layer-terrain', hasTerrain);
        setChk('layer-terrain-uhd', hasTerrainUhd);
        setChk('layer-trails', hasTrails);
        setChk('layer-imagery', hasImagery);
        setChk('layer-marine', hasMarine);
        setChk('layer-marine-uhd', hasMarineUhd);
        setChk('layer-ham', hasHam);
        setChk('layer-streetzim', hasStreets);
        setChk('layer-routing', hasRouting);
        setChk('layer-addresses', hasAddresses);
        if (layerMarineUhdWrap) layerMarineUhdWrap.hidden = !hasMarine;
        if (chkBundleViewer) chkBundleViewer.checked = bundleViewer;

        picker.toggleLayer('terrain', hasTerrain);
        picker.toggleLayer('trails', hasTrails);
        picker.toggleLayer('imagery', hasImagery);
        picker.toggleLayer('marinezim', hasMarine);
        picker.toggleLayer('streetzim', hasStreets);
        picker.toggleLayer('routing', hasRouting);
        picker.toggleLayer('addresses', hasAddresses);
        picker.toggleLayer('pois', hasPois);
        picker.toggleLayer('boundaries', hasBoundaries);
        picker.toggleLayer('landcover', hasLandcover);
        picker.toggleLayer('ham', hasHam);
        picker.setPaceTerrainUhdEnabled(hasTerrainUhd);
        picker.setPaceMarineUhdEnabled(hasMarineUhd);
        picker.setBundleViewer(bundleViewer);
        if (sizeEstimateEl) sizeEstimateEl.textContent = `Est. ${formatBytesHuman(est.totalBytes)}`;
        if (paceTunerEstEl) paceTunerEstEl.textContent = `Est. ${formatBytesHuman(est.totalBytes)}`;
        if (polygonTunerEstEl && polygonVertices.length >= 3) {
          polygonTunerEstEl.textContent = `Est. ${formatBytesHuman(est.totalBytes)}`;
        }
      },
      onStartDownload: async (opts) => {
        pendingRequiresUnmetered = opts.requiresUnmetered;
        if (mapsDownloadStatusEl) {
          mapsDownloadStatusEl.hidden = false;
          mapsDownloadStatusEl.textContent = opts.splitLabel
            ? opts.splitLabel
            : opts.requiresUnmetered
              ? `Queued ${opts.layerIds.length} layer(s) (${formatBytesHuman(opts.est.totalBytes)}) for unmetered Wi-Fi.`
              : `Preparing ${opts.layerIds.length} layer(s) (${formatBytesHuman(opts.est.totalBytes)}) for ${opts.areaMode}…`;
        }
        if (nativeBridge.isNative || discoveredRemotePacks.length > 0) {
          btnDownloadArea?.click();
        }
      },
      showToast: (msg, ms) => showToast(msg, ms),
    });

    map?.on('moveend', () => {
      layerStoreCtrl?.notifyMapOrAreaChanged();
    });
  }

  picker.setOverlayToggleHandlers({
    onTacticalToggle: (open) => {
      document.body.classList.toggle('tactical-open', open);
      if (open) {
        if (activeTab) openSheet(null);
        setLayersPanelOpen(false);
        closeFloatingOverlays('tactical');
      }
    },
    onDriveToggle: (open) => {
      document.body.classList.toggle('drive-open', open);
      if (open) {
        if (activeTab) openSheet(null);
        setLayersPanelOpen(false);
        closeFloatingOverlays('drive');
      }
    },
  });

  fieldNotesCtrl = mountFieldNotes({
    getMapCenter: () => {
      if (map) {
        const c = map.getCenter();
        return { lat: c.lat, lon: c.lng };
      }
      const b = picker.getBbox();
      return { lat: (b[1] + b[3]) / 2, lon: (b[0] + b[2]) / 2 };
    },
    getGpsPosition: () => {
      if (gpsFocusPoint) {
        return { lat: gpsFocusPoint[1], lon: gpsFocusPoint[0] };
      }
      return null;
    },
    flyTo: (lat, lon, zoom = 14) => {
      map?.flyTo({ center: [lon, lat], zoom, duration: 500 });
    },
    getServerUrl: () => {
      const configured = getMapServerUrl();
      if (configured && configured !== DEFAULT_MAP_SERVER_URL) return configured;
      return 'http://127.0.0.1:8092';
    },
    showToast: (msg, ms) => showToast(msg, ms),
    onToggle: (open) => {
      document.body.classList.toggle('fieldnotes-open', open);
      if (open) {
        if (activeTab) openSheet(null);
        setLayersPanelOpen(false);
        closeFloatingOverlays('fieldnotes');
      }
    },
  });

  (window as unknown as Record<string, unknown>).__nosignalCompanion = {
    ...companionApi,
    getMap: () => map,
    layerStore: layerStoreCtrl,
    fieldNotes: fieldNotesCtrl,
  };
  (window as unknown as Record<string, unknown>).__terrazimCompanion = {
    ...companionApi,
    getMap: () => map,
    layerStore: layerStoreCtrl,
    fieldNotes: fieldNotesCtrl,
  };
}

void initCompanionApp();
