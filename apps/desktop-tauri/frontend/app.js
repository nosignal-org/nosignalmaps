(() => {
  "use strict";

  const tauri = window.__TAURI__;
  const invoke = tauri && tauri.core ? tauri.core.invoke : null;
  const listen = tauri && tauri.event ? tauri.event.listen : null;

  const els = {
    statusPill: document.getElementById("status-pill"),
    statusText: document.getElementById("status-text"),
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

  let activeTab = "mesh";
  let loadedMeshUrl = null;
  let lastStatus = null;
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

  function setTab(tab) {
    activeTab = tab;
    els.tabMesh.classList.toggle("active", tab === "mesh");
    els.tabLibrary.classList.toggle("active", tab === "library");
    renderVisibility();
  }

  function renderVisibility() {
    const healthy = Boolean(lastStatus && lastStatus.healthy);
    if (!healthy) {
      els.bootView.classList.remove("hidden");
      els.meshView.classList.add("hidden");
      els.libraryView.classList.add("hidden");
      return;
    }

    els.bootView.classList.add("hidden");
    els.meshView.classList.toggle("hidden", activeTab !== "mesh");
    els.libraryView.classList.toggle("hidden", activeTab !== "library");
  }

  function renderArchives(status) {
    const archives = Array.isArray(status.archives) ? status.archives : [];
    els.archiveCount.textContent = String(archives.length);
    els.libBaseUrl.textContent = status.base_url;
    els.archiveList.textContent = "";

    if (archives.length === 0) {
      els.emptyLibrary.classList.remove("hidden");
      return;
    }
    els.emptyLibrary.classList.add("hidden");

    for (const item of archives) {
      const card = document.createElement("article");
      card.className = "archive-card";

      const head = document.createElement("div");
      head.className = "archive-head";

      const title = document.createElement("div");
      title.className = "archive-title";
      title.textContent = item.title || item.archive_id;

      const hasViewer = item.has_viewer !== false;
      const badge = document.createElement("span");
      badge.className = `archive-badge ${hasViewer ? "badge-viewer" : "badge-data"}`;
      badge.textContent = item.is_ui_pack ? "Viewer UI" : hasViewer ? "Viewer Ready" : "Data Pack";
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

      const openBtn = document.createElement("button");
      openBtn.type = "button";
      if (hasViewer) {
        openBtn.className = "btn btn-accent";
        openBtn.textContent = "Open Offline Viewer";
        openBtn.addEventListener("click", () => openViewerWindow(item.viewer_url, item.title || item.archive_id));
      } else {
        openBtn.className = "btn";
        openBtn.textContent = "Open in Mesh Console";
        openBtn.title = "Install openmapzim_viewer.zim from the Mesh Console to explore this data pack in a viewer window";
        openBtn.addEventListener("click", () => setTab("mesh"));
      }

      actions.append(openBtn);
      card.append(head, meta, actions);
      els.archiveList.append(card);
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
      if (loadedMeshUrl !== status.mesh_url) {
        loadedMeshUrl = status.mesh_url;
        els.meshFrame.src = status.mesh_url;
      }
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

  async function handleImport(path = null) {
    if (!invoke) return;
    try {
      const res = await invoke("import_zim_file", { path });
      if (res.cancelled) return;
      if (res.already_present) {
        showToast(`${res.filename} is already in your ZIM library.`);
      } else {
        showToast(`Imported ${res.filename} (${formatBytes(res.bytes_copied)})`);
      }
      await pollStatus();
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
    loadedMeshUrl = null;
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

  els.tabMesh.addEventListener("click", () => setTab("mesh"));
  els.tabLibrary.addEventListener("click", () => {
    setTab("library");
    pollStatus();
  });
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

  wireDragAndDrop();
  pollStatus();
})();
