/**
 * FieldNotes v2.0 Mobile Companion UI Drawer & Rail Launcher
 *
 * - Glove-friendly 44px/56px touch targets
 * - Dark & Red-Light OLED theme compatible (zero blur in OLED mode)
 * - Safe DOM rendering via textContent (structurally immune to XSS)
 * - Captures current GPS or Map center coordinates
 * - Exports / imports Ed25519-signed `.fieldnotes.json` bundles
 * - Syncs with local Mission Slicer (`:8092`) `/api/fieldnotes`
 */

import './fieldnotes.css';
import { formatPubkeyFingerprint, verifyFieldNoteEvent } from './crypto';
import {
  FIELDNOTE_CATEGORIES,
  FieldNotesStore,
  NON_SOLAS_NOTICE,
  type FieldNoteCategory,
  type FieldNoteEvent,
  type FieldNoteSeverity,
} from './store';

export interface MountFieldNotesOptions {
  /** Container to mount the drawer into (defaults to document.body). */
  container?: HTMLElement;
  /** Existing store instance (optional). */
  store?: FieldNotesStore;
  /** Returns current map center `{ lat, lon }`. */
  getMapCenter?: () => { lat: number; lon: number; elevation?: number | null } | null;
  /** Returns current GPS fix `{ lat, lon, elevation? }` if available. */
  getGpsPosition?: () => { lat: number; lon: number; elevation?: number | null } | null;
  /** Fly/pan map to a selected note coordinate. */
  flyTo?: (lat: number, lon: number, zoom?: number) => void;
  /** Returns local Mission Slicer base URL (e.g. `http://127.0.0.1:8092`). */
  getServerUrl?: () => string;
  /** Toast notification callback. */
  showToast?: (message: string, durationMs?: number) => void;
  /** Optional hook when drawer opens/closes. */
  onToggle?: (open: boolean) => void;
}

export interface FieldNotesController {
  store: FieldNotesStore;
  open: () => void;
  close: () => void;
  toggle: () => void;
  isOpen: () => boolean;
  refresh: () => Promise<void>;
  destroy: () => void;
}

const CATEGORY_LABELS: Record<FieldNoteCategory, string> = {
  hazard: 'Hazard',
  water: 'Water',
  camp: 'Camp',
  repeater: 'Repeater',
  trail: 'Trail',
  marine: 'Marine',
  note: 'Note',
};

function formatCoords(lat: number, lon: number, elev: number | null): string {
  const base = `${lat.toFixed(5)}, ${lon.toFixed(5)}`;
  return elev !== null && Number.isFinite(elev) ? `${base} · ${Math.round(elev)}m` : base;
}

function formatTimestamp(sec: number): string {
  try {
    return new Date(sec * 1000).toLocaleString(undefined, {
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    });
  } catch {
    return String(sec);
  }
}

function triggerFileDownload(filename: string, content: string): void {
  const blob = new Blob([content], { type: 'application/json;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 2500);
}

export function mountFieldNotes(opts: MountFieldNotesOptions = {}): FieldNotesController {
  const store = opts.store ?? new FieldNotesStore();
  const host = opts.container ?? document.body;

  let drawerOpen = false;
  let formVisible = false;
  let activeCategory: FieldNoteCategory | 'all' = 'all';
  let searchQuery = '';
  let formCategory: FieldNoteCategory = 'hazard';
  let formSeverity: FieldNoteSeverity = 3;
  let statusMessage = '';
  let statusKind: 'neutral' | 'ok' | 'err' = 'neutral';
  let cachedNotes: FieldNoteEvent[] = [];
  let renderSeq = 0;

  const notify = (msg: string, kind: 'neutral' | 'ok' | 'err' = 'neutral') => {
    statusMessage = msg;
    statusKind = kind;
    renderStatus();
    opts.showToast?.(msg, 2800);
  };

  // 1. Mount glove-friendly "Notes" rail button
  const railBtn = document.createElement('button');
  railBtn.type = 'button';
  railBtn.id = 'btn-fieldnotes-toggle';
  railBtn.className = 'rail-btn fn-rail-btn';
  railBtn.title = 'FieldNotes v2.0';
  railBtn.setAttribute('aria-label', 'Open FieldNotes v2.0 drawer');
  railBtn.setAttribute('aria-expanded', 'false');

  const railLabel = document.createElement('span');
  railLabel.textContent = 'Notes';
  const railBadge = document.createElement('span');
  railBadge.className = 'fn-rail-badge';
  railBadge.hidden = true;
  railBtn.append(railLabel, railBadge);

  const mapRail = document.querySelector('.map-rail');
  if (mapRail) {
    mapRail.appendChild(railBtn);
  } else {
    railBtn.style.position = 'fixed';
    railBtn.style.right = '12px';
    railBtn.style.bottom = '96px';
    railBtn.style.zIndex = '41';
    host.appendChild(railBtn);
  }

  // 2. Mount Drawer Root
  const drawer = document.createElement('section');
  drawer.id = 'fieldnotes-drawer';
  drawer.className = 'fn-root fn-drawer';
  drawer.setAttribute('aria-label', 'FieldNotes v2.0');
  drawer.hidden = true;

  // Header
  const header = document.createElement('div');
  header.className = 'fn-header';

  const headerLeft = document.createElement('div');
  headerLeft.className = 'fn-header-left';
  const titleEl = document.createElement('h3');
  titleEl.className = 'fn-title';
  titleEl.textContent = 'FieldNotes v2.0';
  const keyBtn = document.createElement('button');
  keyBtn.type = 'button';
  keyBtn.className = 'fn-key-btn';
  keyBtn.textContent = 'Ed25519 ID: initializing…';
  headerLeft.append(titleEl, keyBtn);

  const closeBtn = document.createElement('button');
  closeBtn.type = 'button';
  closeBtn.className = 'fn-close-btn';
  closeBtn.setAttribute('aria-label', 'Close FieldNotes');
  closeBtn.textContent = '✕';

  header.append(headerLeft, closeBtn);

  // Body
  const body = document.createElement('div');
  body.className = 'fn-body';

  // Toolbar
  const toolbar = document.createElement('div');
  toolbar.className = 'fn-toolbar';

  const btnNew = document.createElement('button');
  btnNew.type = 'button';
  btnNew.className = 'fn-btn primary';
  btnNew.textContent = '+ New Note';

  const btnExport = document.createElement('button');
  btnExport.type = 'button';
  btnExport.className = 'fn-btn';
  btnExport.textContent = 'Export Signed';

  const btnImport = document.createElement('button');
  btnImport.type = 'button';
  btnImport.className = 'fn-btn';
  btnImport.textContent = 'Import';

  const fileInput = document.createElement('input');
  fileInput.type = 'file';
  fileInput.accept = '.json,.fieldnotes.json,application/json';
  fileInput.hidden = true;

  const btnSync = document.createElement('button');
  btnSync.type = 'button';
  btnSync.className = 'fn-btn';
  btnSync.textContent = 'Sync :8092';

  toolbar.append(btnNew, btnExport, btnImport, btnSync, fileInput);

  // Status banner
  const statusEl = document.createElement('div');
  statusEl.className = 'fn-status';
  statusEl.hidden = true;

  // Create Note Form
  const form = document.createElement('form');
  form.className = 'fn-form';
  form.hidden = true;

  const titleLabel = document.createElement('label');
  titleLabel.className = 'fn-label';
  titleLabel.textContent = 'Title';
  const titleInput = document.createElement('input');
  titleInput.type = 'text';
  titleInput.className = 'fn-input';
  titleInput.placeholder = 'e.g., Washout at creek crossing';
  titleInput.required = true;
  titleInput.maxLength = 140;
  titleLabel.appendChild(titleInput);

  const catLabel = document.createElement('div');
  catLabel.className = 'fn-label';
  catLabel.textContent = 'Category';
  const formCatChips = document.createElement('div');
  formCatChips.className = 'fn-chips';
  catLabel.appendChild(formCatChips);

  const sevLabel = document.createElement('div');
  sevLabel.className = 'fn-label';
  sevLabel.textContent = 'Severity (1 = Info · 5 = Critical)';
  const sevChips = document.createElement('div');
  sevChips.className = 'fn-chips';
  sevLabel.appendChild(sevChips);

  const hazardNotice = document.createElement('div');
  hazardNotice.className = 'fn-notice';
  hazardNotice.textContent = NON_SOLAS_NOTICE;

  const coordBtns = document.createElement('div');
  coordBtns.className = 'fn-toolbar';
  const btnUseGps = document.createElement('button');
  btnUseGps.type = 'button';
  btnUseGps.className = 'fn-btn compact';
  btnUseGps.textContent = 'Capture GPS';
  const btnUseCenter = document.createElement('button');
  btnUseCenter.type = 'button';
  btnUseCenter.className = 'fn-btn compact';
  btnUseCenter.textContent = 'Use Map Center';
  coordBtns.append(btnUseGps, btnUseCenter);

  const coordGrid = document.createElement('div');
  coordGrid.className = 'fn-grid-3';

  const makeNumField = (labelText: string, step: string, placeholder: string) => {
    const lbl = document.createElement('label');
    lbl.className = 'fn-label';
    lbl.textContent = labelText;
    const inp = document.createElement('input');
    inp.type = 'number';
    inp.step = step;
    inp.className = 'fn-input';
    inp.placeholder = placeholder;
    lbl.appendChild(inp);
    return { lbl, inp };
  };

  const latField = makeNumField('Lat', '0.000001', '37.7459');
  const lonField = makeNumField('Lon', '0.000001', '-119.5936');
  const elevField = makeNumField('Elev (m)', '1', '1200');
  coordGrid.append(latField.lbl, lonField.lbl, elevField.lbl);

  const bodyLabel = document.createElement('label');
  bodyLabel.className = 'fn-label';
  bodyLabel.textContent = 'Field Notes (plain text / safe Markdown)';
  const bodyTextarea = document.createElement('textarea');
  bodyTextarea.className = 'fn-textarea';
  bodyTextarea.placeholder = 'Conditions, flow rate, clearance, repeater tone, or bearing…';
  bodyTextarea.maxLength = 3000;
  bodyLabel.appendChild(bodyTextarea);

  const formActions = document.createElement('div');
  formActions.className = 'fn-toolbar';
  const btnSave = document.createElement('button');
  btnSave.type = 'submit';
  btnSave.className = 'fn-btn primary';
  btnSave.textContent = 'Sign & Save Note';
  const btnCancelForm = document.createElement('button');
  btnCancelForm.type = 'button';
  btnCancelForm.className = 'fn-btn';
  btnCancelForm.textContent = 'Cancel';
  formActions.append(btnSave, btnCancelForm);

  form.append(titleLabel, catLabel, sevLabel, hazardNotice, coordBtns, coordGrid, bodyLabel, formActions);

  // Filter Bar
  const searchInput = document.createElement('input');
  searchInput.type = 'search';
  searchInput.className = 'fn-input';
  searchInput.placeholder = 'Filter notes by title, text, or geohash…';

  const filterChips = document.createElement('div');
  filterChips.className = 'fn-chips';

  // Notes List Container
  const listEl = document.createElement('div');
  listEl.className = 'fn-list';

  body.append(toolbar, statusEl, form, searchInput, filterChips, listEl);
  drawer.append(header, body);
  host.appendChild(drawer);

  // -------------------------------------------------------------------------
  // Render Helpers
  // -------------------------------------------------------------------------

  const renderStatus = () => {
    statusEl.hidden = !statusMessage;
    statusEl.textContent = statusMessage;
    statusEl.className = `fn-status${statusKind === 'ok' ? ' ok' : statusKind === 'err' ? ' err' : ''}`;
  };

  const renderFormSelectors = () => {
    formCatChips.replaceChildren();
    for (const cat of FIELDNOTE_CATEGORIES) {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = `fn-chip${formCategory === cat ? ' active' : ''}`;
      b.textContent = CATEGORY_LABELS[cat];
      b.addEventListener('click', () => {
        formCategory = cat;
        renderFormSelectors();
      });
      formCatChips.appendChild(b);
    }

    sevChips.replaceChildren();
    ([1, 2, 3, 4, 5] as FieldNoteSeverity[]).forEach((lvl) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = `fn-chip${formSeverity === lvl ? ' active' : ''}`;
      b.textContent = `S${lvl}`;
      b.addEventListener('click', () => {
        formSeverity = lvl;
        renderFormSelectors();
      });
      sevChips.appendChild(b);
    });

    hazardNotice.hidden = formCategory !== 'hazard';
  };

  const renderFilterChips = () => {
    filterChips.replaceChildren();
    const allCats: Array<FieldNoteCategory | 'all'> = ['all', ...FIELDNOTE_CATEGORIES];
    for (const cat of allCats) {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = `fn-chip${activeCategory === cat ? ' active' : ''}`;
      b.textContent = cat === 'all' ? 'All' : CATEGORY_LABELS[cat];
      b.addEventListener('click', () => {
        activeCategory = cat;
        renderFilterChips();
        void renderList();
      });
      filterChips.appendChild(b);
    }
  };

  const captureCoordinates = (source: 'gps' | 'center') => {
    const pos =
      source === 'gps'
        ? (opts.getGpsPosition?.() ?? opts.getMapCenter?.())
        : (opts.getMapCenter?.() ?? opts.getGpsPosition?.());
    if (pos && Number.isFinite(pos.lat) && Number.isFinite(pos.lon)) {
      latField.inp.value = pos.lat.toFixed(6);
      lonField.inp.value = pos.lon.toFixed(6);
      if (pos.elevation !== undefined && pos.elevation !== null && Number.isFinite(pos.elevation)) {
        elevField.inp.value = String(Math.round(pos.elevation));
      }
      notify(source === 'gps' ? 'Captured GPS coordinates.' : 'Captured map center coordinates.', 'ok');
    } else {
      notify('Coordinates unavailable — enter lat/lon manually.', 'err');
    }
  };

  const renderList = async () => {
    const seq = ++renderSeq;
    const allNotes = await store.listNotes();
    if (seq !== renderSeq) return;

    railBadge.textContent = String(allNotes.length);
    railBadge.hidden = allNotes.length === 0;

    const q = searchQuery.trim().toLowerCase();
    cachedNotes = allNotes.filter((n) => {
      if (activeCategory !== 'all' && n.category !== activeCategory) return false;
      if (q) {
        const hay = `${n.title} ${n.body_md} ${n.category} ${n.geohash}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    listEl.replaceChildren();
    if (cachedNotes.length === 0) {
      const empty = document.createElement('div');
      empty.className = 'fn-empty';
      empty.textContent =
        allNotes.length === 0
          ? 'No FieldNotes yet. Tap "+ New Note" to record a signed offline note.'
          : 'No notes match the current filter.';
      listEl.appendChild(empty);
      return;
    }

    for (const note of cachedNotes) {
      const card = document.createElement('article');
      card.className = 'fn-card';

      const head = document.createElement('div');
      head.className = 'fn-card-head';

      const title = document.createElement('div');
      title.className = 'fn-card-title';
      title.textContent = note.title;

      const badges = document.createElement('div');
      badges.className = 'fn-badges';

      const catBadge = document.createElement('span');
      catBadge.className = 'fn-badge';
      catBadge.textContent = CATEGORY_LABELS[note.category] ?? note.category;

      const sevBadge = document.createElement('span');
      sevBadge.className = `fn-badge sev-${note.severity}`;
      sevBadge.textContent = `S${note.severity}`;

      const sigBadge = document.createElement('span');
      sigBadge.className = 'fn-badge verified';
      sigBadge.textContent = 'Ed25519 ✓';
      void verifyFieldNoteEvent(note).then((v) => {
        if (!v.ok) {
          sigBadge.className = 'fn-badge sev-5';
          sigBadge.textContent = 'Sig Invalid';
        }
      });

      badges.append(catBadge, sevBadge, sigBadge);
      head.append(title, badges);
      card.appendChild(head);

      if (note.body_md) {
        const bodyDiv = document.createElement('div');
        bodyDiv.className = 'fn-card-body';
        bodyDiv.textContent = note.body_md;
        card.appendChild(bodyDiv);
      }

      if (note.notice) {
        const noticeDiv = document.createElement('div');
        noticeDiv.className = 'fn-notice';
        noticeDiv.textContent = note.notice;
        card.appendChild(noticeDiv);
      }

      const meta = document.createElement('div');
      meta.className = 'fn-card-meta';
      const coordSpan = document.createElement('span');
      coordSpan.textContent = formatCoords(note.lat, note.lon, note.elevation);
      const timeSpan = document.createElement('span');
      timeSpan.textContent = formatTimestamp(note.created_at || note.observed_at);
      const fpSpan = document.createElement('span');
      fpSpan.textContent = `ID ${formatPubkeyFingerprint(note.author_pubkey).slice(0, 9)}`;
      meta.append(coordSpan, timeSpan, fpSpan);
      card.appendChild(meta);

      const actions = document.createElement('div');
      actions.className = 'fn-card-actions';

      if (opts.flyTo) {
        const btnFly = document.createElement('button');
        btnFly.type = 'button';
        btnFly.className = 'fn-btn compact';
        btnFly.textContent = 'Fly To';
        btnFly.addEventListener('click', () => {
          opts.flyTo?.(note.lat, note.lon, 14);
          setOpen(false);
        });
        actions.appendChild(btnFly);
      }

      const btnDel = document.createElement('button');
      btnDel.type = 'button';
      btnDel.className = 'fn-btn compact danger';
      btnDel.textContent = 'Delete';
      btnDel.addEventListener('click', async () => {
        await store.deleteNote(note.id);
        notify(`Deleted "${note.title}".`, 'ok');
        await renderList();
      });
      actions.appendChild(btnDel);

      card.appendChild(actions);
      listEl.appendChild(card);
    }
  };

  const setOpen = (open: boolean) => {
    drawerOpen = open;
    drawer.hidden = !open;
    railBtn.classList.toggle('active', open);
    railBtn.setAttribute('aria-expanded', String(open));
    opts.onToggle?.(open);
    if (open) {
      void renderList();
    }
  };

  // -------------------------------------------------------------------------
  // Event Wiring
  // -------------------------------------------------------------------------

  railBtn.addEventListener('click', () => setOpen(!drawerOpen));
  closeBtn.addEventListener('click', () => setOpen(false));

  keyBtn.addEventListener('click', async () => {
    const kp = await store.getKeypair();
    try {
      await navigator.clipboard?.writeText(kp.publicKeyHex);
      notify(`Copied Ed25519 pubkey (${kp.fingerprint})`, 'ok');
    } catch {
      notify(`Device key: ${kp.fingerprint}`, 'neutral');
    }
  });

  btnNew.addEventListener('click', () => {
    formVisible = !formVisible;
    form.hidden = !formVisible;
    if (formVisible && !latField.inp.value && !lonField.inp.value) {
      captureCoordinates('gps');
    }
  });

  btnCancelForm.addEventListener('click', () => {
    formVisible = false;
    form.hidden = true;
  });

  btnUseGps.addEventListener('click', () => captureCoordinates('gps'));
  btnUseCenter.addEventListener('click', () => captureCoordinates('center'));

  form.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    try {
      const lat = Number(latField.inp.value);
      const lon = Number(lonField.inp.value);
      const elev = elevField.inp.value.trim() ? Number(elevField.inp.value) : null;
      const saved = await store.createNote({
        title: titleInput.value,
        category: formCategory,
        severity: formSeverity,
        lat,
        lon,
        elevation: elev,
        body_md: bodyTextarea.value,
      });
      titleInput.value = '';
      bodyTextarea.value = '';
      formVisible = false;
      form.hidden = true;
      notify(`Signed & saved "${saved.title}" (${saved.event_id.slice(0, 8)}).`, 'ok');
      await renderList();
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Failed to save note.', 'err');
    }
  });

  btnExport.addEventListener('click', async () => {
    try {
      const bundle = await store.exportSignedBundle();
      const json = JSON.stringify(bundle, null, 2);
      const stamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19);
      triggerFileDownload(`nosignal-${stamp}.fieldnotes.json`, json);
      notify(`Exported ${bundle.events.length} Ed25519-signed note(s).`, 'ok');
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Export failed.', 'err');
    }
  });

  btnImport.addEventListener('click', () => {
    fileInput.value = '';
    fileInput.click();
  });

  fileInput.addEventListener('change', async () => {
    const file = fileInput.files?.[0];
    if (!file) return;
    try {
      const text = await file.text();
      const res = await store.importSignedBundle(text);
      if (res.rejected > 0 && res.imported === 0) {
        notify(`Import rejected: ${res.errors[0] ?? 'invalid signature'}`, 'err');
      } else {
        const msg = `Imported ${res.imported} verified note(s)` +
          (res.skippedDuplicates ? `, ${res.skippedDuplicates} duplicate(s)` : '') +
          (res.rejected ? `, ${res.rejected} rejected` : '') + '.';
        notify(msg, res.rejected > 0 ? 'err' : 'ok');
      }
      await renderList();
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Import error.', 'err');
    }
  });

  btnSync.addEventListener('click', async () => {
    const serverUrl = opts.getServerUrl?.() || 'http://127.0.0.1:8092';
    notify(`Syncing with ${serverUrl}/api/fieldnotes…`, 'neutral');
    const res = await store.syncWithServer(serverUrl);
    if (res.ok) {
      notify(`Synced: pushed ${res.pushed}, pulled ${res.pulled}.`, 'ok');
    } else {
      notify(`Sync issue: ${res.errors[0] ?? 'server unreachable'}`, 'err');
    }
    await renderList();
  });

  searchInput.addEventListener('input', () => {
    searchQuery = searchInput.value;
    void renderList();
  });

  // Initial render
  renderFormSelectors();
  renderFilterChips();
  void store.getKeypair().then((kp) => {
    keyBtn.textContent = `Ed25519 ID: ${kp.fingerprint}`;
  });
  void renderList();

  return {
    store,
    open: () => setOpen(true),
    close: () => setOpen(false),
    toggle: () => setOpen(!drawerOpen),
    isOpen: () => drawerOpen,
    refresh: () => renderList(),
    destroy: () => {
      railBtn.remove();
      drawer.remove();
    },
  };
}
