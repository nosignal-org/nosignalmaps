// Same-origin lazy-loaded Desktop Community Custom UI Directory drawer.
// Served at /api/catalog/ui-directory.js (0 B added to viewer/dist/, strict CSP safe).
// Zero external browser fetches, zero eval/Function, zero inline event handlers.

(function initDesktopUiDirectory() {
  const host = window.__nsDesktopUiDir;
  if (!host) return;

  let allEntries = [];
  let filterQuery = "";

  const backdrop = document.createElement("div");
  backdrop.id = "ns-uidir-backdrop";
  backdrop.className = "ns-uidir-backdrop";
  backdrop.setAttribute("role", "dialog");
  backdrop.setAttribute("aria-modal", "true");
  backdrop.setAttribute("aria-label", "Community Custom UI Directory");

  const modal = document.createElement("div");
  modal.className = "ns-uidir-modal";

  const head = document.createElement("div");
  head.className = "ns-uidir-head";

  const titleWrap = document.createElement("div");
  const titleEl = document.createElement("h3");
  titleEl.className = "ns-uidir-title";
  titleEl.textContent = "Community Custom UI Directory";
  const subEl = document.createElement("div");
  subEl.className = "ns-uidir-sub";
  subEl.textContent = "Declarative nosignalmaps.ui-profile.v1 · air-gapped same-origin";
  titleWrap.appendChild(titleEl);
  titleWrap.appendChild(subEl);

  const closeBtn = document.createElement("button");
  closeBtn.type = "button";
  closeBtn.className = "ns-uidir-close";
  closeBtn.setAttribute("aria-label", "Close Community UI Directory");
  closeBtn.textContent = "×";
  head.appendChild(titleWrap);
  head.appendChild(closeBtn);

  const toolbar = document.createElement("div");
  toolbar.className = "ns-uidir-toolbar";

  const searchInput = document.createElement("input");
  searchInput.type = "search";
  searchInput.className = "ns-uidir-input";
  searchInput.placeholder = "Filter community UIs (SAR, marine, ski, overland, aviation)…";
  searchInput.setAttribute("aria-label", "Filter community UIs");

  const exportBtn = document.createElement("button");
  exportBtn.type = "button";
  exportBtn.className = "ns-uidir-btn";
  exportBtn.textContent = "Export Active JSON";

  const resetBtn = document.createElement("button");
  resetBtn.type = "button";
  resetBtn.className = "ns-uidir-btn";
  resetBtn.textContent = "Reset Default";

  toolbar.appendChild(searchInput);
  toolbar.appendChild(exportBtn);
  toolbar.appendChild(resetBtn);

  const body = document.createElement("div");
  body.className = "ns-uidir-body";

  const statusEl = document.createElement("div");
  statusEl.className = "ns-uidir-status";
  statusEl.textContent = "Loading curated Community UI Directory…";

  const gridEl = document.createElement("div");
  gridEl.className = "ns-uidir-grid";

  const importSec = document.createElement("div");
  importSec.className = "ns-uidir-section";
  const importLbl = document.createElement("div");
  importLbl.className = "ns-uidir-sub";
  importLbl.textContent = "Import Custom UI JSON (paste declarative profile JSON)";
  const pasteArea = document.createElement("textarea");
  pasteArea.className = "ns-uidir-paste";
  pasteArea.placeholder = '{"schema":"nosignalmaps.ui-profile.v1","id":"my-ui",...}';
  const applyPasteBtn = document.createElement("button");
  applyPasteBtn.type = "button";
  applyPasteBtn.className = "ns-uidir-btn";
  applyPasteBtn.textContent = "Validate & Apply Pasted JSON";
  importSec.appendChild(importLbl);
  importSec.appendChild(pasteArea);
  importSec.appendChild(applyPasteBtn);

  body.appendChild(statusEl);
  body.appendChild(gridEl);
  body.appendChild(importSec);

  modal.appendChild(head);
  modal.appendChild(toolbar);
  modal.appendChild(body);
  backdrop.appendChild(modal);
  document.body.appendChild(backdrop);

  function setStatus(msg, isError) {
    statusEl.textContent = msg;
    statusEl.classList.toggle("err", Boolean(isError));
  }

  function closeModal() {
    backdrop.hidden = true;
  }

  function openModal() {
    backdrop.hidden = false;
    renderCards();
    searchInput.focus();
  }

  function renderCards() {
    while (gridEl.firstChild) gridEl.removeChild(gridEl.firstChild);
    const active = host.getActiveProfile ? host.getActiveProfile() : null;
    const activeId = active && active.id ? String(active.id) : "";
    const q = filterQuery.trim().toLowerCase();

    const filtered = allEntries.filter(function (entry) {
      if (!q) return true;
      const hay = [
        entry.id || "",
        entry.name || "",
        entry.description || "",
        Array.isArray(entry.tags) ? entry.tags.join(" ") : "",
      ]
        .join(" ")
        .toLowerCase();
      return hay.includes(q);
    });

    if (filtered.length === 0) {
      const empty = document.createElement("div");
      empty.className = "ns-uidir-sub";
      empty.textContent = "No matching Community UIs.";
      gridEl.appendChild(empty);
      return;
    }

    filtered.forEach(function (entry) {
      const card = document.createElement("div");
      card.className = "ns-uidir-card";

      const top = document.createElement("div");
      top.className = "ns-uidir-card-top";

      const swatch = document.createElement("span");
      swatch.className = "ns-uidir-swatch";
      const accent =
        entry.profile && entry.profile.tokens && entry.profile.tokens.accent
          ? String(entry.profile.tokens.accent)
          : "#2fd180";
      swatch.style.backgroundColor = accent;

      const nameEl = document.createElement("span");
      nameEl.className = "ns-uidir-card-name";
      nameEl.textContent = String(entry.name || entry.id || "Custom UI");

      const verEl = document.createElement("span");
      verEl.className = "ns-uidir-sub";
      verEl.textContent = "v" + String(entry.version || "1.0.0");

      top.appendChild(swatch);
      top.appendChild(nameEl);
      top.appendChild(verEl);

      const descEl = document.createElement("div");
      descEl.className = "ns-uidir-card-desc";
      descEl.textContent = String(entry.description || "");

      const tagsEl = document.createElement("div");
      tagsEl.className = "ns-uidir-tags";
      (Array.isArray(entry.tags) ? entry.tags : []).forEach(function (tag) {
        const pill = document.createElement("span");
        pill.className = "ns-uidir-tag";
        pill.textContent = String(tag);
        tagsEl.appendChild(pill);
      });

      const applyBtn = document.createElement("button");
      applyBtn.type = "button";
      const isCurrent = activeId === entry.id;
      applyBtn.className = isCurrent ? "ns-uidir-btn" : "ns-uidir-btn primary";
      applyBtn.textContent = isCurrent ? "Active Profile" : "Install & Apply";
      applyBtn.addEventListener("click", function () {
        if (!entry.profile) {
          setStatus("Profile manifest missing for " + String(entry.id), true);
          return;
        }
        const res = host.importFromJson(JSON.stringify(entry.profile));
        if (res && res.ok) {
          setStatus("Applied Community UI: " + String(entry.name || entry.id), false);
          renderCards();
        } else {
          const errs = res && Array.isArray(res.errors) ? res.errors.join("; ") : "Invalid profile";
          setStatus("Profile rejected: " + errs, true);
        }
      });

      card.appendChild(top);
      card.appendChild(descEl);
      card.appendChild(tagsEl);
      card.appendChild(applyBtn);
      gridEl.appendChild(card);
    });
  }

  async function loadDirectory() {
    try {
      const resp = await fetch("/api/catalog/ui-directory.json", {
        headers: { Accept: "application/json" },
      });
      if (!resp.ok) {
        setStatus("Directory unavailable (HTTP " + resp.status + ")", true);
        return;
      }
      const data = await resp.json();
      allEntries = Array.isArray(data.entries) ? data.entries : [];
      setStatus(allEntries.length + " curated Community UIs ready offline.", false);
      renderCards();
    } catch (err) {
      setStatus("Failed to load directory: " + String(err), true);
    }
  }

  closeBtn.addEventListener("click", closeModal);
  backdrop.addEventListener("click", function (ev) {
    if (ev.target === backdrop) closeModal();
  });
  window.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape" && !backdrop.hidden) closeModal();
  });
  searchInput.addEventListener("input", function () {
    filterQuery = searchInput.value;
    renderCards();
  });
  exportBtn.addEventListener("click", function () {
    const json = host.exportActiveJson ? host.exportActiveJson() : "";
    pasteArea.value = json;
    setStatus("Copied active profile JSON into editor below.", false);
  });
  resetBtn.addEventListener("click", function () {
    if (host.clearProfile) host.clearProfile();
    setStatus("Reset to Default Field Viewer.", false);
    renderCards();
  });
  applyPasteBtn.addEventListener("click", function () {
    const raw = pasteArea.value.trim();
    if (!raw) {
      setStatus("Paste a declarative UI profile JSON first.", true);
      return;
    }
    const res = host.importFromJson(raw);
    if (res && res.ok) {
      setStatus("Applied custom JSON profile.", false);
      renderCards();
    } else {
      const errs = res && Array.isArray(res.errors) ? res.errors.join("; ") : "Validation failed";
      setStatus("Invalid profile JSON: " + errs, true);
    }
  });

  host.open = openModal;
  host.close = closeModal;
  void loadDirectory();
})();
