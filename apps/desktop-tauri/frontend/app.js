(() => {
  "use strict";

  const tauri = window.__TAURI__;
  const invoke = tauri && tauri.core ? tauri.core.invoke : null;
  const listen = tauri && tauri.event ? tauri.event.listen : null;

  const els = {
    statusPill: document.getElementById("status-pill"),
    statusText: document.getElementById("status-text"),
    tabMap: document.getElementById("tab-map"),
    tabDrive: document.getElementById("tab-drive"),
    tabMesh: document.getElementById("tab-mesh"),
    tabLibrary: document.getElementById("tab-library"),
    archiveCount: document.getElementById("archive-count"),
    btnImport: document.getElementById("btn-import"),
    btnFolder: document.getElementById("btn-folder"),
    btnRestart: document.getElementById("btn-restart"),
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
    btnMapGoMesh: document.getElementById("btn-map-go-mesh"),
    btnMapImport: document.getElementById("btn-map-import"),
    driveView: document.getElementById("drive-view"),
    driveFrame: document.getElementById("drive-frame"),
    driveMissingPanel: document.getElementById("drive-missing-panel"),
    btnDriveGoMesh: document.getElementById("btn-drive-go-mesh"),
    btnDriveImport: document.getElementById("btn-drive-import"),
    meshView: document.getElementById("mesh-view"),
    meshFrame: document.getElementById("mesh-frame"),
    libraryView: document.getElementById("library-view"),
    libBaseUrl: document.getElementById("lib-base-url"),
    archiveList: document.getElementById("archive-list"),
    emptyLibrary: document.getElementById("empty-library"),
    btnEmptyImport: document.getElementById("btn-empty-import"),
    btnOpenMeshWin: document.getElementById("btn-open-mesh-win"),
    btnRefreshLib: document.getElementById("btn-refresh-lib"),
    dropOverlay: document.getElementById("drop-overlay"),
    toast: document.getElementById("toast"),
  };

  let activeTab = "map";
  let loadedMapUrl = null;
  let loadedDriveUrl = null;
  let loadedMeshUrl = null;
  let lastStatus = null;
  let lastArchivesSignature = null;
  let pollTimer = null;
  let pollInFlight = false;
  let toastTimer = null;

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

  function resolveAppUrls(status) {
    if (!status) return { mapViewerUrl: null, driveNavUrl: null };
    const hasExplicitMap = Object.prototype.hasOwnProperty.call(status, "map_viewer_url");
    const hasExplicitDrive = Object.prototype.hasOwnProperty.call(status, "drive_nav_url");
    let mapViewerUrl = hasExplicitMap ? status.map_viewer_url || null : null;
    let driveNavUrl = hasExplicitDrive ? status.drive_nav_url || null : null;
    if (hasExplicitMap && hasExplicitDrive) {
      return { mapViewerUrl, driveNavUrl };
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
      } else if (item.is_ui_pack && !fallbackUiUrl) {
        fallbackUiUrl = item.viewer_url || `${status.base_url}/content/${item.archive_id}/index.html`;
      }
    }
    if (!hasExplicitMap && !mapViewerUrl && fallbackUiUrl) {
      mapViewerUrl = fallbackUiUrl;
    }
    return { mapViewerUrl, driveNavUrl };
  }

  function syncEmbeddedFrames(forceReloadMaps = false) {
    if (!lastStatus || !lastStatus.healthy) return;
    const { mapViewerUrl, driveNavUrl } = resolveAppUrls(lastStatus);

    if (loadedMeshUrl !== lastStatus.mesh_url) {
      loadedMeshUrl = lastStatus.mesh_url;
      els.meshFrame.src = lastStatus.mesh_url;
    }

    if (mapViewerUrl) {
      els.mapMissingPanel.classList.add("hidden");
      els.mapFrame.classList.remove("hidden");
      if (loadedMapUrl !== mapViewerUrl || (forceReloadMaps && loadedMapUrl)) {
        loadedMapUrl = mapViewerUrl;
        els.mapFrame.src = mapViewerUrl;
      }
    } else {
      loadedMapUrl = null;
      els.mapFrame.removeAttribute("src");
      els.mapFrame.classList.add("hidden");
      els.mapMissingPanel.classList.remove("hidden");
    }

    if (driveNavUrl) {
      els.driveMissingPanel.classList.add("hidden");
      els.driveFrame.classList.remove("hidden");
      // Lazy-load Drive Nav on first tab selection so two MapLibre WebGL contexts aren't spun up simultaneously on boot.
      if (activeTab === "drive" && (loadedDriveUrl !== driveNavUrl || forceReloadMaps)) {
        loadedDriveUrl = driveNavUrl;
        els.driveFrame.src = driveNavUrl;
      } else if (forceReloadMaps && loadedDriveUrl) {
        loadedDriveUrl = driveNavUrl;
        els.driveFrame.src = driveNavUrl;
      }
    } else {
      loadedDriveUrl = null;
      els.driveFrame.removeAttribute("src");
      els.driveFrame.classList.add("hidden");
      els.driveMissingPanel.classList.remove("hidden");
    }
  }

  function setTab(tab) {
    activeTab = tab;
    const tabs = [
      ["map", els.tabMap],
      ["drive", els.tabDrive],
      ["mesh", els.tabMesh],
      ["library", els.tabLibrary],
    ];
    for (const [key, btn] of tabs) {
      const isActive = key === tab;
      btn.classList.toggle("active", isActive);
      if (isActive) {
        btn.setAttribute("aria-current", "page");
      } else {
        btn.removeAttribute("aria-current");
      }
    }
    syncEmbeddedFrames(false);
    renderVisibility();
  }

  function renderVisibility() {
    const healthy = Boolean(lastStatus && lastStatus.healthy);
    if (!healthy) {
      els.bootView.classList.remove("hidden");
      els.mapView.classList.add("hidden");
      els.driveView.classList.add("hidden");
      els.meshView.classList.add("hidden");
      els.libraryView.classList.add("hidden");
      return;
    }

    els.bootView.classList.add("hidden");
    els.mapView.classList.toggle("hidden", activeTab !== "map");
    els.driveView.classList.toggle("hidden", activeTab !== "drive");
    els.meshView.classList.toggle("hidden", activeTab !== "mesh");
    els.libraryView.classList.toggle("hidden", activeTab !== "library");
  }

  function classifyArchiveBadge(item) {
    const id = String(item.archive_id || "").toLowerCase();
    if (id === "openmapzim_viewer" || id.startsWith("openmapzim_viewer.") || id.startsWith("nosignal_viewer")) {
      return { label: "Map Viewer UI", cls: "badge-viewer", tabTarget: "map" };
    }
    if (id === "nosignal_ui_drive" || id.startsWith("nosignal_ui_drive.")) {
      return { label: "Drive Nav UI", cls: "badge-viewer", tabTarget: "drive" };
    }
    if (item.is_ui_pack) {
      return { label: "Viewer UI", cls: "badge-viewer", tabTarget: "map" };
    }
    if (item.has_viewer !== false) {
      return { label: "Offline Map Pack", cls: "badge-data", tabTarget: "map" };
    }
    return { label: "Data Pack", cls: "badge-data", tabTarget: null };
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
      const tabBtn = document.createElement("button");
      tabBtn.type = "button";
      tabBtn.className = "btn btn-accent";
      tabBtn.textContent = info.tabTarget === "drive" ? "Open Drive Nav" : "Open in Tab";
      tabBtn.addEventListener("click", () => {
        if (info.tabTarget === "drive") {
          setTab("drive");
        } else {
          setTab("map");
        }
      });

      const popBtn = document.createElement("button");
      popBtn.type = "button";
      popBtn.className = "btn";
      popBtn.textContent = "Pop Out Window";
      popBtn.addEventListener("click", () =>
        openViewerWindow(item.viewer_url, item.title || item.archive_id)
      );
      actions.append(tabBtn, popBtn);
    } else if (hasViewer) {
      const exploreBtn = document.createElement("button");
      exploreBtn.type = "button";
      exploreBtn.className = "btn btn-accent";
      exploreBtn.textContent = "Explore in Map Viewer";
      exploreBtn.addEventListener("click", () => setTab("map"));

      const popBtn = document.createElement("button");
      popBtn.type = "button";
      popBtn.className = "btn";
      popBtn.textContent = "Pop Out Window";
      popBtn.addEventListener("click", () =>
        openViewerWindow(item.viewer_url, item.title || item.archive_id)
      );
      actions.append(exploreBtn, popBtn);
    } else {
      const meshBtn = document.createElement("button");
      meshBtn.type = "button";
      meshBtn.className = "btn";
      meshBtn.textContent = "Open in Mesh Console";
      meshBtn.title = "Install openmapzim_viewer.zim from the Mesh Console to explore this data pack";
      meshBtn.addEventListener("click", () => setTab("mesh"));
      actions.append(meshBtn);
    }

    card.append(head, meta, actions);
    return card;
  }

  function renderArchives(status) {
    const archives = Array.isArray(status.archives) ? status.archives : [];
    els.archiveCount.textContent = String(archives.length);
    els.libBaseUrl.textContent = status.base_url;

    // Diff-guard so 5s status polls never tear down buttons mid-click when nothing changed.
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

    els.statusPill.className = `status-pill status-${status.state}`;
    if (status.healthy) {
      els.statusText.textContent = `Online · 127.0.0.1:${status.port}`;
      syncEmbeddedFrames(false);
    } else if (status.running) {
      els.statusText.textContent = `Starting · :${status.port}`;
      els.bootSpinner.classList.remove("paused");
      els.bootTitle.textContent = "Starting NoSignalMesh Node";
      els.bootSubtitle.textContent = `Polling ${status.health_url}…`;
    } else {
      els.statusText.textContent = "Node offline";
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
    renderVisibility();
  }

  async function pollStatus() {
    if (!invoke) {
      els.statusPill.className = "status-pill status-error";
      els.statusText.textContent = "Tauri bridge unavailable";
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
      setTab("mesh");
      return;
    }
    if (
      pathLower.startsWith("/content/openmapzim_viewer") ||
      pathLower.startsWith("/ui/openmapzim_viewer") ||
      pathLower.startsWith("/content/nosignal_viewer")
    ) {
      setTab("map");
      return;
    }
    if (
      pathLower.startsWith("/content/nosignal_ui_drive") ||
      pathLower.startsWith("/ui/nosignal_ui_drive")
    ) {
      setTab("drive");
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
    loadedMapUrl = null;
    loadedDriveUrl = null;
    loadedMeshUrl = null;
    lastArchivesSignature = null;
    els.mapFrame.removeAttribute("src");
    els.driveFrame.removeAttribute("src");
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

  function wireFrameMessaging() {
    window.addEventListener("message", (event) => {
      if (!lastStatus || !lastStatus.base_url) return;
      if (event.origin !== lastStatus.base_url) return;
      const data = event.data;
      if (!data || typeof data !== "object") return;
      if (data.type === "nosignal:open-url" || data.type === "nosignal:open-map") {
        routeRequestedUrl(data.url, typeof data.title === "string" ? data.title : "");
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
      setTab("library");
    });
  }

  els.tabMap.addEventListener("click", () => setTab("map"));
  els.tabDrive.addEventListener("click", () => setTab("drive"));
  els.tabMesh.addEventListener("click", () => setTab("mesh"));
  els.tabLibrary.addEventListener("click", () => {
    setTab("library");
    pollStatus();
  });
  els.btnMapGoMesh.addEventListener("click", () => setTab("mesh"));
  els.btnMapImport.addEventListener("click", () => handleImport(null));
  els.btnDriveGoMesh.addEventListener("click", () => setTab("mesh"));
  els.btnDriveImport.addEventListener("click", () => handleImport(null));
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
  pollStatus();
})();
