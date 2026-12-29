(() => {
  "use strict";

  const tauri = window.__TAURI__;
  const invoke = tauri && tauri.core ? tauri.core.invoke : null;
  const listen = tauri && tauri.event ? tauri.event.listen : null;

  const ZION_CENTER = [-113.026, 37.298];
  const DEFAULT_INNER_MI = 12;
  const DEFAULT_OUTER_MI = 40;

  const els = {
    bootView: document.getElementById("boot-view"),
    bootSpinner: document.getElementById("boot-spinner"),
    bootTitle: document.getElementById("boot-title"),
    bootSubtitle: document.getElementById("boot-subtitle"),
    bootError: document.getElementById("boot-error"),
    metaEndpoint: document.getElementById("meta-endpoint"),
    metaBinary: document.getElementById("meta-binary"),
    metaZimDir: document.getElementById("meta-zim-dir"),
    metaLogPath: document.getElementById("meta-log-path"),
    btnBootRestart: document.getElementById("btn-boot-restart"),
    btnBootFolder: document.getElementById("btn-boot-folder"),

    mapView: document.getElementById("map-view"),
    mapFrame: document.getElementById("map-frame"),
    mapMissingPanel: document.getElementById("map-missing-panel"),
    btnMapGoStore: document.getElementById("btn-map-go-store"),
    btnMapImport: document.getElementById("btn-map-import"),

    floatingChrome: document.getElementById("floating-chrome"),
    statusPill: document.getElementById("status-pill"),
    statusText: document.getElementById("status-text"),
    searchInput: document.getElementById("floating-search-input"),
    btnSearchClear: document.getElementById("btn-search-clear"),
    searchResults: document.getElementById("floating-search-results"),
    btnTopOfflineMaps: document.getElementById("btn-top-offline-maps"),
    syncBadge: document.getElementById("sync-badge"),
    liveDlPill: document.getElementById("live-dl-pill"),
    liveDlSpeed: document.getElementById("live-dl-speed"),
    liveDlPct: document.getElementById("live-dl-pct"),
    liveDlSource: document.getElementById("live-dl-source"),
    airgapIndicator: document.getElementById("airgap-indicator"),

    firstRunCard: document.getElementById("first-run-card"),
    btnOnboardPickArea: document.getElementById("btn-onboard-pick-area"),
    btnOnboardZion: document.getElementById("btn-onboard-zion"),
    btnOnboardDismiss: document.getElementById("btn-onboard-dismiss"),

    missingPackPill: document.getElementById("missing-pack-pill"),
    missingPackText: document.getElementById("missing-pack-text"),
    btnMissingPackCta: document.getElementById("btn-missing-pack-cta"),
    btnMissingPackDismiss: document.getElementById("btn-missing-pack-dismiss"),

    viewDockButtons: Array.from(document.querySelectorAll("[data-view-mode]")),
    railDownload: document.getElementById("rail-download"),
    railLayers: document.getElementById("rail-layers"),
    railDrive: document.getElementById("rail-drive"),
    railHam: document.getElementById("rail-ham"),
    railMesh: document.getElementById("rail-mesh"),
    railArchiveBadge: document.getElementById("rail-archive-badge"),
    railLocate: document.getElementById("rail-locate"),
    railCompass: document.getElementById("rail-compass"),
    railZoomIn: document.getElementById("rail-zoom-in"),
    railZoomOut: document.getElementById("rail-zoom-out"),

    downloadDrawer: document.getElementById("download-drawer"),
    btnCloseDownloadDrawer: document.getElementById("btn-close-download-drawer"),
    storeFrame: document.getElementById("store-frame"),

    meshDrawer: document.getElementById("mesh-drawer"),
    btnMeshSubConsole: document.getElementById("btn-mesh-sub-console"),
    btnMeshSubLibrary: document.getElementById("btn-mesh-sub-library"),
    archiveCount: document.getElementById("archive-count"),
    btnImport: document.getElementById("btn-import"),
    btnFolder: document.getElementById("btn-folder"),
    btnRestart: document.getElementById("btn-restart"),
    btnMeshExpand: document.getElementById("btn-mesh-expand"),
    btnCloseMeshDrawer: document.getElementById("btn-close-mesh-drawer"),
    meshView: document.getElementById("mesh-view"),
    meshFrame: document.getElementById("mesh-frame"),
    libraryView: document.getElementById("library-view"),
    libBaseUrl: document.getElementById("lib-base-url"),
    archiveList: document.getElementById("archive-list"),
    emptyLibrary: document.getElementById("empty-library"),
    btnEmptyImport: document.getElementById("btn-empty-import"),
    btnOpenMeshWin: document.getElementById("btn-open-mesh-win"),
    btnRefreshLib: document.getElementById("btn-refresh-lib"),

    driveOverlay: document.getElementById("drive-overlay"),
    btnDriveBack: document.getElementById("btn-drive-back"),
    driveFrame: document.getElementById("drive-frame"),
    driveMissingPanel: document.getElementById("drive-missing-panel"),
    btnDriveGoStore: document.getElementById("btn-drive-go-store"),
    btnDriveImport: document.getElementById("btn-drive-import"),

    hamOverlay: document.getElementById("ham-overlay"),
    btnHamBack: document.getElementById("btn-ham-back"),
    hamFrame: document.getElementById("ham-frame"),
    hamMissingPanel: document.getElementById("ham-missing-panel"),
    btnHamGoStore: document.getElementById("btn-ham-go-store"),
    btnHamImport: document.getElementById("btn-ham-import"),

    dropOverlay: document.getElementById("drop-overlay"),
    toast: document.getElementById("toast"),
  };

  // Unified mutually exclusive panel state:
  // "none" | "download" | "layers" | "mesh" | "drive" | "ham"
  let activePanel = "none";
  let meshSubTab = "console"; // "console" | "library"
  let meshWide = false;

  let loadedMapUrl = null;
  let loadedStoreUrl = null;
  let loadedDriveUrl = null;
  let loadedHamUrl = null;
  let loadedMeshUrl = null;
  let mapFrameReady = false;
  let storeFrameReady = false;

  // Per-launch cache-buster so upgraded macOS WKWebView instances never reuse a stale
  // NetworkCache entry for /content/{viewer}/index.html across app versions or restarts.
  const SESSION_CACHE_NONCE = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
  let frameCacheEpoch = 0;

  let pendingStoreIntent = null;
  let pendingPickArea = null;
  let pendingFlyTo = null;
  let lastStatus = null;
  let lastArchivesSignature = null;
  let pollTimer = null;
  let pollInFlight = false;
  let syncJobsTimer = null;
  let syncJobsInFlight = false;
  let hadActiveSyncJobs = false;
  let toastTimer = null;
  let searchDebounce = null;

  let onboardingDismissed = false;
  let missingPackState = null; // { need: "3d-terrain" | "imagery", center?: [number, number], zoom?: number }

  let mapState = {
    viewMode: "streets",
    hasTerrain: false,
    hasLidar: false,
    hasImagery: false,
    hasStreets: false,
    hasRegionalPacks: false,
    airgapOnly: false,
    center: null,
    zoom: 4,
    pitch: 0,
    bearing: 0,
    regionCount: 0,
  };

  function showToast(message, kind = "ok") {
    els.toast.textContent = message;
    els.toast.className = `toast ${kind === "err" ? "toast-err" : "toast-ok"}`;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      els.toast.classList.add("hidden");
    }, 4500);
  }

  function formatBytes(bytes) {
    if (typeof bytes !== "number" || !Number.isFinite(bytes)) return "—";
    const units = ["B", "KB", "MB", "GB", "TB"];
    let val = bytes;
    let idx = 0;
    while (val >= 1024 && idx < units.length - 1) {
      val /= 1024;
      idx += 1;
    }
    return `${val.toFixed(idx === 0 ? 0 : 1)} ${units[idx]}`;
  }

  function postToMapFrame(msg) {
    if (!lastStatus || !lastStatus.base_url || !els.mapFrame.contentWindow) return false;
    try {
      els.mapFrame.contentWindow.postMessage(msg, lastStatus.base_url);
      return true;
    } catch {
      return false;
    }
  }

  function postToStoreFrame(msg) {
    if (!lastStatus || !lastStatus.base_url || !els.storeFrame.contentWindow) return false;
    try {
      els.storeFrame.contentWindow.postMessage(msg, lastStatus.base_url);
      return true;
    } catch {
      return false;
    }
  }

  function sanitizeCenter(raw) {
    if (!Array.isArray(raw) || raw.length !== 2) return undefined;
    const lon = Number(raw[0]);
    const lat = Number(raw[1]);
    if (!Number.isFinite(lon) || !Number.isFinite(lat)) return undefined;
    return [lon, lat];
  }

  function sanitizeBbox(raw) {
    if (!Array.isArray(raw) || raw.length !== 4) return undefined;
    const nums = raw.map(Number);
    if (!nums.every(Number.isFinite)) return undefined;
    return [nums[0], nums[1], nums[2], nums[3]];
  }

  function sanitizePolygon(raw) {
    if (!Array.isArray(raw) || raw.length < 3) return undefined;
    const pts = [];
    for (const p of raw) {
      const c = sanitizeCenter(p);
      if (!c) return undefined;
      pts.push(c);
    }
    return pts;
  }

  function sanitizeStoreIntent(raw) {
    const intent = raw && raw.intent === "3d" ? "3d" : "default";
    const step = raw && Number(raw.step) === 2 ? 2 : raw && Number(raw.step) === 1 ? 1 : undefined;
    const areaMode =
      raw && (raw.areaMode === "pace" || raw.areaMode === "polygon" || raw.areaMode === "state")
        ? raw.areaMode
        : undefined;
    const bbox = raw ? sanitizeBbox(raw.bbox) : undefined;
    const innerBbox = raw ? sanitizeBbox(raw.innerBbox) : undefined;
    const outerBbox = raw ? sanitizeBbox(raw.outerBbox) : undefined;
    const center = raw ? sanitizeCenter(raw.center) : undefined;
    const zoom =
      raw && raw.zoom !== undefined && raw.zoom !== null && Number.isFinite(Number(raw.zoom))
        ? Number(raw.zoom)
        : undefined;
    const radiusMiles =
      raw && raw.radiusMiles !== undefined && Number.isFinite(Number(raw.radiusMiles)) && Number(raw.radiusMiles) > 0
        ? Number(raw.radiusMiles)
        : undefined;
    const innerRadiusMiles =
      raw && raw.innerRadiusMiles !== undefined && Number.isFinite(Number(raw.innerRadiusMiles)) && Number(raw.innerRadiusMiles) > 0
        ? Number(raw.innerRadiusMiles)
        : undefined;
    const outerRadiusMiles =
      raw && raw.outerRadiusMiles !== undefined && Number.isFinite(Number(raw.outerRadiusMiles)) && Number(raw.outerRadiusMiles) > 0
        ? Number(raw.outerRadiusMiles)
        : undefined;
    const polygon = raw ? sanitizePolygon(raw.polygon) : undefined;
    return {
      intent,
      step,
      areaMode,
      bbox,
      innerBbox,
      outerBbox,
      center,
      zoom,
      radiusMiles,
      innerRadiusMiles,
      outerRadiusMiles,
      polygon,
    };
  }

  function getFrameCacheBuster() {
    const ver =
      lastStatus && typeof lastStatus.app_version === "string" && lastStatus.app_version.trim()
        ? lastStatus.app_version.trim()
        : "desktop";
    return frameCacheEpoch > 0
      ? `${ver}-${SESSION_CACHE_NONCE}-${frameCacheEpoch}`
      : `${ver}-${SESSION_CACHE_NONCE}`;
  }

  function withCacheBuster(rawUrl) {
    if (!rawUrl) return null;
    const tag = getFrameCacheBuster();
    try {
      const u = new URL(rawUrl);
      u.searchParams.set("v", tag);
      return u.toString();
    } catch {
      const sep = rawUrl.includes("?") ? "&" : "?";
      return `${rawUrl}${sep}v=${encodeURIComponent(tag)}`;
    }
  }

  function buildDesktopMapUrl(rawUrl) {
    if (!rawUrl) return null;
    const tag = getFrameCacheBuster();
    try {
      const u = new URL(rawUrl);
      u.searchParams.set("embed", "desktop");
      u.searchParams.set("v", tag);
      return u.toString();
    } catch {
      const sep = rawUrl.includes("?") ? "&" : "?";
      return `${rawUrl}${sep}embed=desktop&v=${encodeURIComponent(tag)}`;
    }
  }

  function buildStoreDrawerUrl(meshUrl, intentPayload) {
    try {
      const u = new URL(meshUrl);
      u.searchParams.set("view", "store");
      u.searchParams.set("embed", "drawer");
      if (intentPayload && intentPayload.intent === "3d") {
        u.searchParams.set("intent", "3d");
      }
      if (intentPayload && intentPayload.step === 2) {
        u.searchParams.set("step", "2");
      }
      if (intentPayload && intentPayload.areaMode) {
        u.searchParams.set("areaMode", intentPayload.areaMode);
      }
      if (intentPayload && intentPayload.bbox) {
        u.searchParams.set("bbox", intentPayload.bbox.join(","));
      }
      if (intentPayload && intentPayload.center) {
        u.searchParams.set("lon", String(intentPayload.center[0]));
        u.searchParams.set("lat", String(intentPayload.center[1]));
      }
      if (intentPayload && typeof intentPayload.zoom === "number") {
        u.searchParams.set("zoom", String(intentPayload.zoom));
      }
      const rad = intentPayload && (intentPayload.innerRadiusMiles || intentPayload.radiusMiles);
      if (typeof rad === "number" && Number.isFinite(rad)) {
        u.searchParams.set("radius", String(rad));
      }
      return u.toString();
    } catch {
      const sep = meshUrl.includes("?") ? "&" : "?";
      return `${meshUrl}${sep}view=store&embed=drawer`;
    }
  }

  function hasRegionalArchiveInStatus(status) {
    if (!status || !Array.isArray(status.archives)) return false;
    return status.archives.some((item) => {
      if (item.is_ui_pack) return false;
      const id = String(item.archive_id || "").toLowerCase();
      if (!id || id.includes("world_base") || id.includes("basemap_world")) return false;
      return true;
    });
  }

  function resolveAppUrls(status) {
    if (!status) return { mapViewerUrl: null, driveNavUrl: null, hamRfUrl: null };
    const hasExplicitMap = Object.prototype.hasOwnProperty.call(status, "map_viewer_url");
    const hasExplicitDrive = Object.prototype.hasOwnProperty.call(status, "drive_nav_url");
    const hasExplicitHam = Object.prototype.hasOwnProperty.call(status, "ham_rf_url");
    let mapViewerUrl = hasExplicitMap ? status.map_viewer_url || null : null;
    let driveNavUrl = hasExplicitDrive ? status.drive_nav_url || null : null;
    let hamRfUrl = hasExplicitHam ? status.ham_rf_url || null : null;
    if (hasExplicitMap && hasExplicitDrive && hasExplicitHam) {
      return { mapViewerUrl, driveNavUrl, hamRfUrl };
    }
    const archives = Array.isArray(status.archives) ? status.archives : [];
    let fallbackUiUrl = null;
    for (const item of archives) {
      const id = String(item.archive_id || "").toLowerCase();
      if (!id) continue;
      if (id === "openmapzim_viewer" || id.startsWith("openmapzim_viewer.") || id.startsWith("nosignal_viewer")) {
        if (!hasExplicitMap && !mapViewerUrl) {
          mapViewerUrl = `${status.base_url}/content/${item.archive_id}/index.html`;
        }
      } else if (id === "nosignal_ui_drive" || id.startsWith("nosignal_ui_drive.")) {
        if (!hasExplicitDrive && !driveNavUrl) {
          driveNavUrl = `${status.base_url}/content/${item.archive_id}/index.html`;
        }
      } else if (id === "nosignal_ui_ham" || id.startsWith("nosignal_ui_ham.")) {
        if (!hasExplicitHam && !hamRfUrl) {
          hamRfUrl = `${status.base_url}/content/${item.archive_id}/index.html`;
        }
      } else if (item.is_ui_pack && !fallbackUiUrl) {
        fallbackUiUrl = item.viewer_url || `${status.base_url}/content/${item.archive_id}/index.html`;
      }
    }
    if (!hasExplicitMap && !mapViewerUrl && fallbackUiUrl) {
      mapViewerUrl = fallbackUiUrl;
    }
    return { mapViewerUrl, driveNavUrl, hamRfUrl };
  }

  function syncEmbeddedFrames(forceReloadMaps = false) {
    if (!lastStatus || !lastStatus.healthy) return;
    if (forceReloadMaps) {
      frameCacheEpoch += 1;
    }
    const { mapViewerUrl, driveNavUrl, hamRfUrl } = resolveAppUrls(lastStatus);

    const desktopMapUrl = buildDesktopMapUrl(mapViewerUrl);
    if (desktopMapUrl) {
      els.mapMissingPanel.classList.add("hidden");
      els.mapFrame.classList.remove("hidden");
      if (loadedMapUrl !== desktopMapUrl || (forceReloadMaps && loadedMapUrl)) {
        mapFrameReady = false;
        loadedMapUrl = desktopMapUrl;
        els.mapFrame.src = desktopMapUrl;
      }
    } else {
      mapFrameReady = false;
      loadedMapUrl = null;
      els.mapFrame.removeAttribute("src");
      els.mapFrame.classList.add("hidden");
      els.mapMissingPanel.classList.remove("hidden");
    }

    if (activePanel === "download" && !loadedStoreUrl && lastStatus.mesh_url) {
      storeFrameReady = false;
      loadedStoreUrl = buildStoreDrawerUrl(lastStatus.mesh_url, pendingStoreIntent);
      els.storeFrame.src = loadedStoreUrl;
    }

    if (activePanel === "mesh" && loadedMeshUrl !== lastStatus.mesh_url && lastStatus.mesh_url) {
      loadedMeshUrl = lastStatus.mesh_url;
      els.meshFrame.src = lastStatus.mesh_url;
    }

    const bustedDriveUrl = withCacheBuster(driveNavUrl);
    if (bustedDriveUrl) {
      els.driveMissingPanel.classList.add("hidden");
      els.driveFrame.classList.remove("hidden");
      if (activePanel === "drive" && (loadedDriveUrl !== bustedDriveUrl || forceReloadMaps)) {
        loadedDriveUrl = bustedDriveUrl;
        els.driveFrame.src = bustedDriveUrl;
      } else if (forceReloadMaps && loadedDriveUrl) {
        loadedDriveUrl = bustedDriveUrl;
        els.driveFrame.src = bustedDriveUrl;
      }
    } else {
      loadedDriveUrl = null;
      els.driveFrame.removeAttribute("src");
      els.driveFrame.classList.add("hidden");
      els.driveMissingPanel.classList.remove("hidden");
    }

    const bustedHamUrl = withCacheBuster(hamRfUrl);
    if (bustedHamUrl) {
      els.hamMissingPanel.classList.add("hidden");
      els.hamFrame.classList.remove("hidden");
      if (activePanel === "ham" && (loadedHamUrl !== bustedHamUrl || forceReloadMaps)) {
        loadedHamUrl = bustedHamUrl;
        els.hamFrame.src = bustedHamUrl;
      } else if (forceReloadMaps && loadedHamUrl) {
        loadedHamUrl = bustedHamUrl;
        els.hamFrame.src = bustedHamUrl;
      }
    } else {
      loadedHamUrl = null;
      els.hamFrame.removeAttribute("src");
      els.hamFrame.classList.add("hidden");
      els.hamMissingPanel.classList.remove("hidden");
    }
  }

  function updateViewDockUi(mode) {
    for (const btn of els.viewDockButtons) {
      const isActive = btn.dataset.viewMode === mode;
      btn.classList.toggle("active", isActive);
      btn.setAttribute("aria-pressed", String(isActive));
    }
  }

  function renderOnboardingAndMissingPill() {
    const healthy = Boolean(lastStatus && lastStatus.healthy);
    const hasRegional = mapState.hasRegionalPacks || hasRegionalArchiveInStatus(lastStatus);
    const anyPanelOpen = activePanel !== "none";

    if (healthy && missingPackState && !anyPanelOpen) {
      els.missingPackPill.classList.remove("hidden");
      els.firstRunCard.classList.add("hidden");
      return;
    }
    els.missingPackPill.classList.add("hidden");

    const showOnboarding =
      healthy &&
      !hasRegional &&
      !onboardingDismissed &&
      !anyPanelOpen &&
      Boolean(loadedMapUrl);
    els.firstRunCard.classList.toggle("hidden", !showOnboarding);
  }

  function setMeshSubTab(sub) {
    meshSubTab = sub;
    const isConsole = sub === "console";
    els.btnMeshSubConsole.classList.toggle("active", isConsole);
    els.btnMeshSubConsole.setAttribute("aria-selected", String(isConsole));
    els.btnMeshSubLibrary.classList.toggle("active", !isConsole);
    els.btnMeshSubLibrary.setAttribute("aria-selected", String(!isConsole));
    els.meshView.classList.toggle("hidden", !isConsole);
    els.libraryView.classList.toggle("hidden", isConsole);
    if (!isConsole) {
      pollStatus();
    }
  }

  function renderPanels() {
    const healthy = Boolean(lastStatus && lastStatus.healthy);
    els.bootView.classList.toggle("hidden", healthy);
    els.mapView.classList.toggle("hidden", !healthy);

    const fullOverlayOpen = activePanel === "drive" || activePanel === "ham";
    els.floatingChrome.classList.toggle("hidden", !healthy || fullOverlayOpen);

    els.downloadDrawer.classList.toggle("hidden", !healthy || activePanel !== "download");
    els.meshDrawer.classList.toggle("hidden", !healthy || activePanel !== "mesh");
    els.meshDrawer.classList.toggle("drawer-wide", meshWide);
    els.driveOverlay.classList.toggle("hidden", !healthy || activePanel !== "drive");
    els.hamOverlay.classList.toggle("hidden", !healthy || activePanel !== "ham");

    document.body.classList.toggle("drawer-download-open", healthy && activePanel === "download");
    document.body.classList.toggle("drawer-mesh-open", healthy && activePanel === "mesh");
    document.body.classList.toggle("drawer-mesh-wide", healthy && activePanel === "mesh" && meshWide);

    const railMap = [
      ["download", els.railDownload],
      ["layers", els.railLayers],
      ["drive", els.railDrive],
      ["ham", els.railHam],
      ["mesh", els.railMesh],
    ];
    for (const [key, btn] of railMap) {
      const isOn = activePanel === key;
      btn.classList.toggle("active", isOn);
      btn.setAttribute("aria-pressed", String(isOn));
    }

    els.airgapIndicator.classList.toggle("hidden", !mapState.airgapOnly);
    updateViewDockUi(mapState.viewMode);
    renderOnboardingAndMissingPill();
  }

  function setActivePanel(nextPanel) {
    const prev = activePanel;
    if (prev === "layers" && nextPanel !== "layers") {
      postToMapFrame({ type: "nosignal:toggle-layers-panel", open: false });
    }
    if (prev === "download" && nextPanel !== "download") {
      pendingPickArea = null;
      postToMapFrame({ type: "nosignal:cancel-pick-area" });
    }

    activePanel = nextPanel;
    if (nextPanel !== "none") {
      missingPackState = null;
      els.searchResults.classList.add("hidden");
    }

    syncEmbeddedFrames(false);
    if (nextPanel === "layers") {
      postToMapFrame({ type: "nosignal:toggle-layers-panel", open: true });
    }
    renderPanels();
  }

  function openDownloadDrawer(opts = {}) {
    const intentPayload = sanitizeStoreIntent({
      intent: opts.intent || "default",
      step: opts.step,
      areaMode: opts.areaMode || "pace",
      bbox: opts.bbox,
      innerBbox: opts.innerBbox,
      outerBbox: opts.outerBbox,
      center: opts.center || mapState.center,
      zoom: opts.zoom ?? mapState.zoom,
      radiusMiles: opts.radiusMiles || DEFAULT_INNER_MI,
      innerRadiusMiles: opts.innerRadiusMiles || DEFAULT_INNER_MI,
      outerRadiusMiles: opts.outerRadiusMiles || DEFAULT_OUTER_MI,
      polygon: opts.polygon,
    });
    pendingStoreIntent = intentPayload;

    const shouldActivatePicker = opts.activatePicker !== false;
    if (shouldActivatePicker) {
      const pickMsg = {
        type: "nosignal:pick-area",
        intent: intentPayload.intent,
        mode: opts.mode === "polygon" || intentPayload.areaMode === "polygon" ? "polygon" : "pace",
        center: intentPayload.center,
        innerRadiusMiles: intentPayload.innerRadiusMiles || DEFAULT_INNER_MI,
        outerRadiusMiles: intentPayload.outerRadiusMiles || DEFAULT_OUTER_MI,
        radiusMiles: intentPayload.innerRadiusMiles || DEFAULT_INNER_MI,
        outerEnabled: opts.outerEnabled !== false,
        bbox: intentPayload.bbox,
      };
      if (mapFrameReady) {
        postToMapFrame(pickMsg);
      } else {
        pendingPickArea = pickMsg;
      }
    }

    setActivePanel("download");

    if (loadedStoreUrl && storeFrameReady) {
      postToStoreFrame({
        type: "nosignal:store-intent",
        ...intentPayload,
      });
    }
  }

  function showMissingPackNotice(data) {
    const rawNeed = data && typeof data.need === "string" ? data.need : "3d-terrain";
    const need = rawNeed === "imagery" || rawNeed === "marine" ? rawNeed : "3d-terrain";
    missingPackState = {
      need,
      center: sanitizeCenter(data && data.center) || mapState.center || undefined,
      zoom: data && Number.isFinite(Number(data.zoom)) ? Number(data.zoom) : mapState.zoom,
    };
    if (need === "imagery") {
      els.missingPackText.textContent = "No offline satellite imagery here";
      els.btnMissingPackCta.textContent = "Download Hero 3D Slice →";
    } else if (need === "marine") {
      els.missingPackText.textContent = "No offline marine charts / bathymetry here";
      els.btnMissingPackCta.textContent = "Download Marine Charts →";
    } else {
      els.missingPackText.textContent = "No offline 3D terrain here";
      els.btnMissingPackCta.textContent = "Download 12 mi Hero 3D Slice →";
    }
    renderOnboardingAndMissingPill();
  }

  function setViewMode(mode) {
    if (!["streets", "topo", "3d-hybrid", "3d-lidar", "marine"].includes(mode)) return;
    if (activePanel === "drive" || activePanel === "ham") {
      setActivePanel("none");
    }
    missingPackState = null;
    if (mode === "streets" || mode === "topo" || mode === "marine") {
      mapState.viewMode = mode;
      updateViewDockUi(mode);
    }
    postToMapFrame({ type: "nosignal:set-view-mode", mode });
    renderOnboardingAndMissingPill();
  }

  function classifyArchiveBadge(item) {
    const id = String(item.archive_id || "").toLowerCase();
    if (id === "openmapzim_viewer" || id.startsWith("openmapzim_viewer.") || id.startsWith("nosignal_viewer")) {
      return { label: "Map Viewer UI", cls: "badge-viewer", target: "map" };
    }
    if (id === "nosignal_ui_drive" || id.startsWith("nosignal_ui_drive.")) {
      return { label: "Drive Nav UI", cls: "badge-viewer", target: "drive" };
    }
    if (id === "nosignal_ui_ham" || id.startsWith("nosignal_ui_ham.")) {
      return { label: "HAM RF UI", cls: "badge-viewer", target: "ham" };
    }
    if (item.is_ui_pack) {
      return { label: "Viewer UI", cls: "badge-viewer", target: "map" };
    }
    if (item.has_viewer !== false) {
      return { label: "Offline Map Pack", cls: "badge-data", target: "map" };
    }
    return { label: "Data Pack", cls: "badge-data", target: null };
  }

  function buildArchiveCard(item) {
    const card = document.createElement("article");
    card.className = "archive-card";
    card.dataset.archiveId = item.archive_id || "";

    const head = document.createElement("div");
    head.className = "archive-head";

    const title = document.createElement("div");
    title.className = "archive-title";
    title.textContent = item.title || item.archive_id;

    const info = classifyArchiveBadge(item);
    const badge = document.createElement("span");
    badge.className = `archive-badge ${info.cls}`;
    badge.textContent = info.label;
    head.append(title, badge);

    const meta = document.createElement("div");
    meta.className = "archive-meta mono";
    const fileSpan = document.createElement("span");
    fileSpan.textContent = item.filename;
    const sizeSpan = document.createElement("span");
    sizeSpan.textContent = formatBytes(item.size_bytes);
    meta.append(fileSpan, sizeSpan);

    const actions = document.createElement("div");
    actions.className = "archive-actions";

    const hasViewer = item.has_viewer !== false;
    if (item.is_ui_pack) {
      const openBtn = document.createElement("button");
      openBtn.type = "button";
      openBtn.className = "btn btn-accent btn-xs";
      if (info.target === "drive") {
        openBtn.textContent = "Open Drive Nav";
        openBtn.addEventListener("click", () => setActivePanel("drive"));
      } else if (info.target === "ham") {
        openBtn.textContent = "Open HAM RF";
        openBtn.addEventListener("click", () => setActivePanel("ham"));
      } else {
        openBtn.textContent = "Open Map";
        openBtn.addEventListener("click", () => setActivePanel("none"));
      }

      const popBtn = document.createElement("button");
      popBtn.type = "button";
      popBtn.className = "btn btn-xs";
      popBtn.textContent = "Pop Out Window";
      popBtn.addEventListener("click", () =>
        openViewerWindow(item.viewer_url, item.title || item.archive_id)
      );
      actions.append(openBtn, popBtn);
    } else if (hasViewer) {
      const exploreBtn = document.createElement("button");
      exploreBtn.type = "button";
      exploreBtn.className = "btn btn-accent btn-xs";
      exploreBtn.textContent = "Explore on Map";
      exploreBtn.addEventListener("click", () => setActivePanel("none"));

      const popBtn = document.createElement("button");
      popBtn.type = "button";
      popBtn.className = "btn btn-xs";
      popBtn.textContent = "Pop Out Window";
      popBtn.addEventListener("click", () =>
        openViewerWindow(item.viewer_url, item.title || item.archive_id)
      );
      actions.append(exploreBtn, popBtn);
    } else {
      const meshBtn = document.createElement("button");
      meshBtn.type = "button";
      meshBtn.className = "btn btn-xs";
      meshBtn.textContent = "Open in Mesh Console";
      meshBtn.addEventListener("click", () => setMeshSubTab("console"));
      actions.append(meshBtn);
    }

    card.append(head, meta, actions);
    return card;
  }

  function renderArchives(status) {
    const archives = Array.isArray(status.archives) ? status.archives : [];
    const countStr = String(archives.length);
    els.archiveCount.textContent = countStr;
    els.railArchiveBadge.textContent = countStr;
    els.libBaseUrl.textContent = status.base_url;

    const signature = JSON.stringify({
      base_url: status.base_url,
      archives: archives.map((a) => [
        a.archive_id,
        a.title,
        a.filename,
        a.viewer_url,
        Boolean(a.is_ui_pack),
        a.has_viewer !== false,
        a.size_bytes ?? null,
      ]),
    });
    if (signature === lastArchivesSignature) {
      return;
    }
    lastArchivesSignature = signature;

    els.archiveList.textContent = "";
    if (archives.length === 0) {
      els.emptyLibrary.classList.remove("hidden");
      return;
    }
    els.emptyLibrary.classList.add("hidden");

    const uiPacks = archives.filter((a) => Boolean(a.is_ui_pack));
    const dataPacks = archives.filter((a) => !a.is_ui_pack);

    if (uiPacks.length > 0) {
      const sec = document.createElement("section");
      const h = document.createElement("h3");
      h.className = "library-section-heading";
      h.textContent = "Viewer Apps";
      const grid = document.createElement("div");
      grid.className = "archive-grid";
      for (const item of uiPacks) {
        grid.append(buildArchiveCard(item));
      }
      sec.append(h, grid);
      els.archiveList.append(sec);
    }

    if (dataPacks.length > 0) {
      const sec = document.createElement("section");
      const h = document.createElement("h3");
      h.className = "library-section-heading";
      h.textContent = "Offline Map & Data Packs";
      const grid = document.createElement("div");
      grid.className = "archive-grid";
      for (const item of dataPacks) {
        grid.append(buildArchiveCard(item));
      }
      sec.append(h, grid);
      els.archiveList.append(sec);
    }
  }

  function applyStatus(status) {
    lastStatus = status;

    els.metaEndpoint.textContent = status.base_url;
    els.metaBinary.textContent = status.binary_path
      ? `${status.binary_source || "local"} · ${status.binary_path}`
      : "Not resolved";
    els.metaZimDir.textContent = status.zim_dir || "—";
    els.metaLogPath.textContent = status.log_path || "—";

    els.statusPill.className = `status-pill status-${status.state} has-tip tip-bottom`;
    if (status.healthy) {
      els.statusText.textContent = `Online · :${status.port}`;
      syncEmbeddedFrames(false);
      if (!syncJobsTimer && !syncJobsInFlight) {
        pollSyncJobs();
      }
    } else if (status.running) {
      els.statusText.textContent = `Starting · :${status.port}`;
      els.bootSpinner.classList.remove("paused");
      els.bootTitle.textContent = "Starting NoSignalMesh Node";
      els.bootSubtitle.textContent = `Polling ${status.health_url}…`;
    } else {
      els.statusText.textContent = "Offline";
      els.bootSpinner.classList.add("paused");
      els.bootTitle.textContent = "Local Node Unavailable";
      els.bootSubtitle.textContent = "Check binary resolution or node log below, then click Restart.";
    }

    if (status.last_error) {
      els.bootError.textContent = status.last_error;
      els.bootError.classList.remove("hidden");
    } else {
      els.bootError.classList.add("hidden");
    }

    renderArchives(status);
    renderPanels();
  }

  function formatThroughputKib(kibPerSec) {
    const k = Number(kibPerSec) || 0;
    if (k >= 1024) return `${(k / 1024).toFixed(1)} MB/s`;
    if (k >= 10) return `${Math.round(k)} KB/s`;
    if (k > 0) return `${k.toFixed(1)} KB/s`;
    return "0 KB/s";
  }

  function classifyPrimaryTransferSource(activeJobs) {
    let lanBytes = 0;
    let p2pBytes = 0;
    let r2Bytes = 0;
    let hasLanKind = false;
    let hasP2pKind = false;

    for (const j of activeJobs) {
      const kinds = Array.isArray(j.path_kinds) ? j.path_kinds : [];
      if (kinds.includes("lan_mdns") || kinds.includes("lan_direct")) hasLanKind = true;
      if (kinds.includes("quic_direct") || kinds.includes("iroh_relay")) hasP2pKind = true;
      const contribs = j.peer_contributions && typeof j.peer_contributions === "object"
        ? j.peer_contributions
        : {};
      for (const [peerKey, rawBytes] of Object.entries(contribs)) {
        const b = Number(rawBytes) || 0;
        if (peerKey === "webseed_http") {
          r2Bytes += b;
        } else if (peerKey.startsWith("lan:")) {
          lanBytes += b;
        } else {
          p2pBytes += b;
        }
      }
    }

    if (lanBytes > 0 || (hasLanKind && lanBytes >= p2pBytes && lanBytes >= r2Bytes)) {
      return { label: "LAN", cls: "src-lan" };
    }
    if (p2pBytes > 0 || (hasP2pKind && p2pBytes >= r2Bytes)) {
      return { label: "P2P", cls: "src-p2p" };
    }
    return { label: "R2", cls: "src-r2" };
  }

  function renderLiveDownloadPill(jobs) {
    if (!els.liveDlPill) return;
    const active = (Array.isArray(jobs) ? jobs : []).filter((j) =>
      ["running", "queued", "verifying"].includes(String(j.status || "").toLowerCase())
    );

    if (els.syncBadge) {
      els.syncBadge.textContent = String(active.length);
      els.syncBadge.classList.toggle("hidden", active.length === 0);
    }

    if (active.length === 0) {
      els.liveDlPill.classList.add("hidden");
      if (hadActiveSyncJobs) {
        hadActiveSyncJobs = false;
        lastArchivesSignature = null;
        postToMapFrame({ type: "nosignal:reload-catalog", flyToLatest: false, switchTo3d: false });
        pollStatus();
      }
      return;
    }

    hadActiveSyncJobs = true;
    let totalKib = 0;
    let totalBytes = 0;
    let doneBytes = 0;
    let pctSum = 0;
    for (const j of active) {
      totalKib += Number(j.throughput_kib_s) || 0;
      const sz = Number(j.size_bytes) || 0;
      const dl = Number(j.bytes_downloaded) || 0;
      totalBytes += sz;
      doneBytes += Math.min(dl, sz > 0 ? sz : dl);
      pctSum += Number(j.progress_pct) || 0;
    }
    const pct = totalBytes > 0
      ? Math.min(100, Math.round((doneBytes / totalBytes) * 100))
      : Math.min(100, Math.round(pctSum / active.length));
    const src = classifyPrimaryTransferSource(active);

    els.liveDlSpeed.textContent = formatThroughputKib(totalKib);
    els.liveDlPct.textContent = `${pct}%`;
    els.liveDlSource.textContent = src.label;
    els.liveDlSource.className = `live-dl-source ${src.cls}`;
    els.liveDlPill.classList.remove("hidden");
  }

  async function pollSyncJobs() {
    clearTimeout(syncJobsTimer);
    syncJobsTimer = null;
    if (!lastStatus || !lastStatus.healthy || !lastStatus.base_url) {
      renderLiveDownloadPill([]);
      return;
    }
    if (syncJobsInFlight) return;
    syncJobsInFlight = true;
    let activeCount = 0;
    try {
      const resp = await fetch(`${lastStatus.base_url}/api/mesh/sync/jobs`, { cache: "no-store" });
      if (resp.ok) {
        const data = await resp.json();
        const jobs = Array.isArray(data && data.jobs) ? data.jobs : [];
        activeCount = jobs.filter((j) =>
          ["running", "queued", "verifying"].includes(String(j.status || "").toLowerCase())
        ).length;
        renderLiveDownloadPill(jobs);
      }
    } catch {
      // Transient loopback poll error while restarting node — ignore cleanly.
    } finally {
      syncJobsInFlight = false;
      const nextMs = activeCount > 0 || activePanel === "download" ? 1000 : 4000;
      syncJobsTimer = setTimeout(pollSyncJobs, nextMs);
    }
  }

  async function pollStatus() {
    if (!invoke) {
      els.statusPill.className = "status-pill status-error has-tip tip-bottom";
      els.statusText.textContent = "Bridge unavailable";
      return;
    }
    if (pollInFlight) return;
    pollInFlight = true;
    clearTimeout(pollTimer);
    try {
      const status = await invoke("get_node_status");
      applyStatus(status);
    } catch (err) {
      showToast(`Status check failed: ${err}`, "err");
    } finally {
      pollInFlight = false;
      const nextDelay = lastStatus && lastStatus.healthy ? 5000 : 700;
      clearTimeout(pollTimer);
      pollTimer = setTimeout(pollStatus, nextDelay);
    }
  }

  async function openViewerWindow(url, title) {
    if (!invoke) return;
    try {
      await invoke("open_viewer_window", { url, title });
    } catch (err) {
      showToast(`Could not open viewer: ${err}`, "err");
    }
  }

  async function openExternalUrl(url) {
    if (!invoke) return;
    try {
      await invoke("open_external_url", { url });
    } catch (err) {
      showToast(`Could not open external link: ${err}`, "err");
    }
  }

  async function routeRequestedUrl(rawUrl, title) {
    if (typeof rawUrl !== "string" || !rawUrl.trim()) return;
    const trimmed = rawUrl.trim();

    if (/^https:\/\//i.test(trimmed)) {
      await openExternalUrl(trimmed);
      return;
    }

    if (!lastStatus || !lastStatus.base_url) return;
    let parsed;
    try {
      parsed = new URL(trimmed, lastStatus.base_url);
    } catch {
      return;
    }

    const baseParsed = new URL(lastStatus.base_url);
    const samePort = String(parsed.port || "80") === String(baseParsed.port || "80");
    const isLocalHost = parsed.hostname === "127.0.0.1" || parsed.hostname === "localhost";
    if (parsed.protocol !== "http:" || !isLocalHost || !samePort) {
      showToast("Blocked non-loopback URL.", "err");
      return;
    }

    const pathLower = parsed.pathname.toLowerCase();
    if (pathLower === "/mesh" || pathLower.startsWith("/mesh/")) {
      if (parsed.searchParams.get("view") === "store") {
        const intent = parsed.searchParams.get("intent") === "3d" ? "3d" : "default";
        const stepParam = parsed.searchParams.get("step");
        const step = stepParam === "2" ? 2 : stepParam === "1" ? 1 : undefined;
        const areaMode = parsed.searchParams.get("areaMode") || undefined;
        const bboxRaw = parsed.searchParams.get("bbox");
        const bbox = bboxRaw ? sanitizeBbox(bboxRaw.split(",")) : undefined;
        const lon = parsed.searchParams.get("lon");
        const lat = parsed.searchParams.get("lat");
        const zoom = parsed.searchParams.get("zoom");
        const radius = parsed.searchParams.get("radius");
        const center =
          lon !== null && lat !== null && Number.isFinite(Number(lon)) && Number.isFinite(Number(lat))
            ? [Number(lon), Number(lat)]
            : undefined;
        openDownloadDrawer({
          intent,
          step,
          areaMode,
          bbox,
          center,
          zoom: zoom !== null && Number.isFinite(Number(zoom)) ? Number(zoom) : undefined,
          radiusMiles: radius !== null && Number.isFinite(Number(radius)) ? Number(radius) : undefined,
        });
        return;
      }
      setMeshSubTab("console");
      setActivePanel("mesh");
      return;
    }
    if (
      pathLower.startsWith("/content/openmapzim_viewer") ||
      pathLower.startsWith("/ui/openmapzim_viewer") ||
      pathLower.startsWith("/content/nosignal_viewer")
    ) {
      setActivePanel("none");
      return;
    }
    if (
      pathLower.startsWith("/content/nosignal_ui_drive") ||
      pathLower.startsWith("/ui/nosignal_ui_drive")
    ) {
      setActivePanel("drive");
      return;
    }
    if (
      pathLower.startsWith("/content/nosignal_ui_ham") ||
      pathLower.startsWith("/ui/nosignal_ui_ham")
    ) {
      setActivePanel("ham");
      return;
    }

    const normalizedLocal = `${lastStatus.base_url}${parsed.pathname}${parsed.search}${parsed.hash}`;
    await openViewerWindow(normalizedLocal, title || "NoSignalMaps");
  }

  async function handleImport(path = null) {
    if (!invoke) return;
    try {
      const res = await invoke("import_zim_file", { path });
      if (res.cancelled) return;
      if (res.already_present) {
        showToast(`${res.filename} is already in your ZIM library.`);
      } else {
        showToast(`Imported ${res.filename} (${formatBytes(res.bytes_copied)})`);
        lastArchivesSignature = null;
      }
      await pollStatus();
      if (!res.already_present) {
        postToMapFrame({ type: "nosignal:reload-catalog", flyToLatest: true, switchTo3d: false });
        syncEmbeddedFrames(true);
      }
    } catch (err) {
      showToast(`Import failed: ${err}`, "err");
    }
  }

  async function handleOpenFolder() {
    if (!invoke) return;
    try {
      await invoke("open_zim_folder");
    } catch (err) {
      showToast(`Could not open folder: ${err}`, "err");
    }
  }

  async function handleRestart() {
    if (!invoke) return;
    els.btnRestart.disabled = true;
    frameCacheEpoch += 1;
    loadedMapUrl = null;
    loadedStoreUrl = null;
    loadedDriveUrl = null;
    loadedHamUrl = null;
    loadedMeshUrl = null;
    mapFrameReady = false;
    storeFrameReady = false;
    pendingPickArea = null;
    pendingFlyTo = null;
    lastArchivesSignature = null;
    els.mapFrame.removeAttribute("src");
    els.storeFrame.removeAttribute("src");
    els.driveFrame.removeAttribute("src");
    els.hamFrame.removeAttribute("src");
    els.meshFrame.removeAttribute("src");
    try {
      const status = await invoke("restart_node");
      applyStatus(status);
      showToast("Restarting local nosignalmesh-node…");
      clearTimeout(pollTimer);
      pollTimer = setTimeout(pollStatus, 450);
    } catch (err) {
      showToast(`Restart failed: ${err}`, "err");
    } finally {
      els.btnRestart.disabled = false;
    }
  }

  function renderSearchResults(results) {
    els.searchResults.textContent = "";
    if (!Array.isArray(results) || results.length === 0) {
      els.searchResults.classList.add("hidden");
      return;
    }
    for (const hit of results.slice(0, 8)) {
      const lon = Number(hit.lon ?? hit.lng ?? (Array.isArray(hit.center) ? hit.center[0] : NaN));
      const lat = Number(hit.lat ?? (Array.isArray(hit.center) ? hit.center[1] : NaN));
      if (!Number.isFinite(lon) || !Number.isFinite(lat)) continue;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "search-hit";
      btn.setAttribute("role", "option");

      const name = document.createElement("span");
      name.className = "search-hit-name";
      name.textContent = String(hit.name || hit.label || `${lat.toFixed(4)}, ${lon.toFixed(4)}`);

      const meta = document.createElement("span");
      meta.className = "search-hit-meta";
      const subtitle = hit.subtitle || hit.state || hit.kind || "";
      meta.textContent = subtitle
        ? `${subtitle} · ${lat.toFixed(3)}, ${lon.toFixed(3)}`
        : `${lat.toFixed(4)}, ${lon.toFixed(4)}`;

      btn.append(name, meta);
      btn.addEventListener("click", () => {
        els.searchInput.value = name.textContent;
        els.btnSearchClear.classList.remove("hidden");
        els.searchResults.classList.add("hidden");
        postToMapFrame({
          type: "nosignal:fly-to",
          center: [lon, lat],
          zoom: Number.isFinite(Number(hit.zoom)) ? Number(hit.zoom) : 12,
          label: name.textContent,
        });
      });
      els.searchResults.append(btn);
    }
    els.searchResults.classList.toggle("hidden", els.searchResults.childElementCount === 0);
  }

  function wireFrameMessaging() {
    els.mapFrame.addEventListener("load", () => {
      if (!loadedMapUrl) return;
      mapFrameReady = true;
      if (pendingFlyTo) {
        const fly = pendingFlyTo;
        pendingFlyTo = null;
        postToMapFrame(fly);
      }
      if (pendingPickArea) {
        const pick = pendingPickArea;
        pendingPickArea = null;
        postToMapFrame(pick);
      }
    });

    els.storeFrame.addEventListener("load", () => {
      if (!loadedStoreUrl) return;
      storeFrameReady = true;
      if (pendingStoreIntent) {
        postToStoreFrame({
          type: "nosignal:store-intent",
          ...pendingStoreIntent,
        });
      }
    });

    window.addEventListener("message", (event) => {
      if (!lastStatus || !lastStatus.base_url) return;
      if (event.origin !== lastStatus.base_url) return;
      const data = event.data;
      if (!data || typeof data !== "object") return;

      switch (data.type) {
        case "nosignal:map-state": {
          if (typeof data.viewMode === "string") mapState.viewMode = data.viewMode;
          if (typeof data.hasTerrain === "boolean") mapState.hasTerrain = data.hasTerrain;
          if (typeof data.hasLidar === "boolean") mapState.hasLidar = data.hasLidar;
          if (typeof data.hasImagery === "boolean") mapState.hasImagery = data.hasImagery;
          if (typeof data.hasStreets === "boolean") mapState.hasStreets = data.hasStreets;
          if (typeof data.hasRegionalPacks === "boolean") mapState.hasRegionalPacks = data.hasRegionalPacks;
          if (typeof data.airgapOnly === "boolean") mapState.airgapOnly = data.airgapOnly;
          const c = sanitizeCenter(data.center);
          if (c) mapState.center = c;
          if (Number.isFinite(Number(data.zoom))) mapState.zoom = Number(data.zoom);
          if (Number.isFinite(Number(data.pitch))) mapState.pitch = Number(data.pitch);
          if (Number.isFinite(Number(data.bearing))) mapState.bearing = Number(data.bearing);
          if (Number.isFinite(Number(data.regionCount))) mapState.regionCount = Number(data.regionCount);
          renderPanels();
          return;
        }
        case "nosignal:search-results":
          renderSearchResults(data.results);
          return;
        case "nosignal:missing-pack":
          showMissingPackNotice(data);
          return;
        case "nosignal:area-updated":
          if (loadedStoreUrl) {
            postToStoreFrame(data);
          }
          return;
        case "nosignal:pace-rings-change":
          postToMapFrame({
            type: "nosignal:pace-rings-change",
            innerRadiusMiles: Number(data.innerRadiusMiles),
            outerRadiusMiles: Number(data.outerRadiusMiles),
            outerEnabled: data.outerEnabled !== false,
          });
          return;
        case "nosignal:fly-to": {
          const c = sanitizeCenter(data.center);
          if (c) {
            postToMapFrame({
              type: "nosignal:fly-to",
              center: c,
              zoom: Number.isFinite(Number(data.zoom)) ? Number(data.zoom) : 10,
            });
          }
          return;
        }
        case "nosignal:pick-area":
          openDownloadDrawer({
            intent: data.intent,
            mode: data.mode,
            center: sanitizeCenter(data.center) || mapState.center,
            innerRadiusMiles: Number(data.innerRadiusMiles || data.radiusMiles) || DEFAULT_INNER_MI,
            outerRadiusMiles: Number(data.outerRadiusMiles) || DEFAULT_OUTER_MI,
            bbox: sanitizeBbox(data.bbox),
            activatePicker: true,
          });
          return;
        case "nosignal:open-store":
          openDownloadDrawer({
            ...data,
            activatePicker: data.step !== 2,
          });
          return;
        case "nosignal:download-complete": {
          setActivePanel("none");
          const hasTerrain = Boolean(data.hasTerrain);
          postToMapFrame({
            type: "nosignal:reload-catalog",
            flyToLatest: true,
            switchTo3d: hasTerrain,
            bbox: sanitizeBbox(data.bbox),
          });
          showToast(
            hasTerrain
              ? "Offline 3D packs downloaded — mounting & switching to 3D!"
              : "Offline map packs downloaded and mounted!"
          );
          pollStatus();
          return;
        }
        case "nosignal:open-url":
        case "nosignal:open-map":
          routeRequestedUrl(data.url, typeof data.title === "string" ? data.title : "");
          return;
        default:
          return;
      }
    });

    if (listen) {
      listen("nosignal://open-url", (event) => {
        const payload = event && event.payload;
        const url =
          typeof payload === "string"
            ? payload
            : payload && typeof payload.url === "string"
              ? payload.url
              : "";
        const title = payload && typeof payload.title === "string" ? payload.title : "";
        if (url) {
          routeRequestedUrl(url, title);
        }
      });
    }
  }

  function wireDragAndDrop() {
    if (!listen) return;
    listen("tauri://drag-enter", () => {
      els.dropOverlay.classList.remove("hidden");
    });
    listen("tauri://drag-leave", () => {
      els.dropOverlay.classList.add("hidden");
    });
    listen("tauri://drag-drop", async (event) => {
      els.dropOverlay.classList.add("hidden");
      const paths = event && event.payload && Array.isArray(event.payload.paths)
        ? event.payload.paths
        : [];
      const zimPaths = paths.filter((p) => typeof p === "string" && p.toLowerCase().endsWith(".zim"));
      if (zimPaths.length === 0) {
        showToast("Only .zim archive files can be imported via drag-and-drop.", "err");
        return;
      }
      for (const p of zimPaths) {
        await handleImport(p);
      }
      setMeshSubTab("library");
      setActivePanel("mesh");
    });
  }

  function wireKeyboardShortcuts() {
    window.addEventListener("keydown", (event) => {
      if (!lastStatus || !lastStatus.healthy) return;
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      const target = event.target;
      const inInput =
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT" ||
          target.isContentEditable);

      if (event.key === "Escape") {
        if (!els.searchResults.classList.contains("hidden")) {
          els.searchResults.classList.add("hidden");
        }
        if (missingPackState) {
          missingPackState = null;
          renderOnboardingAndMissingPill();
        }
        if (activePanel !== "none") {
          setActivePanel("none");
        }
        return;
      }
      if (inInput) return;

      const k = event.key.toLowerCase();
      if (k === "1") setViewMode("streets");
      else if (k === "2") setViewMode("topo");
      else if (k === "3") setViewMode("3d-hybrid");
      else if (k === "4") setViewMode("3d-lidar");
      else if (k === "5") setViewMode("marine");
      else if (k === "d") {
        if (activePanel === "download") setActivePanel("none");
        else openDownloadDrawer({ intent: "default" });
      } else if (k === "l") {
        setActivePanel(activePanel === "layers" ? "none" : "layers");
      } else if (k === "n") {
        setActivePanel(activePanel === "drive" ? "none" : "drive");
      } else if (k === "h") {
        setActivePanel(activePanel === "ham" ? "none" : "ham");
      } else if (k === "m") {
        if (activePanel === "mesh") setActivePanel("none");
        else {
          setMeshSubTab("console");
          setActivePanel("mesh");
        }
      } else if (k === "g") {
        postToMapFrame({ type: "nosignal:locate-gps" });
      } else if (k === "r") {
        postToMapFrame({ type: "nosignal:reset-north" });
      } else if (event.key === "+" || event.key === "=") {
        postToMapFrame({ type: "nosignal:zoom", delta: 1 });
      } else if (event.key === "-") {
        postToMapFrame({ type: "nosignal:zoom", delta: -1 });
      }
    });
  }

  // Wire Search Bar
  els.searchInput.addEventListener("input", () => {
    const q = els.searchInput.value.trim();
    els.btnSearchClear.classList.toggle("hidden", q.length === 0);
    clearTimeout(searchDebounce);
    if (!q) {
      els.searchResults.classList.add("hidden");
      return;
    }
    searchDebounce = setTimeout(() => {
      postToMapFrame({ type: "nosignal:search-query", query: q, flyFirst: false });
    }, 160);
  });

  els.searchInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      const q = els.searchInput.value.trim();
      if (q) {
        postToMapFrame({ type: "nosignal:search-query", query: q, flyFirst: true });
        els.searchResults.classList.add("hidden");
      }
    }
  });

  els.btnSearchClear.addEventListener("click", () => {
    els.searchInput.value = "";
    els.btnSearchClear.classList.add("hidden");
    els.searchResults.classList.add("hidden");
    els.searchInput.focus();
  });

  // Wire Floating Controls & View Dock
  for (const btn of els.viewDockButtons) {
    btn.addEventListener("click", () => setViewMode(btn.dataset.viewMode));
  }

  els.statusPill.addEventListener("click", () => {
    setMeshSubTab("console");
    setActivePanel(activePanel === "mesh" ? "none" : "mesh");
  });
  els.btnTopOfflineMaps.addEventListener("click", () => {
    if (activePanel === "download") setActivePanel("none");
    else openDownloadDrawer({ intent: "default" });
  });
  if (els.liveDlPill) {
    els.liveDlPill.addEventListener("click", () => {
      openDownloadDrawer({ intent: "default", activatePicker: false });
    });
  }
  els.airgapIndicator.addEventListener("click", () => {
    postToMapFrame({ type: "nosignal:set-airgap", enabled: !mapState.airgapOnly });
  });

  // Wire Launch #1 Onboarding & Missing Pack Pill
  els.btnOnboardPickArea.addEventListener("click", () => {
    openDownloadDrawer({ intent: "3d" });
  });
  els.btnOnboardZion.addEventListener("click", () => {
    const flyMsg = { type: "nosignal:fly-to", center: ZION_CENTER, zoom: 11 };
    if (mapFrameReady) postToMapFrame(flyMsg);
    else pendingFlyTo = flyMsg;
    openDownloadDrawer({
      intent: "3d",
      center: ZION_CENTER,
      zoom: 11,
      innerRadiusMiles: DEFAULT_INNER_MI,
      outerRadiusMiles: DEFAULT_OUTER_MI,
    });
  });
  els.btnOnboardDismiss.addEventListener("click", () => {
    onboardingDismissed = true;
    renderOnboardingAndMissingPill();
  });

  els.btnMissingPackCta.addEventListener("click", () => {
    const state = missingPackState;
    missingPackState = null;
    openDownloadDrawer({
      intent: state && state.need === "marine" ? "default" : "3d",
      center: (state && state.center) || mapState.center,
      zoom: (state && state.zoom) || mapState.zoom,
      innerRadiusMiles: DEFAULT_INNER_MI,
      outerRadiusMiles: DEFAULT_OUTER_MI,
    });
  });
  els.btnMissingPackDismiss.addEventListener("click", () => {
    missingPackState = null;
    renderOnboardingAndMissingPill();
  });

  // Wire Right Icon Rail
  els.railDownload.addEventListener("click", () => {
    if (activePanel === "download") setActivePanel("none");
    else openDownloadDrawer({ intent: "default" });
  });
  els.railLayers.addEventListener("click", () => {
    setActivePanel(activePanel === "layers" ? "none" : "layers");
  });
  els.railDrive.addEventListener("click", () => {
    setActivePanel(activePanel === "drive" ? "none" : "drive");
  });
  els.railHam.addEventListener("click", () => {
    setActivePanel(activePanel === "ham" ? "none" : "ham");
  });
  els.railMesh.addEventListener("click", () => {
    if (activePanel === "mesh") setActivePanel("none");
    else {
      setMeshSubTab("console");
      setActivePanel("mesh");
    }
  });
  els.railLocate.addEventListener("click", () => postToMapFrame({ type: "nosignal:locate-gps" }));
  els.railCompass.addEventListener("click", () => postToMapFrame({ type: "nosignal:reset-north" }));
  els.railZoomIn.addEventListener("click", () => postToMapFrame({ type: "nosignal:zoom", delta: 1 }));
  els.railZoomOut.addEventListener("click", () => postToMapFrame({ type: "nosignal:zoom", delta: -1 }));

  // Wire Drawers, Overlays & Library Actions
  els.btnCloseDownloadDrawer.addEventListener("click", () => setActivePanel("none"));
  els.btnCloseMeshDrawer.addEventListener("click", () => setActivePanel("none"));
  els.btnMeshExpand.addEventListener("click", () => {
    meshWide = !meshWide;
    renderPanels();
  });
  els.btnMeshSubConsole.addEventListener("click", () => setMeshSubTab("console"));
  els.btnMeshSubLibrary.addEventListener("click", () => setMeshSubTab("library"));

  els.btnDriveBack.addEventListener("click", () => setActivePanel("none"));
  els.btnHamBack.addEventListener("click", () => setActivePanel("none"));

  els.btnMapGoStore.addEventListener("click", () => openDownloadDrawer({ intent: "default", activatePicker: false }));
  els.btnMapImport.addEventListener("click", () => handleImport(null));
  els.btnDriveGoStore.addEventListener("click", () => openDownloadDrawer({ intent: "default" }));
  els.btnDriveImport.addEventListener("click", () => handleImport(null));
  els.btnHamGoStore.addEventListener("click", () => openDownloadDrawer({ intent: "default" }));
  els.btnHamImport.addEventListener("click", () => handleImport(null));

  els.btnImport.addEventListener("click", () => handleImport(null));
  els.btnEmptyImport.addEventListener("click", () => handleImport(null));
  els.btnFolder.addEventListener("click", handleOpenFolder);
  els.btnBootFolder.addEventListener("click", handleOpenFolder);
  els.btnRestart.addEventListener("click", handleRestart);
  els.btnBootRestart.addEventListener("click", handleRestart);
  els.btnRefreshLib.addEventListener("click", pollStatus);
  els.btnOpenMeshWin.addEventListener("click", () => {
    if (lastStatus && lastStatus.mesh_url) {
      openViewerWindow(lastStatus.mesh_url, "NoSignalMesh Operator Console");
    }
  });

  wireFrameMessaging();
  wireDragAndDrop();
  wireKeyboardShortcuts();
  pollStatus();
})();
