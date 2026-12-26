(() => {
  'use strict';

  const API_BASE = '/api/mesh';
  const DAYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'];

  const authState = {
    auth_enabled: false,
    authenticated: true,
    username: 'admin',
    must_change_password: false,
  };

  let authModalMode = 'login';
  let authModalClosable = false;
  let qrRequestSeq = 0;

  const state = {
    viewMode: 'basic',
    fullNodeId: '',
    qrModal: { mode: 'node', filename: '', uri: '', svg: '' },
    health: null,
    summary: null,
    stats: null,
    config: null,
    inventory: null,
    peers: null,
    transfers: null,
    storageConfig: null,
    timeseries: null,
    leaderboard: null,
    tsWindow: '1m',
    invSearch: '',
    invCategory: 'all',
    inspectedFiles: new Map(),
    openInspectFile: null,
    armedDeleteFile: null,
    armedDeleteTimer: null,
    uploadQueue: [],
    seedGate: null,
    seedGateError: null,
    metricsStatus: 'checking',
    dirtyPanels: new Set(),
    verifyResults: new Map(),
    activeTab: 'all',
    refreshTimer: null,
    isRefreshing: false,
    mutationEpoch: 0,
    lastCommittedEpoch: -1,
    activeRefreshPromise: null,
    queuedRefreshOpts: null,
    basic: {
      baselineUpKib: null,
      baselineDownKib: null,
      source: 'none',
      testedAt: null,
      preset: 'balanced',
      template: 'overnight_boost',
      quietStart: 7,
      quietEnd: 23,
      dayUpPct: 25,
      dayDownPct: 35,
      nightUpPct: 75,
      nightDownPct: 75,
      ledbatEnabled: true,
      targetRttMs: 80,
      backoffFactor: 0.5,
      timezone: 'UTC',
      manualOpen: false,
      probing: false,
      dirty: false,
    },
  };

  // ---------- Helpers ----------

  const $ = (id) => document.getElementById(id);

  function escapeHtml(val) {
    return String(val ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function formatBytes(bytes) {
    if (bytes === null || bytes === undefined || Number.isNaN(Number(bytes))) return '—';
    const n = Number(bytes);
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KiB`;
    if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(2)} MiB`;
    if (n < 1024 * 1024 * 1024 * 1024) return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GiB`;
    return `${(n / (1024 * 1024 * 1024 * 1024)).toFixed(2)} TiB`;
  }

  function formatCap(kibS) {
    if (kibS === null || kibS === undefined || Number.isNaN(Number(kibS))) return '—';
    const n = Number(kibS);
    if (n <= 0) return 'Unlimited';
    return `${n.toFixed(0)} KiB/s`;
  }

  function formatRate(kibS) {
    if (kibS === null || kibS === undefined || Number.isNaN(Number(kibS))) return '—';
    return `${Number(kibS).toFixed(1)} KiB/s`;
  }

  function truncateHash(hex, head = 12, tail = 8) {
    if (!hex) return '—';
    const s = String(hex);
    if (s.length <= head + tail + 3) return s;
    return `${s.slice(0, head)}…${s.slice(-tail)}`;
  }

  function setPill(el, text, variant) {
    if (!el) return;
    el.textContent = text;
    el.className = `status-pill ${variant || 'is-neutral'}`;
  }

  function showFeedback(el, message, isError) {
    if (!el) return;
    el.hidden = false;
    el.textContent = message;
    el.className = `form-feedback ${isError ? 'is-error' : 'is-success'}`;
  }

  function clearFeedback(el) {
    if (!el) return;
    el.hidden = true;
    el.textContent = '';
    el.className = 'form-feedback';
  }

  async function copyText(text, btn) {
    if (!text) return;
    const prev = btn ? btn.textContent : '';
    try {
      await navigator.clipboard.writeText(text);
      if (btn) {
        btn.textContent = 'Copied';
        window.setTimeout(() => { btn.textContent = prev; }, 1400);
      }
    } catch {
      if (btn) {
        btn.textContent = 'Copy Failed';
        window.setTimeout(() => { btn.textContent = prev; }, 1400);
      }
    }
  }

  async function apiFetch(path, options = {}) {
    const resp = await fetch(`${API_BASE}${path}`, {
      credentials: 'same-origin',
      ...options,
      headers: {
        ...(options.body ? { 'Content-Type': 'application/json' } : {}),
        ...(options.headers || {}),
      },
    });
    let data = null;
    const ct = resp.headers.get('content-type') || '';
    if (ct.includes('application/json')) {
      try {
        data = await resp.json();
      } catch {
        data = null;
      }
    } else {
      const txt = await resp.text();
      data = txt ? { error: txt } : null;
    }
    if (!resp.ok) {
      const errMsg = data?.error || data?.message || resp.statusText || `HTTP ${resp.status}`;
      const code = data?.code ? `${data.code}: ` : '';
      const err = new Error(`HTTP ${resp.status} — ${code}${errMsg}`);
      err.status = resp.status;
      err.payload = data;
      if (!path.startsWith('/auth/')) {
        handleAuthError(err);
      }
      throw err;
    }
    return data;
  }

  function isProtectedAccessBlocked() {
    return authState.auth_enabled && (!authState.authenticated || authState.must_change_password);
  }

  function updateAuthControlsUI() {
    const controls = $('auth-controls');
    const userLabel = $('auth-user-label');
    if (userLabel) userLabel.textContent = authState.username || 'admin';
    if (controls) {
      controls.hidden = !(authState.auth_enabled && authState.authenticated);
    }
  }

  function setAuthError(elId, message) {
    const el = $(elId);
    if (!el) return;
    if (message) {
      el.textContent = message;
      el.hidden = false;
    } else {
      el.textContent = '';
      el.hidden = true;
    }
  }

  function updatePasswordValidationUI() {
    const curEl = $('auth-current-password');
    const newEl = $('auth-new-password');
    const confirmEl = $('auth-confirm-password');
    const curPw = curEl?.value || '';
    const newPw = newEl?.value || '';
    const confirmPw = confirmEl?.value || '';

    const setRuleState = (id, stateName) => {
      const li = $(id);
      if (!li) return;
      li.className = `auth-pw-rule ${stateName}`;
      const icon = li.querySelector('.auth-pw-icon');
      if (icon) {
        icon.textContent = stateName === 'is-valid' ? '✓' : (stateName === 'is-invalid' ? '✕' : '○');
      }
    };

    const countEl = $('auth-rule-length-count');
    if (countEl) countEl.textContent = String(newPw.length);
    const lenValid = newPw.length >= 12;
    const lenState = newPw.length === 0 ? 'is-pending' : (lenValid ? 'is-valid' : 'is-invalid');
    setRuleState('auth-rule-length', lenState);

    const diffOk = curPw.length === 0 || newPw !== curPw;
    const diffState = newPw.length === 0 ? 'is-pending' : (diffOk ? 'is-valid' : 'is-invalid');
    setRuleState('auth-rule-diff', diffState);

    const matchEl = $('auth-match-status');
    let matchState = 'is-pending';
    if (confirmPw.length === 0) {
      matchState = 'is-pending';
      if (matchEl) {
        matchEl.textContent = '';
        matchEl.className = 'auth-match-status';
      }
    } else if (newPw.length > 0 && confirmPw === newPw) {
      matchState = 'is-valid';
      if (matchEl) {
        matchEl.textContent = '✓ Passwords match';
        matchEl.className = 'auth-match-status is-valid';
      }
    } else {
      matchState = 'is-invalid';
      if (matchEl) {
        matchEl.textContent = '✕ Passwords do not match';
        matchEl.className = 'auth-match-status is-invalid';
      }
    }
    setRuleState('auth-rule-match', matchState);

    if (newEl) {
      newEl.classList.remove('is-valid', 'is-invalid');
      if (newPw.length === 0) {
        newEl.removeAttribute('aria-invalid');
      } else if (lenValid && diffOk) {
        newEl.classList.add('is-valid');
        newEl.setAttribute('aria-invalid', 'false');
      } else {
        newEl.classList.add('is-invalid');
        newEl.setAttribute('aria-invalid', 'true');
      }
    }
    if (confirmEl) {
      confirmEl.classList.remove('is-valid', 'is-invalid');
      if (confirmPw.length === 0) {
        confirmEl.removeAttribute('aria-invalid');
      } else if (newPw.length > 0 && confirmPw === newPw) {
        confirmEl.classList.add('is-valid');
        confirmEl.setAttribute('aria-invalid', 'false');
      } else {
        confirmEl.classList.add('is-invalid');
        confirmEl.setAttribute('aria-invalid', 'true');
      }
    }
  }

  function openAuthModal(mode, { mandatory = false, message = '' } = {}) {
    const modal = $('auth-modal');
    const titleEl = $('auth-modal-title');
    const subtitleEl = $('auth-modal-subtitle');
    const loginForm = $('auth-login-form');
    const changeForm = $('auth-change-form');
    const mandatoryNote = $('auth-change-mandatory-note');
    const cancelBtn = $('auth-change-cancel-btn');
    if (!modal || !loginForm || !changeForm) return;

    authModalMode = mode;
    setAuthError('auth-login-error', '');
    setAuthError('auth-change-error', '');

    if (mode === 'change-password') {
      authModalClosable = !mandatory;
      loginForm.hidden = true;
      changeForm.hidden = false;
      if (titleEl) titleEl.textContent = mandatory ? 'Change Bootstrap Password' : 'Change Password';
      if (subtitleEl) {
        subtitleEl.textContent = mandatory
          ? 'A one-time bootstrap password is active. Rotate it to unlock operator controls.'
          : `Updating password for ${authState.username || 'admin'}.`;
      }
      if (mandatoryNote) mandatoryNote.hidden = !mandatory;
      if (cancelBtn) cancelBtn.hidden = mandatory;
      if (message) setAuthError('auth-change-error', message);
      updatePasswordValidationUI();
      modal.hidden = false;
      const curPw = $('auth-current-password');
      if (curPw) window.setTimeout(() => curPw.focus(), 0);
    } else {
      authModalClosable = false;
      loginForm.hidden = false;
      changeForm.hidden = true;
      if (titleEl) titleEl.textContent = 'Operator Sign In';
      if (subtitleEl) subtitleEl.textContent = 'Authenticate to access mesh controls and telemetry.';
      if (mandatoryNote) mandatoryNote.hidden = true;
      if (cancelBtn) cancelBtn.hidden = true;
      if (message) setAuthError('auth-login-error', message);
      modal.hidden = false;
      const pw = $('auth-password');
      if (pw) window.setTimeout(() => pw.focus(), 0);
    }
  }

  function closeAuthModal() {
    const modal = $('auth-modal');
    if (!modal) return;
    modal.hidden = true;
    authModalClosable = false;
    setAuthError('auth-login-error', '');
    setAuthError('auth-change-error', '');
  }

  function handleAuthError(err) {
    const code = err?.payload?.code || '';
    if (err?.status === 401 && code === 'AUTH_REQUIRED') {
      authState.auth_enabled = true;
      authState.authenticated = false;
      stopAutoRefresh();
      updateAuthControlsUI();
      closeQrModal();
      openAuthModal('login', { message: err.payload?.error || 'Session expired. Please sign in.' });
      return true;
    }
    if (err?.status === 403 && code === 'PASSWORD_CHANGE_REQUIRED') {
      authState.auth_enabled = true;
      authState.must_change_password = true;
      stopAutoRefresh();
      updateAuthControlsUI();
      closeQrModal();
      openAuthModal('change-password', { mandatory: true });
      return true;
    }
    return false;
  }

  async function checkAuthStatus() {
    try {
      const status = await apiFetch('/auth/status');
      authState.auth_enabled = Boolean(status?.auth_enabled);
      authState.authenticated = Boolean(status?.authenticated);
      authState.username = status?.username || 'admin';
      authState.must_change_password = Boolean(status?.must_change_password);
    } catch {
      authState.auth_enabled = false;
      authState.authenticated = true;
      authState.username = 'admin';
      authState.must_change_password = false;
    }

    updateAuthControlsUI();
    if (!authState.auth_enabled) {
      closeAuthModal();
      refreshAll({ forceForms: true }).then(() => startAutoRefresh());
      return;
    }
    if (!authState.authenticated) {
      stopAutoRefresh();
      openAuthModal('login');
      return;
    }
    if (authState.must_change_password) {
      stopAutoRefresh();
      openAuthModal('change-password', { mandatory: true });
      return;
    }
    closeAuthModal();
    refreshAll({ forceForms: true }).then(() => startAutoRefresh());
  }

  function clearOperatorState() {
    state.fullNodeId = '';
    state.health = null;
    state.summary = null;
    state.stats = null;
    state.config = null;
    state.inventory = null;
    state.peers = null;
    state.transfers = null;
    state.storageConfig = null;
    state.timeseries = null;
    state.leaderboard = null;
    state.seedGate = null;
    state.seedGateError = null;
    state.inspectedFiles.clear();
    state.openInspectFile = null;
    state.verifyResults.clear();
    state.dirtyPanels.clear();
    const copyNodeBtn = $('copy-node-id-btn');
    const qrNodeBtn = $('show-node-qr-btn');
    if (copyNodeBtn) copyNodeBtn.disabled = true;
    if (qrNodeBtn) qrNodeBtn.disabled = true;
  }

  function sanitizeQrSvg(rawSvg, uri) {
    const trimmed = String(rawSvg || '').trim();
    if (trimmed.startsWith('<svg') && !/<script/i.test(trimmed)) {
      return trimmed;
    }
    if (uri && window.NoSignalQr && typeof window.NoSignalQr.encodeQrSvg === 'function') {
      return window.NoSignalQr.encodeQrSvg(uri, 240, 4);
    }
    return '';
  }

  function sanitizeFilenameSlug(name) {
    return String(name || 'nosignalmesh')
      .replace(/[^a-zA-Z0-9._-]+/g, '-')
      .replace(/^-+|-+$/g, '') || 'nosignalmesh';
  }

  function closeQrModal() {
    const modal = $('qr-modal');
    if (!modal) return;
    qrRequestSeq += 1;
    modal.hidden = true;
  }

  async function renderQrModalContent({ mode, filename = '', title, subtitle }) {
    const modal = $('qr-modal');
    const titleEl = $('qr-modal-title');
    const subtitleEl = $('qr-modal-subtitle');
    const modeToggle = $('qr-mode-toggle');
    const svgBox = $('qr-svg-box');
    const metaPill = $('qr-meta-pill');
    const uriText = $('qr-uri-text');
    const copyBtn = $('qr-copy-uri-btn');
    const dlBtn = $('qr-download-svg-btn');
    const dropSec = $('qr-drop-section');
    const dropOut = $('qr-drop-output');
    const dropLink = $('qr-drop-link');
    const dropHint = $('qr-drop-hint');
    const catalogSec = $('qr-catalog-section');
    const catalogPre = $('qr-catalog-json');
    if (!modal || !svgBox || !uriText) return;

    const reqId = ++qrRequestSeq;
    state.qrModal = { mode, filename, uri: '', svg: '', dropUrl: '', catalogJson: '' };

    if (titleEl) titleEl.textContent = title;
    if (subtitleEl) subtitleEl.textContent = subtitle;
    if (modeToggle) modeToggle.hidden = mode === 'node';
    if (dropSec) dropSec.hidden = mode === 'node';
    if (dropOut) dropOut.hidden = true;
    if (dropLink) {
      dropLink.textContent = '';
      dropLink.href = '#';
    }
    if (dropHint) {
      dropHint.textContent = 'Publishes an offline mission manifest (format: any) so nearby browsers can download directly over Wi-Fi.';
    }
    if (catalogSec) {
      catalogSec.hidden = mode === 'node';
      catalogSec.open = false;
    }
    if (catalogPre) catalogPre.textContent = '';
    document.querySelectorAll('[data-qr-mode]').forEach((btn) => {
      btn.setAttribute('aria-selected', btn.getAttribute('data-qr-mode') === mode ? 'true' : 'false');
    });

    svgBox.innerHTML = '';
    uriText.value = '';
    if (copyBtn) copyBtn.disabled = true;
    if (dlBtn) dlBtn.disabled = true;
    setPill(metaPill, 'Generating QR…', 'is-neutral');
    modal.hidden = false;

    const endpoint = mode === 'node'
      ? '/qr?format=json&size=240'
      : `/files/${encodeURIComponent(filename)}/qr?mode=${encodeURIComponent(mode)}&format=json&size=240`;

    try {
      const res = await apiFetch(endpoint);
      if (reqId !== qrRequestSeq) return;
      const uri = String(res?.uri || '');
      const svg = sanitizeQrSvg(res?.svg, uri);
      if (!svg) throw new Error('QR SVG could not be rendered.');
      state.qrModal = { mode, filename, uri, svg };
      svgBox.innerHTML = svg;
      uriText.value = uri;
      if (copyBtn) copyBtn.disabled = !uri;
      if (dlBtn) dlBtn.disabled = !svg;
      const byteCount = Number(res?.bytes ?? new TextEncoder().encode(uri).length);
      const verLabel = res?.qr_version ? `QR v${res.qr_version}` : 'QR';
      const usedFallback = !String(res?.svg || '').trim().startsWith('<svg');
      setPill(metaPill, `${verLabel} · ${byteCount} B${usedFallback ? ' · local' : ''}`, 'is-sage');

      if (mode !== 'node' && catalogPre) {
        const invMatch = (state.inventory?.archives || []).find((a) => a.filename === filename) || {};
        const snippet = {
          filename,
          blake3_root: invMatch.blake3_root || '',
          size_bytes: invMatch.size_bytes || 0,
          endpoint_id: state.fullNodeId || '',
          ticket: uri,
          title: invMatch.title || filename,
          mime_type: invMatch.mime_type || 'application/octet-stream',
          file_kind: invMatch.file_kind || 'other',
          visibility: invMatch.visibility || 'link_only',
          ...(Array.isArray(invMatch.tags) && invMatch.tags.length > 0 ? { tags: invMatch.tags } : {}),
        };
        const jsonStr = JSON.stringify(snippet, null, 2);
        state.qrModal.catalogJson = jsonStr;
        catalogPre.textContent = jsonStr;
      }
    } catch (err) {
      if (reqId !== qrRequestSeq) return;
      if (mode === 'node' && state.fullNodeId && window.NoSignalQr?.encodeQrSvg) {
        const uri = `nosignalmesh://node/${state.fullNodeId}`;
        const svg = window.NoSignalQr.encodeQrSvg(uri, 240, 4);
        state.qrModal = { mode, filename, uri, svg };
        svgBox.innerHTML = svg;
        uriText.value = uri;
        if (copyBtn) copyBtn.disabled = false;
        if (dlBtn) dlBtn.disabled = false;
        setPill(metaPill, `Local QR · ${new TextEncoder().encode(uri).length} B`, 'is-warn');
        return;
      }
      setPill(metaPill, err?.payload?.error || err?.message || 'QR unavailable', 'is-locked');
    }
  }

  function openNodeQrModal() {
    if (!state.fullNodeId) return;
    renderQrModalContent({
      mode: 'node',
      filename: '',
      title: 'Node Pairing QR',
      subtitle: truncateHash(state.fullNodeId, 14, 10),
    });
  }

  function openFileQrModal(filename, mode = 'blob') {
    if (!filename) return;
    const safeMode = mode === 'mission' ? 'mission' : 'blob';
    renderQrModalContent({
      mode: safeMode,
      filename,
      title: safeMode === 'mission' ? 'NoSignalDrop Mission QR' : 'Mesh Blob Ticket QR',
      subtitle: filename,
    });
  }

  function extractErrorBanner(errMsg) {
    const banner = $('api-error-banner');
    const textEl = $('api-error-text');
    if (!banner || !textEl) return;
    if (errMsg) {
      textEl.textContent = errMsg;
      banner.hidden = false;
    } else {
      banner.hidden = true;
    }
  }

  // ---------- Renderers ----------

  function renderStatusStrip() {
    const h = state.health || {};
    const s = state.summary || {};
    const cfg = state.config || {};

    const node = s.node || {};
    const fullId = h.node_id || node.node_id || '';
    state.fullNodeId = fullId;
    const shortId = h.short_id || node.short_id || (fullId ? fullId.slice(0, 12) : '—');
    const nodeCodeEl = $('status-node-id');
    const copyNodeBtn = $('copy-node-id-btn');
    const qrNodeBtn = $('show-node-qr-btn');
    if (nodeCodeEl) {
      nodeCodeEl.textContent = fullId ? `${shortId} (${truncateHash(fullId, 8, 6)})` : shortId;
      nodeCodeEl.title = fullId || 'Local NodeId unavailable';
      nodeCodeEl.dataset.fullId = fullId;
    }
    if (copyNodeBtn) {
      copyNodeBtn.disabled = !fullId;
    }
    if (qrNodeBtn) {
      qrNodeBtn.disabled = !fullId;
    }

    const svcPill = $('header-service-pill');
    if (svcPill && h.service) {
      const displayService =
        h.service === 'openmapzim-node'
          ? 'nosignalmesh-node'
          : h.service === 'terrazim-slicer'
            ? 'nosignalmaps-slicer'
            : h.service;
      svcPill.textContent = `${displayService} · ${h.status || 'ok'}`;
    }

    const policy = cfg.policy || s.effective_policy || {};
    const relayMode = h.relay_mode || policy.relay_mode || 'disabled';
    const networkMode = h.network_mode || policy.network_mode || 'lan_mdns';
    setPill($('status-relay-mode'), relayMode, relayMode === 'default' ? 'is-sage' : 'is-neutral');
    setPill(
      $('status-network-mode'),
      networkMode,
      networkMode === 'internet_mesh' ? 'is-blaze' : networkMode === 'lan_mdns' ? 'is-sage' : 'is-warn'
    );

    const bw = s.bwprobe || {};
    const probeAllowed = h.bwprobe_allowed ?? bw.bwprobe_allowed ?? false;
    const probeEnabled = h.bwprobe_enabled ?? bw.bwprobe_enabled ?? false;
    if (!probeAllowed) {
      setPill($('status-bwprobe-lock'), 'LOCKED OFF', 'is-locked');
    } else if (probeEnabled) {
      setPill($('status-bwprobe-lock'), 'ARMED (<=8 MiB)', 'is-sage');
    } else {
      setPill($('status-bwprobe-lock'), 'ALLOWED (OFF)', 'is-warn');
    }

    const eff = cfg.effective_policy || s.effective_policy || {};
    const schedMode = eff.schedule_mode || 'unscheduled';
    const winLabel = eff.active_window_label || (h.active_schedule_window && h.active_schedule_window.label);
    const schedText = winLabel ? `${schedMode} · ${winLabel}` : schedMode;
    setPill(
      $('status-schedule'),
      schedText,
      schedMode === 'paused' ? 'is-locked' : schedMode === 'peak' ? 'is-warn' : schedMode === 'off_peak' ? 'is-sage' : 'is-neutral'
    );

    const syncEl = $('status-last-sync');
    if (syncEl) {
      const now = new Date();
      syncEl.textContent = now.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    }
  }

  function resolveQuotaMetrics() {
    const s = state.summary || {};
    const cfg = state.config || {};
    const sq = s.quotas || {};
    const limits = { ...(cfg.quotas || {}), ...(sq.limits || sq) };
    const usage = sq.usage || sq.counters || sq || {};
    const ds = s.data_shared || state.stats?.data_shared || {};

    const dailyUpBytes = Number(usage.daily_upload_bytes ?? (usage.daily_upload_mib != null ? usage.daily_upload_mib * 1048576 : ds.wan_upload_bytes ?? 0));
    const dailyDownBytes = Number(usage.daily_download_bytes ?? (usage.daily_download_mib != null ? usage.daily_download_mib * 1048576 : ds.wan_download_bytes ?? 0));
    const monthlyUpBytes = Number(usage.monthly_upload_bytes ?? (usage.monthly_upload_gib != null ? usage.monthly_upload_gib * 1073741824 : ds.wan_upload_bytes ?? 0));
    const monthlyDownBytes = Number(usage.monthly_download_bytes ?? (usage.monthly_download_gib != null ? usage.monthly_download_gib * 1073741824 : ds.wan_download_bytes ?? 0));

    const dailyUpLimitMib = Number(limits.daily_upload_limit_mib ?? 0);
    const dailyDownLimitMib = Number(limits.daily_download_limit_mib ?? 0);
    const monthlyUpLimitGib = Number(limits.monthly_upload_limit_gib ?? 0);
    const monthlyDownLimitGib = Number(limits.monthly_download_limit_gib ?? 0);

    const pct = (usedBytes, limitBytes, explicitPct) => {
      if (explicitPct !== undefined && explicitPct !== null && !Number.isNaN(Number(explicitPct))) {
        return Math.max(0, Number(explicitPct));
      }
      if (limitBytes <= 0) return 0;
      return Math.max(0, (usedBytes / limitBytes) * 100);
    };

    return {
      dailyUpBytes,
      dailyDownBytes,
      monthlyUpBytes,
      monthlyDownBytes,
      dailyUpLimitMib,
      dailyDownLimitMib,
      monthlyUpLimitGib,
      monthlyDownLimitGib,
      dailyUpPct: pct(dailyUpBytes, dailyUpLimitMib * 1048576, usage.daily_upload_pct),
      dailyDownPct: pct(dailyDownBytes, dailyDownLimitMib * 1048576, usage.daily_download_pct),
      monthlyUpPct: pct(monthlyUpBytes, monthlyUpLimitGib * 1073741824, usage.monthly_upload_pct),
      monthlyDownPct: pct(monthlyDownBytes, monthlyDownLimitGib * 1073741824, usage.monthly_download_pct),
    };
  }

  function renderTelemetry() {
    const s = state.summary || {};
    const st = state.stats || {};
    const cfg = state.config || {};

    const ds = s.data_shared || st.data_shared || {};
    const wanBytes = Number(ds.wan_upload_bytes || 0) + Number(ds.wan_download_bytes || 0);
    const lanBytes = Number(ds.wan_exempt_lan_bytes ?? (Number(ds.lan_upload_bytes || 0) + Number(ds.lan_download_bytes || 0)));
    const totalShared = Number(ds.total_shared_bytes ?? (wanBytes + lanBytes));

    $('kpi-shared-total').textContent = formatBytes(totalShared);
    $('kpi-shared-split').textContent = `WAN ${formatBytes(wanBytes)} · LAN-Exempt ${formatBytes(lanBytes)}`;

    const rl = cfg.rate_limits || s.rate_limits || {};
    const eff = cfg.effective_policy || s.effective_policy || {};
    const ledbat = st.ledbat || s.ledbat || {};

    $('kpi-rate-global').textContent = `${formatCap(rl.global_upload_kib_s)} ↑ · ${formatCap(rl.global_download_kib_s)} ↓`;
    const effUp = ledbat.effective_upload_kib_s ?? eff.effective_upload_kib_s ?? rl.global_upload_kib_s;
    const effDown = ledbat.effective_download_kib_s ?? eff.effective_download_kib_s ?? rl.global_download_kib_s;
    $('kpi-rate-effective').textContent = `Effective ${formatCap(effUp)} ↑ / ${formatCap(effDown)} ↓ · LEDBAT ${rl.ledbat_enabled ? 'ON' : 'OFF'}`;

    const q = resolveQuotaMetrics();
    const maxPct = Math.max(q.dailyUpPct, q.dailyDownPct, q.monthlyUpPct, q.monthlyDownPct);
    $('kpi-quota-summary').textContent = eff.wan_quota_exhausted
      ? 'EXHAUSTED (WAN Capped)'
      : `${maxPct.toFixed(1)}% Peak Usage`;
    $('kpi-quota-detail').textContent = `Daily ${formatBytes(q.dailyUpBytes + q.dailyDownBytes)} · Monthly ${formatBytes(q.monthlyUpBytes + q.monthlyDownBytes)}`;

    const schedMode = eff.schedule_mode || 'unscheduled';
    const schedCfg = cfg.schedules || s.schedules || {};
    $('kpi-schedule-mode').textContent = schedMode.toUpperCase();
    $('kpi-schedule-window').textContent = eff.active_window_label
      ? `${eff.active_window_label} (${schedCfg.timezone || 'UTC'})`
      : `Schedules ${schedCfg.enabled ? 'enabled (no active match)' : 'disabled'} · ${schedCfg.timezone || 'UTC'}`;

    const storage = s.storage || {};
    const archivesBytes = Number(storage.downloads_bytes ?? storage.pinned_archives_bytes ?? 0);
    const cacheBytes = Number(storage.slicer_cache_bytes ?? 0);
    const budget = storage.storage_budget || {};
    const budgetCapMib = Number(budget.max_storage_mib || eff.max_storage_mib || 0);
    $('kpi-storage-total').textContent = formatBytes(storage.total_consumed_bytes);
    $('kpi-storage-detail').textContent = budgetCapMib > 0
      ? `Archives ${formatBytes(archivesBytes)} · Cap ${budgetCapMib} MiB (${Number(budget.used_pct || 0).toFixed(1)}%) · Free ${formatBytes(storage.disk_free_bytes)}`
      : `Archives ${formatBytes(archivesBytes)} · Cache ${formatBytes(cacheBytes)} · Free ${formatBytes(storage.disk_free_bytes)}`;

    const peersData = state.peers || {};
    const queues = s.queues || st.queues || (state.transfers && state.transfers.queues) || {};
    const p0 = queues.P0 || { queued: 0, active: 0, completed: 0 };
    const p1 = queues.P1 || { queued: 0, active: 0, completed: 0 };
    const p2 = queues.P2 || { queued: 0, active: 0, completed: 0 };
    $('kpi-peers-count').textContent = `${peersData.connected_count ?? 0} / ${peersData.peer_count ?? state.health?.peer_count ?? 0} Peers`;
    $('kpi-queue-depth').textContent = `P0 ${p0.active + p0.queued} · P1 ${p1.active + p1.queued} · P2 ${p2.active + p2.queued}`;

    // Slicer metrics badge
    const slicerBadge = $('slicer-metrics-badge');
    if (s.slicer_metrics && slicerBadge) {
      const sm = s.slicer_metrics;
      slicerBadge.hidden = false;
      slicerBadge.textContent = `Slicer: ${sm.slices_built_total ?? 0} built · ${sm.cache_hits_total ?? 0} cache hits · ${sm.cached_slices_count ?? 0} cached (${formatBytes(sm.cached_slices_bytes ?? 0)})`;
    } else if (slicerBadge) {
      slicerBadge.hidden = true;
    }

    // Quota bars
    const quotaTag = $('quota-exhausted-tag');
    if (quotaTag) {
      quotaTag.textContent = eff.wan_quota_exhausted ? 'WAN Quota Exhausted' : 'Within Quota';
      quotaTag.className = `mono panel-tag ${eff.wan_quota_exhausted ? 'is-warn' : 'is-sage'}`;
    }

    const updateMeter = (textId, fillId, usedBytes, limitVal, unitLabel, pctVal, baseClass) => {
      const txtEl = $(textId);
      const fillEl = $(fillId);
      const limitStr = limitVal > 0 ? `${limitVal} ${unitLabel}` : 'Unlimited';
      const pctStr = limitVal > 0 ? `${pctVal.toFixed(1)}%` : '0%';
      if (txtEl) txtEl.textContent = `${formatBytes(usedBytes)} / ${limitStr} (${pctStr})`;
      if (fillEl) {
        const clamped = Math.min(100, Math.max(0, pctVal));
        fillEl.style.width = `${clamped}%`;
        fillEl.className = `meter-fill ${pctVal >= 100 ? 'is-danger' : pctVal >= 85 ? 'is-warn' : baseClass}`;
      }
    };

    updateMeter('meter-daily-up-text', 'meter-daily-up-fill', q.dailyUpBytes, q.dailyUpLimitMib, 'MiB', q.dailyUpPct, 'is-blaze');
    updateMeter('meter-daily-down-text', 'meter-daily-down-fill', q.dailyDownBytes, q.dailyDownLimitMib, 'MiB', q.dailyDownPct, 'is-sage');
    updateMeter('meter-monthly-up-text', 'meter-monthly-up-fill', q.monthlyUpBytes, q.monthlyUpLimitGib, 'GiB', q.monthlyUpPct, 'is-blaze');
    updateMeter('meter-monthly-down-text', 'meter-monthly-down-fill', q.monthlyDownBytes, q.monthlyDownLimitGib, 'GiB', q.monthlyDownPct, 'is-sage');

    const splitTotal = wanBytes + lanBytes;
    const wanPct = splitTotal > 0 ? (wanBytes / splitTotal) * 100 : 0;
    const lanPct = splitTotal > 0 ? (lanBytes / splitTotal) * 100 : 0;
    $('meter-split-text').textContent = `${wanPct.toFixed(0)}% WAN (${formatBytes(wanBytes)}) · ${lanPct.toFixed(0)}% LAN-Exempt (${formatBytes(lanBytes)})`;
    $('meter-split-wan').style.width = `${wanPct}%`;
    $('meter-split-lan').style.width = `${lanPct}%`;

    // Queues & LEDBAT
    const fmtQueue = (obj) => `${obj.active ?? 0} active · ${obj.queued ?? 0} queued · ${obj.completed ?? 0} done`;
    $('queue-p0-counts').textContent = fmtQueue(p0);
    $('queue-p1-counts').textContent = fmtQueue(p1);
    $('queue-p2-counts').textContent = fmtQueue(p2);

    const ledbatTag = $('ledbat-status-tag');
    if (ledbatTag) {
      const enabled = ledbat.enabled ?? rl.ledbat_enabled ?? false;
      const backoffActive = Boolean(ledbat.backoff_active);
      ledbatTag.textContent = !enabled ? 'LEDBAT Disabled' : backoffActive ? 'Backoff Active' : 'LEDBAT Nominal';
      ledbatTag.className = `mono panel-tag ${!enabled ? '' : backoffActive ? 'is-warn' : 'is-sage'}`;
    }

    $('ledbat-target-rtt').textContent = `${Number(ledbat.target_rtt_ms ?? rl.target_rtt_ms ?? 100).toFixed(0)} ms`;
    const p50 = ledbat.observed_rtt_p50_ms != null ? Number(ledbat.observed_rtt_p50_ms).toFixed(1) : '—';
    const p95 = ledbat.observed_rtt_p95_ms != null ? Number(ledbat.observed_rtt_p95_ms).toFixed(1) : '—';
    $('ledbat-observed-rtt').textContent = `${p50} / ${p95} ms`;
    $('ledbat-backoff').textContent = `${ledbat.backoff_active ? 'ACTIVE' : 'Idle'} (×${Number(ledbat.backoff_factor ?? rl.backoff_factor ?? 0.5).toFixed(2)})`;
    $('storage-disk-free').textContent = formatBytes(storage.disk_free_bytes);

    const breakdownEl = $('storage-breakdown-list');
    if (breakdownEl) {
      const items = Array.isArray(storage.breakdown) ? storage.breakdown : [];
      breakdownEl.innerHTML = items.map((b) => (
        `<span class="storage-pill">${escapeHtml(b.label || b.category)}: ${escapeHtml(formatBytes(b.bytes))} (${Number(b.item_count || 0)})</span>`
      )).join('');
    }

    renderGauges();
    renderStorageDonut();
    renderThroughputChart();
  }

  // ---------- ReUI-Inspired Pure-SVG Gauges & Charts ----------

  function buildRadialGaugeSvg(pct, centerText, colorHex) {
    const r = 34;
    const cx = 48;
    const cy = 44;
    const startDeg = 150;
    const sweepDeg = 240;
    const toRad = (deg) => (deg * Math.PI) / 180;
    const pt = (deg) => [
      cx + r * Math.cos(toRad(deg)),
      cy + r * Math.sin(toRad(deg)),
    ];
    const [sx, sy] = pt(startDeg);
    const [ex, ey] = pt(startDeg + sweepDeg);
    const arcPath = `M ${sx.toFixed(2)} ${sy.toFixed(2)} A ${r} ${r} 0 1 1 ${ex.toFixed(2)} ${ey.toFixed(2)}`;
    const clamped = Math.max(0, Math.min(100, Number(pct) || 0));
    const endFillDeg = startDeg + (sweepDeg * clamped) / 100;
    const [fx, fy] = pt(endFillDeg);
    const largeArc = (sweepDeg * clamped) / 100 > 180 ? 1 : 0;
    const fillPath = clamped > 0.2
      ? `M ${sx.toFixed(2)} ${sy.toFixed(2)} A ${r} ${r} 0 ${largeArc} 1 ${fx.toFixed(2)} ${fy.toFixed(2)}`
      : '';
    return `
      <svg viewBox="0 0 96 76" role="img" aria-label="${escapeHtml(centerText)}">
        <path d="${arcPath}" fill="none" stroke="#dde2dc" stroke-width="7.5" stroke-linecap="round"></path>
        ${fillPath ? `<path d="${fillPath}" fill="none" stroke="${colorHex}" stroke-width="7.5" stroke-linecap="round"></path>` : ''}
        <text x="${cx}" y="${cy + 3}" text-anchor="middle" fill="#111827" font-size="15" font-weight="700" font-family="var(--font-mono)">${escapeHtml(centerText)}</text>
      </svg>
    `;
  }

  function renderGauges() {
    const q = resolveQuotaMetrics();
    const maxQuotaPct = Math.max(q.dailyUpPct, q.dailyDownPct, q.monthlyUpPct, q.monthlyDownPct);
    const quotaColor = maxQuotaPct >= 100 ? '#c9362b' : maxQuotaPct >= 80 ? '#c27803' : '#0f8a5f';
    const quotaWrap = $('gauge-quota-svg');
    if (quotaWrap) {
      quotaWrap.innerHTML = buildRadialGaugeSvg(maxQuotaPct, `${Math.round(Math.min(999, maxQuotaPct))}%`, quotaColor);
    }
    const quotaSub = $('gauge-quota-sub');
    if (quotaSub) {
      const hasLimit = (q.dailyUpLimitMib + q.dailyDownLimitMib + q.monthlyUpLimitGib + q.monthlyDownLimitGib) > 0;
      quotaSub.textContent = hasLimit
        ? `Daily ${formatBytes(q.dailyUpBytes + q.dailyDownBytes)} · Monthly ${formatBytes(q.monthlyUpBytes + q.monthlyDownBytes)}`
        : 'Unlimited WAN quota configured';
    }

    const storage = state.summary?.storage || {};
    const budget = storage.storage_budget || {};
    const budgetCapMib = Number(budget.max_storage_mib || state.config?.policy?.max_storage_mib || 0);
    const consumed = Number(storage.total_consumed_bytes || 0);
    const diskFree = Number(storage.disk_free_bytes || state.storageConfig?.disk_free_bytes || 0);
    let storagePct = 0;
    let storageSubText = 'Volume utilization';
    if (budgetCapMib > 0) {
      storagePct = Number(budget.used_pct || 0);
      storageSubText = `${formatBytes(consumed)} of ${budgetCapMib} MiB cap`;
    } else if (consumed + diskFree > 0) {
      const diskTotal = Number(storage.disk_total_bytes || state.storageConfig?.disk_total_bytes || (consumed + diskFree));
      const diskUsed = Math.max(0, diskTotal - diskFree);
      storagePct = diskTotal > 0 ? (diskUsed / diskTotal) * 100 : 0;
      storageSubText = `${formatBytes(diskFree)} free on volume`;
    }
    const storageColor = storagePct >= 95 ? '#c9362b' : storagePct >= 80 ? '#c27803' : '#0f8a5f';
    const storagePctLabel = storagePct > 0 && storagePct < 1 ? `${storagePct.toFixed(1)}%` : `${Math.round(Math.min(100, storagePct))}%`;
    const storageWrap = $('gauge-storage-svg');
    if (storageWrap) {
      storageWrap.innerHTML = buildRadialGaugeSvg(storagePct > 0 && storagePct < 2 ? 2 : storagePct, storagePctLabel, storageColor);
    }
    const storageSub = $('gauge-storage-sub');
    if (storageSub) {
      const dirLabel = state.storageConfig?.downloads_dir || storage.downloads_dir;
      storageSub.textContent = dirLabel ? `${storageSubText} · ${dirLabel.split('/').filter(Boolean).pop() || dirLabel}` : storageSubText;
    }

    const swarmWrap = $('gauge-swarm-svg');
    const swarmSub = $('gauge-swarm-sub');
    const sgPacks = Array.isArray(state.seedGate?.packs) ? state.seedGate.packs : [];
    const sgThresh = Number(state.seedGate?.saturation_threshold || 0);
    if (sgPacks.length > 0 && sgThresh > 0) {
      const avgSeeders = sgPacks.reduce((acc, p) => acc + Number(p.verified_seeders_count ?? p.verified_seeders ?? 0), 0) / sgPacks.length;
      const satPct = Math.min(100, (avgSeeders / sgThresh) * 100);
      if (swarmWrap) {
        swarmWrap.innerHTML = buildRadialGaugeSvg(satPct, `${Math.round(satPct)}%`, satPct >= 100 ? '#0f8a5f' : '#1d5fd6');
      }
      if (swarmSub) {
        swarmSub.textContent = `${avgSeeders.toFixed(1)} / ${sgThresh} avg verified seeders`;
      }
    } else {
      const conn = Number(state.peers?.connected_count || 0);
      const tot = Number(state.peers?.peer_count || state.health?.peer_count || 0);
      const ratioPct = tot > 0 ? (conn / tot) * 100 : 0;
      if (swarmWrap) {
        swarmWrap.innerHTML = buildRadialGaugeSvg(ratioPct, `${conn}/${tot}`, conn > 0 ? '#0f8a5f' : '#94a3b8');
      }
      if (swarmSub) {
        swarmSub.textContent = tot > 0 ? `${Math.round(ratioPct)}% peers connected` : 'Awaiting mesh peers';
      }
    }
  }

  function formatBucketTime(unixS, win) {
    if (!unixS) return '—';
    const d = new Date(Number(unixS) * 1000);
    if (Number.isNaN(d.getTime())) return '—';
    if (win === '1d') {
      return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
    }
    if (win === '1h') {
      return d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit' });
    }
    return d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
  }

  function renderThroughputChart() {
    const stage = $('throughput-chart-stage');
    const summaryEl = $('throughput-chart-summary');
    const readoutEl = $('throughput-hover-readout');
    if (!stage) return;

    const ts = state.timeseries;
    const pts = Array.isArray(ts?.points) ? ts.points : [];
    const win = ts?.window || state.tsWindow || '1m';

    if (summaryEl && ts?.summary) {
      summaryEl.textContent = `Window total: ${formatBytes(ts.summary.total_upload_bytes)} ↑ · ${formatBytes(ts.summary.total_download_bytes)} ↓ · Peak ${formatBytes(ts.summary.peak_bucket_bytes)}/bucket`;
    }

    if (pts.length === 0) {
      stage.innerHTML = '<div class="chart-empty">No transfer buckets recorded for this window yet.</div>';
      if (readoutEl) readoutEl.textContent = 'No traffic in window';
      return;
    }

    const W = 640;
    const H = 176;
    const padL = 78;
    const padR = 16;
    const padT = 16;
    const padB = 28;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const series = pts.map((p) => ({
      ts: p.bucket_unix_s,
      up: Number(p.wan_upload_bytes || 0) + Number(p.lan_upload_bytes || 0),
      down: Number(p.wan_download_bytes || 0) + Number(p.lan_download_bytes || 0),
      lan: Number(p.lan_upload_bytes || 0) + Number(p.lan_download_bytes || 0),
    }));
    const maxVal = Math.max(1024, ...series.map((s) => Math.max(s.up, s.down)));

    const xOf = (i) => (series.length === 1 ? padL + plotW / 2 : padL + (i / (series.length - 1)) * plotW);
    const yOf = (v) => padT + plotH - (v / maxVal) * plotH;

    const linePath = (key) => series.map((s, i) => `${i === 0 ? 'M' : 'L'} ${xOf(i).toFixed(1)} ${yOf(s[key]).toFixed(1)}`).join(' ');
    const areaPath = (key) => {
      if (series.length === 1) {
        const x = xOf(0);
        const y = yOf(series[0][key]);
        return `M ${(x - 16).toFixed(1)} ${(padT + plotH).toFixed(1)} L ${(x - 16).toFixed(1)} ${y.toFixed(1)} L ${(x + 16).toFixed(1)} ${y.toFixed(1)} L ${(x + 16).toFixed(1)} ${(padT + plotH).toFixed(1)} Z`;
      }
      return `${linePath(key)} L ${xOf(series.length - 1).toFixed(1)} ${(padT + plotH).toFixed(1)} L ${xOf(0).toFixed(1)} ${(padT + plotH).toFixed(1)} Z`;
    };

    const gridSteps = [0, 0.5, 1];
    const gridSvg = gridSteps.map((f) => {
      const y = padT + plotH - f * plotH;
      const lbl = formatBytes(Math.round(f * maxVal));
      return `
        <line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="#e2e8f0" stroke-dasharray="3 4"></line>
        <text x="${padL - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" fill="#526071" font-size="10.5" font-family="var(--font-mono)">${escapeHtml(lbl)}</text>
      `;
    }).join('');

    const labelIdx = series.length === 1 ? [0] : [0, Math.floor((series.length - 1) / 2), series.length - 1];
    const uniqueIdx = Array.from(new Set(labelIdx));
    const xLabelsSvg = uniqueIdx.map((i) => (
      `<text x="${xOf(i).toFixed(1)}" y="${H - 6}" text-anchor="${i === 0 && series.length > 1 ? 'start' : i === series.length - 1 && series.length > 1 ? 'end' : 'middle'}" fill="#526071" font-size="10.5" font-family="var(--font-mono)">${escapeHtml(formatBucketTime(series[i].ts, win))}</text>`
    )).join('');

    const hitW = series.length === 1 ? plotW : plotW / Math.max(1, series.length - 1);
    const hitColsSvg = series.map((s, i) => {
      const cx = xOf(i);
      const rx = Math.max(padL, cx - hitW / 2);
      return `<rect class="ts-hit" data-ts-idx="${i}" x="${rx.toFixed(1)}" y="${padT}" width="${Math.max(8, hitW).toFixed(1)}" height="${plotH}" fill="transparent"></rect>`;
    }).join('');

    stage.innerHTML = `
      <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet" role="img" aria-label="Network transfer throughput chart">
        <defs>
          <linearGradient id="tsGradUp" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="#1d5fd6" stop-opacity="0.18"></stop>
            <stop offset="100%" stop-color="#1d5fd6" stop-opacity="0.01"></stop>
          </linearGradient>
          <linearGradient id="tsGradDown" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="#0f8a5f" stop-opacity="0.18"></stop>
            <stop offset="100%" stop-color="#0f8a5f" stop-opacity="0.01"></stop>
          </linearGradient>
        </defs>
        ${gridSvg}
        <path d="${areaPath('down')}" fill="url(#tsGradDown)"></path>
        <path d="${linePath('down')}" fill="none" stroke="#0f8a5f" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"></path>
        <path d="${areaPath('up')}" fill="url(#tsGradUp)"></path>
        <path d="${linePath('up')}" fill="none" stroke="#1d5fd6" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"></path>
        ${series.length === 1 ? `<circle cx="${xOf(0).toFixed(1)}" cy="${yOf(series[0].down).toFixed(1)}" r="4" fill="#0f8a5f"></circle><circle cx="${xOf(0).toFixed(1)}" cy="${yOf(series[0].up).toFixed(1)}" r="4" fill="#1d5fd6"></circle>` : ''}
        <line id="ts-crosshair" x1="0" y1="${padT}" x2="0" y2="${padT + plotH}" stroke="#475569" stroke-dasharray="2 3" visibility="hidden"></line>
        ${xLabelsSvg}
        ${hitColsSvg}
      </svg>
    `;

    const cross = stage.querySelector('#ts-crosshair');
    stage.querySelectorAll('.ts-hit').forEach((rect) => {
      rect.addEventListener('mouseenter', () => {
        const idx = Number(rect.getAttribute('data-ts-idx'));
        const pt = series[idx];
        if (!pt) return;
        if (cross) {
          cross.setAttribute('x1', xOf(idx).toFixed(1));
          cross.setAttribute('x2', xOf(idx).toFixed(1));
          cross.setAttribute('visibility', 'visible');
        }
        if (readoutEl) {
          readoutEl.textContent = `${formatBucketTime(pt.ts, win)} · ↑ ${formatBytes(pt.up)} · ↓ ${formatBytes(pt.down)}${pt.lan > 0 ? ` (LAN ${formatBytes(pt.lan)})` : ''}`;
        }
      });
    });
    stage.addEventListener('mouseleave', () => {
      if (cross) cross.setAttribute('visibility', 'hidden');
      if (readoutEl) readoutEl.textContent = 'Hover chart to inspect bucket';
    });
  }

  const DONUT_COLORS = {
    terrazim: '#0f8a5f',
    streetzim: '#1d5fd6',
    boundaries: '#c27803',
    imagery: '#0284c7',
    trails: '#7c3aed',
    marinezim: '#0891b2',
    slicer_cache: '#b45309',
    mesh_state: '#64748b',
    other: '#94a3b8',
  };
  const DONUT_LABELS = {
    terrazim: 'Terrain',
    streetzim: 'Streets',
    boundaries: 'Boundaries',
    imagery: 'Imagery',
    trails: 'Trails',
    marinezim: 'Marine',
    slicer_cache: 'Slicer Cache',
    mesh_state: 'Node State',
    other: 'Other',
  };

  function renderStorageDonut() {
    const svgWrap = $('storage-donut-svg');
    const legendEl = $('storage-donut-legend');
    const countTag = $('storage-donut-count-tag');
    if (!svgWrap || !legendEl) return;

    const archives = state.inventory?.archives || [];
    if (countTag) {
      countTag.textContent = `${archives.length} pack${archives.length === 1 ? '' : 's'}`;
    }

    const totals = new Map();
    for (const a of archives) {
      const key = DONUT_LABELS[a.project] ? a.project : 'other';
      totals.set(key, (totals.get(key) || 0) + Number(a.size_bytes || 0) + Number(a.idx_bytes || 0));
    }
    const storage = state.summary?.storage || {};
    if (Number(storage.slicer_cache_bytes || 0) > 0) {
      totals.set('slicer_cache', Number(storage.slicer_cache_bytes));
    }
    if (Number(storage.mesh_state_bytes || 0) > 0) {
      totals.set('mesh_state', Number(storage.mesh_state_bytes));
    }

    const slices = Array.from(totals.entries())
      .filter(([, bytes]) => bytes > 0)
      .sort((a, b) => b[1] - a[1]);
    const grandTotal = slices.reduce((acc, [, b]) => acc + b, 0);

    const r = 60;
    const circ = 2 * Math.PI * r;
    let offset = 0;
    const arcsSvg = slices.length === 0
      ? `<circle cx="82" cy="82" r="${r}" fill="none" stroke="#dde2dc" stroke-width="18"></circle>`
      : slices.map(([cat, bytes]) => {
          const len = (bytes / grandTotal) * circ;
          const color = DONUT_COLORS[cat] || DONUT_COLORS.other;
          const seg = `<circle cx="82" cy="82" r="${r}" fill="none" stroke="${color}" stroke-width="18" stroke-dasharray="${len.toFixed(2)} ${circ.toFixed(2)}" stroke-dashoffset="${(-offset).toFixed(2)}" transform="rotate(-90 82 82)"></circle>`;
          offset += len;
          return seg;
        }).join('');

    svgWrap.innerHTML = `
      <svg viewBox="0 0 164 164" role="img" aria-label="Storage composition donut chart">
        <circle cx="82" cy="82" r="${r}" fill="none" stroke="#eef1ec" stroke-width="18"></circle>
        ${arcsSvg}
        <text x="82" y="79" text-anchor="middle" fill="#111827" font-size="14" font-weight="700" font-family="var(--font-mono)">${escapeHtml(formatBytes(grandTotal))}</text>
        <text x="82" y="96" text-anchor="middle" fill="#526071" font-size="10.5">Total Tracked</text>
      </svg>
    `;

    if (slices.length === 0) {
      legendEl.innerHTML = '<li><span class="donut-legend-name">No packs indexed yet</span><span class="donut-legend-val">0 B</span></li>';
    } else {
      legendEl.innerHTML = slices.map(([cat, bytes]) => {
        const pct = grandTotal > 0 ? Math.round((bytes / grandTotal) * 100) : 0;
        const color = DONUT_COLORS[cat] || DONUT_COLORS.other;
        return `
          <li>
            <span class="donut-legend-name"><span class="legend-swatch" style="background:${color}"></span>${escapeHtml(DONUT_LABELS[cat] || cat)}</span>
            <span class="donut-legend-val">${escapeHtml(formatBytes(bytes))} · ${pct}%</span>
          </li>
        `;
      }).join('');
    }
  }

  function renderSwarmTelemetry() {
    const statusPill = $('swarm-status-pill');
    const standbyCard = $('swarm-standby-card');
    const activeGrid = $('swarm-active-grid');
    if (!statusPill || !standbyCard || !activeGrid) return;

    const swarm = state.summary?.swarm ?? state.stats?.swarm ?? null;
    if (!swarm || typeof swarm !== 'object') {
      setPill(statusPill, 'Standby · Python Only', 'is-neutral');
      standbyCard.hidden = false;
      activeGrid.hidden = true;
      return;
    }

    const activeSwarms = swarm.active_swarms ?? state.health?.active_swarms;
    const pillLabel = activeSwarms !== undefined && activeSwarms !== null
      ? `Sidecar Active · ${Number(activeSwarms)} Swarm${Number(activeSwarms) === 1 ? '' : 's'}`
      : 'Sidecar Active';
    setPill(statusPill, pillLabel, 'is-sage');
    standbyCard.hidden = true;
    activeGrid.hidden = false;

    const ratioEl = $('swarm-origin-ratio');
    if (ratioEl) {
      const ratio = Number(swarm.origin_upload_ratio);
      ratioEl.textContent = Number.isFinite(ratio) ? `${ratio.toFixed(2)}×` : '—';
    }

    const dupEl = $('swarm-endgame-dup-bytes');
    if (dupEl) {
      dupEl.textContent = formatBytes(swarm.endgame_duplicate_bytes ?? 0);
    }

    const relayEl = $('swarm-custom-relay-url');
    if (relayEl) {
      const liveRelay = state.summary?.sidecar_addr?.relay_url;
      relayEl.textContent = swarm.custom_relay_url
        ? String(swarm.custom_relay_url)
        : liveRelay
          ? String(liveRelay)
          : 'Default (RelayMode)';
    }

    const alpnEl = $('swarm-custom-alpn');
    if (alpnEl) {
      alpnEl.textContent = swarm.custom_alpn ? String(swarm.custom_alpn) : 'Default ALPN';
    }

    const rarityListEl = $('swarm-rarity-list');
    const rarityTagEl = $('swarm-rarity-total-tag');
    if (rarityListEl) {
      const dist = swarm.piece_rarity_distribution && typeof swarm.piece_rarity_distribution === 'object'
        ? swarm.piece_rarity_distribution
        : {};
      const entries = Object.entries(dist);
      const totalPieces = entries.reduce((acc, [, count]) => acc + Math.max(0, Number(count) || 0), 0);
      if (rarityTagEl) {
        rarityTagEl.textContent = `${totalPieces} piece${totalPieces === 1 ? '' : 's'}`;
      }
      if (entries.length === 0) {
        rarityListEl.innerHTML = '<div class="swarm-empty">No piece rarity distribution reported yet.</div>';
      } else {
        rarityListEl.innerHTML = entries.map(([bucket, rawCount]) => {
          const count = Math.max(0, Number(rawCount) || 0);
          const pct = totalPieces > 0 ? (count / totalPieces) * 100 : 0;
          const label = /^\d+\+?$/.test(bucket) ? `Replica count ${bucket}` : bucket;
          const fillClass = bucket === '0' ? 'is-danger' : bucket === '1' ? 'is-warn' : 'is-sage';
          return `
            <div class="meter-row">
              <div class="meter-meta">
                <span>${escapeHtml(label)}</span>
                <span class="mono">${count} (${pct.toFixed(1)}%)</span>
              </div>
              <div class="meter-track"><div class="meter-fill ${fillClass}" style="width: ${Math.min(100, pct).toFixed(1)}%"></div></div>
            </div>
          `;
        }).join('');
      }
    }

    const backoffListEl = $('swarm-backoff-list');
    const peersTagEl = $('swarm-peers-total-tag');
    if (backoffListEl) {
      const scores = swarm.peer_backoff_scores && typeof swarm.peer_backoff_scores === 'object'
        ? swarm.peer_backoff_scores
        : {};
      const entries = Object.entries(scores);
      if (peersTagEl) {
        peersTagEl.textContent = `${entries.length} peer${entries.length === 1 ? '' : 's'}`;
      }
      if (entries.length === 0) {
        backoffListEl.innerHTML = '<div class="swarm-empty">No swarm peer backoff scores recorded yet.</div>';
      } else {
        backoffListEl.innerHTML = entries.map(([peerId, rawScore]) => {
          const score = Number(rawScore);
          const valid = Number.isFinite(score);
          const pillCls = !valid ? 'is-neutral' : score >= 0.8 ? 'is-sage' : score >= 0.4 ? 'is-warn' : 'is-locked';
          const scoreText = valid ? score.toFixed(2) : '—';
          return `
            <div class="swarm-backoff-row">
              <code class="swarm-peer-id" title="${escapeHtml(peerId)}">${escapeHtml(truncateHash(peerId, 12, 8))}</code>
              <span class="status-pill ${pillCls}">score ${escapeHtml(scoreText)}</span>
            </div>
          `;
        }).join('');
      }
    }

    // Sidecar data plane + Storage Budget + Sync Jobs
    const scAddr = state.summary?.sidecar_addr || null;
    const metaEl = $('iroh-dataplane-meta');
    if (metaEl) {
      if (scAddr) {
        const site = scAddr.site_name || state.summary?.node?.site_name || 'local';
        const modeTag = scAddr.strip_private_addrs ? 'Public-WAN (RFC1918/Tailscale Stripped)' : 'All Addrs';
        const rUrl = scAddr.relay_url ? ` · Relay ${scAddr.relay_url}` : '';
        metaEl.textContent = `Site ${site} · ${truncateHash(scAddr.endpoint_id, 10, 6)} · ${modeTag}${rUrl}`;
      } else {
        metaEl.textContent = 'Sidecar attached';
      }
    }

    const sb = state.summary?.storage?.storage_budget || {};
    const maxMib = Number(sb.max_storage_mib || state.summary?.effective_policy?.max_storage_mib || 0);
    const budgetTag = $('storage-budget-tag');
    const budgetRow = $('storage-budget-meter-row');
    if (budgetTag && budgetRow) {
      if (maxMib > 0) {
        const usedMib = Number(sb.used_mib || 0);
        const usedPct = Math.min(100, Math.max(0, Number(sb.used_pct || 0)));
        budgetTag.textContent = `Cap ${maxMib} MiB (${usedPct.toFixed(1)}%)`;
        budgetTag.className = `mono panel-tag ${usedPct >= 90 ? 'is-warn' : 'is-sage'}`;
        budgetRow.hidden = false;
        $('meter-storage-budget-text').textContent = `${usedMib.toFixed(2)} MiB / ${maxMib} MiB (${usedPct.toFixed(1)}%)`;
        const fill = $('meter-storage-budget-fill');
        fill.style.width = `${usedPct.toFixed(1)}%`;
        fill.className = `meter-fill ${usedPct >= 95 ? 'is-danger' : usedPct >= 80 ? 'is-warn' : 'is-sage'}`;
      } else {
        budgetTag.textContent = 'Budget: Unlimited';
        budgetTag.className = 'mono panel-tag is-sage';
        budgetRow.hidden = true;
      }
    }

    const syncTbody = $('sync-jobs-tbody');
    if (syncTbody) {
      const jobs = Array.isArray(state.summary?.sync_jobs) ? state.summary.sync_jobs : [];
      if (jobs.length === 0) {
        syncTbody.innerHTML = '<tr><td colspan="6" class="table-empty">No Iroh swarm sync jobs started yet.</td></tr>';
      } else {
        syncTbody.innerHTML = jobs.slice(0, 20).map((j) => {
          const pct = Math.min(100, Math.max(0, Number(j.progress_pct || 0)));
          const st = String(j.status || 'running');
          const stCls = st === 'completed' ? 'is-sage' : st === 'running' ? 'is-blaze' : (st === 'quota_exhausted' || st === 'schedule_paused') ? 'is-warn' : 'is-locked';
          const paths = Array.isArray(j.path_kinds) && j.path_kinds.length > 0 ? j.path_kinds.join(', ') : 'iroh';
          const contribs = j.peer_contributions && typeof j.peer_contributions === 'object'
            ? Object.entries(j.peer_contributions).map(([pid, b]) => `${truncateHash(pid, 6, 4)}: ${formatBytes(b)}`).join(' · ')
            : 'Pending';
          const rttStr = j.observed_rtt_ms != null ? ` · ${Number(j.observed_rtt_ms).toFixed(1)} ms` : '';
          const skipStr = Number(j.skipped_verified_pieces || 0) > 0 ? ` · ${j.skipped_verified_pieces} resumed` : '';
          const errStr = j.error_code ? ` (${j.error_code})` : '';
          return `
            <tr>
              <td>
                <strong>${escapeHtml(j.filename || truncateHash(j.blake3_root, 8, 6))}</strong>
                <span class="cell-sub mono">${escapeHtml(truncateHash(j.blake3_root, 8, 6))} · ${escapeHtml(formatBytes(j.size_bytes))}</span>
              </td>
              <td>
                <div class="sync-prog-wrap">
                  <div class="meter-track"><div class="meter-fill ${st === 'completed' ? 'is-sage' : 'is-blaze'}" style="width: ${pct.toFixed(1)}%"></div></div>
                  <span class="cell-sub mono">${Number(j.pieces_done || 0)}/${Number(j.pieces_total || 0)} pcs (${pct.toFixed(1)}%${escapeHtml(skipStr)})</span>
                </div>
              </td>
              <td>
                <span class="status-pill is-neutral">${escapeHtml(j.phase || '—')}</span>
                <span class="cell-sub mono">origin ${(Number(j.origin_upload_ratio || 0)).toFixed(2)}×</span>
              </td>
              <td class="num">${escapeHtml(formatRate(j.throughput_kib_s))}</td>
              <td>
                <span class="mono">${escapeHtml(paths)}${escapeHtml(rttStr)}</span>
                <span class="cell-sub mono">${escapeHtml(contribs)}</span>
              </td>
              <td><span class="status-pill ${stCls}">${escapeHtml(st + errStr)}</span></td>
            </tr>
          `;
        }).join('');
      }
    }
  }

  // ---------- Forms Population & Policy Lock ----------

  function syncProbeLockUI() {
    const relaySelect = $('relay_mode');
    const netSelect = $('network_mode');
    const bwCheckbox = $('bwprobe_enabled');
    const badge = $('policy-bwprobe-badge');
    const note = $('bwprobe-lock-note');
    if (!relaySelect || !netSelect || !bwCheckbox || !badge || !note) return;

    const relay = relaySelect.value;
    const net = netSelect.value;
    const locked = relay === 'disabled' || net !== 'internet_mesh';

    if (locked) {
      bwCheckbox.checked = false;
      bwCheckbox.disabled = true;
      badge.textContent = 'LOCKED OFF';
      badge.className = 'status-pill is-locked';
      note.textContent = `Locked off when relay_mode="${relay}" or network_mode="${net}". Attempting to run or enable returns HTTP 409 Conflict.`;
    } else {
      bwCheckbox.disabled = false;
      badge.textContent = bwCheckbox.checked ? 'ENABLED' : 'ALLOWED (OFF)';
      badge.className = `status-pill ${bwCheckbox.checked ? 'is-sage' : 'is-warn'}`;
      note.textContent = 'Permitted in internet_mesh + RelayMode::Default. Hard-capped at <= 3.0s and <= 8 MiB.';
    }
  }

  function createWindowRow(win = {}) {
    const row = document.createElement('div');
    row.className = 'window-row';
    const selectedDays = new Set(Array.isArray(win.days) ? win.days : DAYS);
    const uid = Math.random().toString(36).slice(2, 7);

    row.innerHTML = `
      <div class="window-fields">
        <div class="field">
          <label for="win-id-${uid}">Window ID</label>
          <input id="win-id-${uid}" data-win-field="id" type="text" value="${escapeHtml(win.id || '')}" placeholder="offpeak_night" required>
        </div>
        <div class="field">
          <label for="win-label-${uid}">Label</label>
          <input id="win-label-${uid}" data-win-field="label" type="text" value="${escapeHtml(win.label || '')}" placeholder="Night Off-Peak" required>
        </div>
        <div class="field">
          <label for="win-mode-${uid}">Mode</label>
          <select id="win-mode-${uid}" data-win-field="mode">
            <option value="off_peak" ${win.mode === 'off_peak' ? 'selected' : ''}>off_peak</option>
            <option value="peak" ${win.mode === 'peak' ? 'selected' : ''}>peak</option>
            <option value="paused" ${win.mode === 'paused' ? 'selected' : ''}>paused</option>
          </select>
        </div>
        <div class="field">
          <label for="win-start-${uid}">Start (HH:MM)</label>
          <input id="win-start-${uid}" data-win-field="start_hhmm" type="text" maxlength="5" value="${escapeHtml(win.start_hhmm || '22:00')}" placeholder="22:00" required>
        </div>
        <div class="field">
          <label for="win-end-${uid}">End (HH:MM)</label>
          <input id="win-end-${uid}" data-win-field="end_hhmm" type="text" maxlength="5" value="${escapeHtml(win.end_hhmm || '06:00')}" placeholder="06:00" required>
        </div>
        <div class="field">
          <label for="win-up-${uid}">Upload (KiB/s)</label>
          <input id="win-up-${uid}" data-win-field="upload_kib_s" type="number" min="0" step="any" value="${escapeHtml(win.upload_kib_s ?? 0)}">
        </div>
        <div class="field">
          <label for="win-down-${uid}">Download (KiB/s)</label>
          <input id="win-down-${uid}" data-win-field="download_kib_s" type="number" min="0" step="any" value="${escapeHtml(win.download_kib_s ?? 0)}">
        </div>
      </div>
      <div class="window-bottom">
        <div class="days-group" role="group" aria-label="Active days">
          ${DAYS.map((d) => `
            <label class="day-pill">
              <input type="checkbox" data-win-day="${d}" ${selectedDays.has(d) ? 'checked' : ''}>
              <span>${d}</span>
            </label>
          `).join('')}
        </div>
        <button type="button" class="action-btn" data-remove-window>Remove</button>
      </div>
    `;

    row.querySelector('[data-remove-window]')?.addEventListener('click', () => {
      row.remove();
      state.dirtyPanels.add('schedules');
      renderScheduleEmptyState();
    });

    row.addEventListener('input', () => state.dirtyPanels.add('schedules'));
    row.addEventListener('change', () => state.dirtyPanels.add('schedules'));

    return row;
  }

  function renderScheduleEmptyState() {
    const list = $('schedule-windows-list');
    if (!list) return;
    const existingEmpty = list.querySelector('.schedule-empty');
    const rowCount = list.querySelectorAll('.window-row').length;
    if (rowCount === 0 && !existingEmpty) {
      const empty = document.createElement('div');
      empty.className = 'schedule-empty';
      empty.textContent = 'No scheduled windows configured. Global rate limits apply at all hours unless windows are added.';
      list.appendChild(empty);
    } else if (rowCount > 0 && existingEmpty) {
      existingEmpty.remove();
    }
  }

  function populateForms(force = false) {
    const cfg = state.config || {};
    const s = state.summary || {};

    if ((force || !state.dirtyPanels.has('rate-limits')) && (cfg.rate_limits || s.rate_limits)) {
      const rl = cfg.rate_limits || s.rate_limits;
      $('global_upload_kib_s').value = rl.global_upload_kib_s ?? 0;
      $('global_download_kib_s').value = rl.global_download_kib_s ?? 0;
      $('per_peer_upload_kib_s').value = rl.per_peer_upload_kib_s ?? 0;
      $('per_peer_download_kib_s').value = rl.per_peer_download_kib_s ?? 0;
      $('ledbat_enabled').checked = Boolean(rl.ledbat_enabled);
      $('target_rtt_ms').value = rl.target_rtt_ms ?? 100;
      $('backoff_factor').value = rl.backoff_factor ?? 0.5;
    }

    if ((force || !state.dirtyPanels.has('quotas')) && (cfg.quotas || s.quotas)) {
      const q = cfg.quotas || s.quotas?.limits || s.quotas;
      $('daily_upload_limit_mib').value = q.daily_upload_limit_mib ?? 0;
      $('daily_download_limit_mib').value = q.daily_download_limit_mib ?? 0;
      $('monthly_upload_limit_gib').value = q.monthly_upload_limit_gib ?? 0;
      $('monthly_download_limit_gib').value = q.monthly_download_limit_gib ?? 0;
      $('reset_daily_counters').checked = false;
      $('reset_monthly_counters').checked = false;
    }

    if ((force || !state.dirtyPanels.has('policy')) && (cfg.policy || state.health)) {
      const p = cfg.policy || {};
      $('relay_mode').value = p.relay_mode || state.health?.relay_mode || 'disabled';
      $('network_mode').value = p.network_mode || state.health?.network_mode || 'lan_mdns';
      $('lan_mdns_exempt').checked = p.lan_mdns_exempt !== undefined ? Boolean(p.lan_mdns_exempt) : true;
      $('bwprobe_enabled').checked = Boolean(p.bwprobe_enabled ?? state.health?.bwprobe_enabled);
      syncProbeLockUI();
    }

    if ((force || !state.dirtyPanels.has('schedules')) && (cfg.schedules || s.schedules)) {
      const sc = cfg.schedules || s.schedules;
      $('schedules_enabled').checked = Boolean(sc.enabled);
      $('schedules_timezone').value = sc.timezone || 'UTC';
      const list = $('schedule-windows-list');
      if (list) {
        list.innerHTML = '';
        const wins = Array.isArray(sc.windows) ? sc.windows : [];
        wins.forEach((w) => list.appendChild(createWindowRow(w)));
        renderScheduleEmptyState();
      }
    }

    populateStorageForm(force);
    syncBasicFromConfig(force);
  }

  function renderSharesListHtml(shares) {
    if (!Array.isArray(shares) || shares.length === 0) {
      return '<div class="field-hint">No storage paths configured yet.</div>';
    }
    return shares.map((sh) => {
      const roleLabel = sh.role === 'primary_downloads' ? 'Primary' : 'Share (RO)';
      const writeCls = sh.writable && sh.role === 'primary_downloads' ? 'is-sage' : sh.exists ? 'is-neutral' : 'is-warn';
      const writeLabel = !sh.exists ? 'Missing' : sh.writable && sh.role === 'primary_downloads' ? 'Writable' : 'Read-Only';
      return `
        <div class="share-item">
          <span class="share-item-path">${escapeHtml(sh.path)}</span>
          <span class="share-item-badges">
            <span class="status-pill is-neutral">${escapeHtml(roleLabel)} · ${escapeHtml(sh.filesystem_hint || 'local')}</span>
            <span class="status-pill ${writeCls}">${escapeHtml(writeLabel)}</span>
            <span class="mono">${Number(sh.archive_count || 0)} pack${Number(sh.archive_count || 0) === 1 ? '' : 's'} · ${escapeHtml(formatBytes(sh.bytes))}</span>
          </span>
        </div>
      `;
    }).join('');
  }

  function populateStorageForm(force = false) {
    const sc = state.storageConfig;
    const badge = $('storage-write-badge');
    const hint = $('storage-disk-hint');
    const targetPath = $('upload-target-path');
    if (sc) {
      if (badge) {
        if (!sc.downloads_dir) setPill(badge, 'Not Set', 'is-warn');
        else if (!sc.exists) setPill(badge, 'Missing Dir', 'is-warn');
        else if (sc.writable) setPill(badge, `Writable · ${sc.filesystem_hint || 'local'}`, 'is-sage');
        else setPill(badge, `Read-Only · ${sc.filesystem_hint || 'local'}`, 'is-locked');
      }
      if (hint) {
        hint.textContent = sc.disk_total_bytes > 0
          ? `${formatBytes(sc.disk_free_bytes)} free of ${formatBytes(sc.disk_total_bytes)} on active mount.`
          : 'Absolute path on host or mounted Docker volume.';
      }
      if (targetPath) {
        targetPath.textContent = sc.downloads_dir ? `Target: ${sc.downloads_dir}` : 'Target: unconfigured';
      }
      if (force || !state.dirtyPanels.has('storage')) {
        const dlInput = $('storage_downloads_dir');
        const exInput = $('storage_extra_dirs');
        const capInput = $('storage_max_mib');
        if (dlInput) dlInput.value = sc.downloads_dir || '';
        if (exInput) exInput.value = Array.isArray(sc.extra_scan_dirs) ? sc.extra_scan_dirs.join('\n') : '';
        if (capInput) capInput.value = Number(sc.max_storage_mib ?? 0);
      }
      const listHtml = renderSharesListHtml(sc.shares);
      const listEl = $('storage-shares-list');
      const toolListEl = $('pack-tool-shares-list');
      if (listEl) listEl.innerHTML = listHtml;
      if (toolListEl) toolListEl.innerHTML = listHtml;
    } else if (badge) {
      setPill(badge, 'Unavailable', 'is-neutral');
    }
  }

  // ---------- Tables Rendering ----------

  function renderInventory() {
    const tbody = $('inventory-tbody');
    if (!tbody) return;
    const allArchives = state.inventory?.archives || [];
    if (allArchives.length === 0) {
      tbody.innerHTML = '<tr><td colspan="7" class="table-empty">No .zim archives found in configured downloads directory or mounted shares.</td></tr>';
      return;
    }

    const q = (state.invSearch || '').trim().toLowerCase();
    const cat = state.invCategory || 'all';
    const knownCats = new Set(['terrazim', 'streetzim', 'boundaries', 'imagery', 'trails', 'marinezim']);
    const archives = allArchives.filter((a) => {
      if (cat !== 'all') {
        const proj = String(a.project || 'other').toLowerCase();
        if (cat === 'other' ? knownCats.has(proj) : proj !== cat) return false;
      }
      if (!q) return true;
      const hay = `${a.filename || ''} ${a.title || ''} ${a.region || ''} ${a.blake3_root || ''} ${a.project || ''}`.toLowerCase();
      return hay.includes(q);
    });

    if (archives.length === 0) {
      tbody.innerHTML = '<tr><td colspan="7" class="table-empty">No archives match the current filter.</td></tr>';
      return;
    }

    tbody.innerHTML = archives.map((a) => {
      const root = a.blake3_root || '';
      const fname = a.filename || '';
      const ticketVal = a.ticket || a.iroh_ticket || '';
      const verifyState = state.verifyResults.get(root);
      let integrityHtml = `<span class="mono">${Number(a.verified_chunks || 0)} / ${Number(a.chunk_count || 0)} chunks</span><span class="cell-sub">${Number(a.chunk_size_bytes || 1024)} B chunks</span>`;
      if (verifyState) {
        integrityHtml += `<div class="verify-note ${verifyState.ok ? 'is-ok' : 'is-err'}" data-testid="verify-result-${escapeHtml(root)}">${escapeHtml(verifyState.message)}</div>`;
      }

      const idxHtml = a.idx_present
        ? `<span class="badge-good mono">${Number(a.idx_tile_count || 0).toLocaleString('en-US')} tiles</span><span class="cell-sub">${escapeHtml(formatBytes(a.idx_bytes))}</span>`
        : '<span class="cell-sub">No .zim.idx</span>';

      const isShare = a.path_role === 'mounted_share';
      const deletable = a.deletable !== undefined ? Boolean(a.deletable) : !isShare;
      const isArmed = state.armedDeleteFile === fname;
      const isInspected = state.openInspectFile === fname;

      let drawerHtml = '';
      if (isInspected) {
        const info = state.inspectedFiles.get(fname) || a;
        const meta = info.metadata || info;
        const boundsStr = Array.isArray(info.bounds) ? info.bounds.map((v) => Number(v).toFixed(3)).join(', ') : '—';
        const fullTicket = info.ticket || info.iroh_ticket || ticketVal;
        const tagsStr = Array.isArray(meta.tags) ? meta.tags.join(', ') : '';
        const visVal = meta.visibility === 'catalog' ? 'catalog' : 'link_only';
        drawerHtml = `
          <tr class="inspect-drawer-row" data-inspect-drawer="${escapeHtml(fname)}">
            <td colspan="7">
              <dl class="inspect-grid">
                <div><dt>Source Directory</dt><dd class="mono">${escapeHtml(info.source_dir || '—')} (${escapeHtml(info.path_role === 'mounted_share' ? 'Read-Only Share' : 'Primary')})</dd></div>
                <div><dt>Kind &amp; MIME</dt><dd class="mono">${escapeHtml(info.file_kind || a.file_kind || 'other')} · ${escapeHtml(info.mime_type || a.mime_type || 'application/octet-stream')}</dd></div>
                <div><dt>Bounds [W, S, E, N]</dt><dd class="mono">${escapeHtml(boundsStr)}</dd></div>
                <div><dt>.zim.idx Sidecar</dt><dd class="mono">${info.idx_present ? `${Number(info.idx_tile_count || 0).toLocaleString('en-US')} tiles · ${escapeHtml(formatBytes(info.idx_bytes))}` : 'Not present'}</dd></div>
                <div><dt>Visibility &amp; License</dt><dd class="mono">${escapeHtml(visVal)}${meta.license ? ` · ${escapeHtml(meta.license)}` : ''}</dd></div>
                <div><dt>Share Ticket</dt><dd class="mono">${escapeHtml(fullTicket || 'Unavailable')}</dd></div>
              </dl>
              <details class="inspect-meta-details">
                <summary>Edit Metadata (nosignalmesh.item-meta.v1)</summary>
                <form class="inspect-meta-form" data-meta-form="${escapeHtml(fname)}">
                  <div class="upload-meta-grid">
                    <div class="field"><label>Title</label><input name="title" type="text" value="${escapeHtml(meta.title || '')}"></div>
                    <div class="field"><label>Category</label><input name="category" type="text" value="${escapeHtml(meta.category || '')}"></div>
                    <div class="field"><label>Tags (comma-separated)</label><input name="tags" type="text" value="${escapeHtml(tagsStr)}"></div>
                    <div class="field"><label>Visibility</label><select name="visibility"><option value="link_only" ${visVal === 'link_only' ? 'selected' : ''}>Link Only</option><option value="catalog" ${visVal === 'catalog' ? 'selected' : ''}>Catalog</option></select></div>
                    <div class="field"><label>Author</label><input name="author" type="text" value="${escapeHtml(meta.author || '')}"></div>
                    <div class="field"><label>License</label><input name="license" type="text" value="${escapeHtml(meta.license || '')}"></div>
                    <div class="field upload-meta-full"><label>Description</label><input name="description" type="text" value="${escapeHtml(meta.description || '')}"></div>
                  </div>
                  <div class="form-actions">
                    <span class="field-hint" data-meta-status></span>
                    <button type="submit" class="btn btn-primary btn-compact">Save Metadata</button>
                  </div>
                </form>
              </details>
            </td>
          </tr>
        `;
      }

      const tagChips = Array.isArray(a.tags) && a.tags.length > 0
        ? `<div class="tag-chip-row">${a.tags.slice(0, 3).map((t) => `<span class="tag-chip">${escapeHtml(t)}</span>`).join('')}</div>`
        : '';

      return `
        <tr data-archive-row="${escapeHtml(fname)}">
          <td>
            <strong>${escapeHtml(fname)}</strong>
            <span class="cell-sub">${escapeHtml(a.title || fname)}${isShare ? ' · Mounted Share (RO)' : ''}</span>
            ${tagChips}
          </td>
          <td>
            <span>${escapeHtml(a.project || a.file_kind || 'other')}</span>
            <span class="cell-sub">${escapeHtml(a.region || a.mime_type || '—')}</span>
          </td>
          <td class="num">${escapeHtml(formatBytes(a.size_bytes))}</td>
          <td>${idxHtml}</td>
          <td>
            <div class="hash-cell">
              <code class="hash-code" title="${escapeHtml(root)}">${escapeHtml(truncateHash(root, 10, 8))}</code>
              <button type="button" class="action-btn" data-copy-value="${escapeHtml(root)}">Copy BLAKE3</button>
            </div>
          </td>
          <td>${integrityHtml}</td>
          <td>
            <div class="row-actions">
              <button type="button" class="action-btn is-primary" data-verify-root="${escapeHtml(root)}">Verify Chunks</button>
              <button type="button" class="action-btn" data-inspect-file="${escapeHtml(fname)}">${isInspected ? 'Close' : 'Inspect'}</button>
              <button type="button" class="copy-btn qr-file-btn" data-qr-file="${escapeHtml(fname)}" data-testid="qr-file-btn">Share / QR</button>
              <button type="button" class="action-btn" data-copy-value="${escapeHtml(ticketVal)}">Copy Ticket</button>
              <button type="button" class="action-btn ${isArmed ? 'is-danger-armed' : 'is-danger'}" data-delete-file="${escapeHtml(fname)}" ${deletable ? '' : 'disabled title="Read-only mounted share"'}>${isArmed ? 'Confirm Delete' : 'Delete'}</button>
            </div>
          </td>
        </tr>
        ${drawerHtml}
      `;
    }).join('');
  }

  function renderPeers() {
    const tbody = $('peers-tbody');
    if (!tbody) return;
    const peers = state.peers?.peers || [];
    if (peers.length === 0) {
      tbody.innerHTML = '<tr><td colspan="7" class="table-empty">No active or recent peers recorded yet.</td></tr>';
      return;
    }

    tbody.innerHTML = peers.map((p) => {
      const transportPill = p.exempt_from_wan_caps
        ? `<span class="status-pill is-sage">${escapeHtml(p.transport)} · WAN Exempt</span>`
        : `<span class="status-pill is-neutral">${escapeHtml(p.transport)}</span>`;
      const statusCls = p.status === 'connected' ? 'is-sage' : p.status === 'throttled' ? 'is-warn' : p.status === 'offline' ? 'is-locked' : 'is-neutral';

      return `
        <tr>
          <td>
            <strong>${escapeHtml(p.label || truncateHash(p.node_id, 10, 6))}</strong>
            <span class="cell-sub mono" title="${escapeHtml(p.node_id)}">${escapeHtml(truncateHash(p.node_id, 10, 6))}</span>
          </td>
          <td>${transportPill}</td>
          <td class="mono">${escapeHtml(p.addr || '—')}</td>
          <td class="num">${p.rtt_ms != null ? `${Number(p.rtt_ms).toFixed(1)} ms` : '—'}</td>
          <td class="num">${escapeHtml(formatRate(p.upload_kib_s))} / ${escapeHtml(formatRate(p.download_kib_s))}</td>
          <td class="num">${escapeHtml(formatBytes(p.bytes_sent))} ↑ · ${escapeHtml(formatBytes(p.bytes_received))} ↓</td>
          <td><span class="status-pill ${statusCls}">${escapeHtml(p.status || 'idle')}</span></td>
        </tr>
      `;
    }).join('');
  }

  function renderTransfers() {
    const tbody = $('transfers-tbody');
    if (!tbody) return;
    const active = state.transfers?.active || [];
    const recent = state.transfers?.recent || [];
    const rows = [...active, ...recent];

    if (rows.length === 0) {
      tbody.innerHTML = '<tr><td colspan="7" class="table-empty">No active or recent mesh transfers recorded.</td></tr>';
      return;
    }

    tbody.innerHTML = rows.map((t) => {
      const prioCls = t.priority === 'P0' ? 'is-p0' : t.priority === 'P1' ? 'is-p1' : 'is-p2';
      const stateCls = t.state === 'completed' ? 'is-sage' : t.state === 'active' ? 'is-blaze' : t.state === 'throttled' ? 'is-warn' : t.state === 'failed' ? 'is-locked' : 'is-neutral';
      const pct = t.bytes_total > 0 ? Math.min(100, Math.round((t.bytes_done / t.bytes_total) * 100)) : 0;

      return `
        <tr>
          <td>
            <code class="mono">${escapeHtml(truncateHash(t.transfer_id, 12, 4))}</code>
            <span class="cell-sub">${escapeHtml(t.direction || '—')}</span>
          </td>
          <td><span class="prio-badge ${prioCls}">${escapeHtml(t.priority || 'P2')}</span></td>
          <td>
            <strong>${escapeHtml(t.archive || '—')}</strong>
            <span class="cell-sub">${escapeHtml(t.kind || 'full_zim')}</span>
          </td>
          <td>
            <span class="mono">${escapeHtml(truncateHash(t.peer_node_id, 10, 4))}</span>
            <span class="cell-sub">${escapeHtml(t.transport || '—')}${t.exempt_wan_cap ? ' · WAN Exempt' : ''}</span>
          </td>
          <td class="num">
            ${Number(t.verified_chunks || 0)}/${Number(t.total_chunks || 0)} chunks
            <span class="cell-sub">${escapeHtml(formatBytes(t.bytes_done))} / ${escapeHtml(formatBytes(t.bytes_total))} (${pct}%)</span>
          </td>
          <td class="num">${escapeHtml(formatRate(t.rate_kib_s))}</td>
          <td><span class="status-pill ${stateCls}">${escapeHtml(t.state || 'queued')}</span></td>
        </tr>
      `;
    }).join('');
  }

  async function fetchSeedGateStatus() {
    const resp = await fetch('/api/seed-gate/status', { cache: 'no-store', credentials: 'same-origin' });
    if (!resp.ok) {
      throw new Error(`HTTP ${resp.status}`);
    }
    return resp.json();
  }

  async function probeMetricsEndpoint() {
    const resp = await fetch('/metrics', { cache: 'no-store', credentials: 'same-origin' });
    if (!resp.ok) {
      return { ok: false, status: resp.status };
    }
    const txt = await resp.text();
    const hasSeedMetrics = txt.includes('nosignalmesh_seed_gate_');
    return { ok: true, status: resp.status, hasSeedMetrics };
  }

  function renderSeedGate() {
    const statusPill = $('seed-gate-status-pill');
    const metricsPill = $('metrics-endpoint-pill');
    const bucketEl = $('sg-bucket-name');
    const ttlEl = $('sg-presign-ttl');
    const satEl = $('sg-saturation-threshold');
    const protoEl = $('sg-audit-proto');
    const bytesEl = $('sg-bytes-30d');
    const archEl = $('sg-archive-summary');
    const tbody = $('seed-gate-tbody');
    const footnote = $('seed-gate-footnote');

    if (metricsPill) {
      if (state.metricsStatus === 'ok-sg') {
        setPill(metricsPill, 'GET /metrics · OK (seed_gate)', 'is-sage');
      } else if (state.metricsStatus === 'ok') {
        setPill(metricsPill, 'GET /metrics · OK', 'is-sage');
      } else if (state.metricsStatus === 'unavailable') {
        setPill(metricsPill, 'GET /metrics · Unavailable', 'is-warn');
      } else {
        setPill(metricsPill, 'GET /metrics · Checking', 'is-neutral');
      }
    }

    const sg = state.seedGate;
    if (!sg) {
      if (statusPill) {
        setPill(
          statusPill,
          state.seedGateError ? 'R2 Seed-Gate · Standby' : 'R2 Seed-Gate · Checking',
          'is-neutral'
        );
      }
      if (tbody) {
        const msg = state.seedGateError
          ? 'Seed-Gate endpoint not attached on this node (standby mode).'
          : 'Loading Seed-Gate status from GET /api/seed-gate/status…';
        tbody.innerHTML = `<tr><td colspan="6" class="table-empty">${escapeHtml(msg)}</td></tr>`;
      }
      return;
    }

    const enabled = Boolean(sg.r2_enabled);
    const threshold = Math.max(1, Number(sg.saturation_threshold || 10));
    const packs = Array.isArray(sg.packs) ? sg.packs : [];
    const totalBytes30d = packs.reduce((acc, p) => acc + Number(p.r2_bytes_leased_30d || 0), 0);
    const archiveReady = packs.filter((p) => Boolean(p.archive_org_available)).length;
    const saturatedCount = packs.filter((p) => Boolean(p.swarm_healthy)).length;

    if (statusPill) {
      if (enabled) {
        setPill(statusPill, `R2 Leasing Active · ${saturatedCount}/${packs.length} Saturated`, 'is-sage');
      } else {
        setPill(statusPill, 'R2 Leasing Disabled', 'is-warn');
      }
    }
    if (bucketEl) bucketEl.textContent = sg.bucket_name || 'nosignalmesh-seed-private';
    if (ttlEl) ttlEl.textContent = `<= ${Number(sg.presign_max_expires_s || 900)} s`;
    if (satEl) satEl.textContent = `${threshold} verified`;
    if (protoEl) {
      const alpn = sg.audit_alpn || '/nosignalmesh/bao-range/1';
      const chunks = Number(sg.audit_chunk_count || 3);
      const tmo = Number(sg.audit_timeout_s || 5.0).toFixed(1);
      protoEl.textContent = `${chunks}×16 KiB · <${tmo}s`;
      protoEl.title = alpn;
    }
    if (bytesEl) bytesEl.textContent = formatBytes(totalBytes30d);
    if (archEl) {
      archEl.textContent = packs.length > 0 ? `${archiveReady}/${packs.length} ready` : '0 packs';
    }
    if (footnote) {
      footnote.textContent = enabled
        ? `Bucket ${sg.bucket_name || 'nosignalmesh-seed-private'} enforces GET-only SigV4 URLs (<= ${Number(sg.presign_max_expires_s || 900)} s). Packs close automatically at ${threshold} verified seeders. No R2 URLs or peer IPs appear here.`
        : 'R2 credentials are not configured or R2 Seed-Gate is in sunset mode. Clients pull seamlessly from Tier 1 Iroh Swarm and Tier 3 archive.org.';
    }

    if (!tbody) return;
    if (packs.length === 0) {
      tbody.innerHTML = '<tr><td colspan="6" class="table-empty">No .zim packs indexed in the Seed-Gate manifest yet.</td></tr>';
      return;
    }

    tbody.innerHTML = packs.map((p) => {
      const verified = Math.max(0, Number(p.verified_seeders_count || 0));
      const pct = Math.min(100, (verified / threshold) * 100);
      const healthy = Boolean(p.swarm_healthy) || verified >= threshold;
      const barCls = healthy ? 'is-sage' : pct >= 60 ? 'is-warn' : 'is-blaze';
      const gatePill = healthy
        ? '<span class="status-pill is-sage">Swarm Healthy</span>'
        : '<span class="status-pill is-blaze">Bootstrapping</span>';
      const archivePill = p.archive_org_available
        ? '<span class="status-pill is-sage">Available</span>'
        : '<span class="status-pill is-neutral">Pending</span>';
      const rootShort = truncateHash(p.blake3_root, 10, 6);
      const activeLeases = Number(p.r2_leases_active || 0);

      return `
        <tr data-sg-pack="${escapeHtml(p.filename)}">
          <td>
            <strong>${escapeHtml(p.filename)}</strong>
            <span class="cell-sub mono" title="${escapeHtml(p.blake3_root || '')}">${escapeHtml(rootShort)}</span>
          </td>
          <td class="num">${escapeHtml(formatBytes(p.size_bytes))}</td>
          <td>
            <div class="sg-progress-cell">
              <div class="sg-progress-meta mono">
                <span>${verified} / ${threshold}</span>
                <span>${pct.toFixed(0)}%</span>
              </div>
              <div class="sg-progress-track" role="progressbar" aria-valuenow="${verified}" aria-valuemin="0" aria-valuemax="${threshold}" aria-label="Verified seeders for ${escapeHtml(p.filename)}">
                <div class="sg-progress-fill ${barCls}" style="width: ${pct.toFixed(1)}%"></div>
              </div>
            </div>
          </td>
          <td>${gatePill}</td>
          <td class="num">
            <span class="mono">${activeLeases} active</span>
            <span class="cell-sub mono">${escapeHtml(formatBytes(p.r2_bytes_leased_30d))} / 30d</span>
          </td>
          <td>${archivePill}</td>
        </tr>
      `;
    }).join('');
  }

  // ---------- Refresh Loop ----------

  function mergeRefreshOpts(base, incoming) {
    return {
      forceForms: Boolean(base?.forceForms || incoming?.forceForms),
      refreshInventory: Boolean(base?.refreshInventory || incoming?.refreshInventory),
      afterMutation: Boolean(base?.afterMutation || incoming?.afterMutation),
    };
  }

  async function runSingleRefreshCycle({ forceForms = false, refreshInventory = false } = {}) {
    const startEpoch = state.mutationEpoch;
    const invPath = refreshInventory ? '/inventory?refresh=1' : '/inventory';
    const [healthRes, summaryRes, statsRes, configRes, invRes, peersRes, transfersRes, storageCfgRes, tsRes, lbRes] = await Promise.allSettled([
      apiFetch('/health'),
      apiFetch('/summary'),
      apiFetch('/stats'),
      apiFetch('/config'),
      apiFetch(invPath),
      apiFetch('/peers'),
      apiFetch('/transfers'),
      apiFetch('/storage/config'),
      apiFetch(`/timeseries?window=${encodeURIComponent(state.tsWindow)}&limit=60`),
      leaderboardApiFetch('/status'),
    ]);

    const nextHealth = healthRes.status === 'fulfilled' ? healthRes.value : state.health;
    const supportsSeedGateAndMetrics = Boolean(
      nextHealth && (
        nextHealth.service === 'nosignalmesh-node' ||
        nextHealth.seed_gate_supported === true ||
        (
          nextHealth.service !== 'openmapzim-node' &&
          nextHealth.service !== 'terrazim-slicer' &&
          Boolean(nextHealth.endpoint_id)
        )
      )
    );
    const [sgRes, metricsRes] = supportsSeedGateAndMetrics
      ? await Promise.allSettled([fetchSeedGateStatus(), probeMetricsEndpoint()])
      : [
          { status: 'rejected', reason: new Error('standby') },
          { status: 'rejected', reason: new Error('standby') },
        ];

    if (startEpoch !== state.mutationEpoch) {
      return { committed: false, startEpoch };
    }

    const failures = [];
    if (healthRes.status === 'fulfilled') state.health = healthRes.value;
    else failures.push(`health: ${healthRes.reason?.message || 'failed'}`);

    if (summaryRes.status === 'fulfilled') state.summary = summaryRes.value;
    else failures.push(`summary: ${summaryRes.reason?.message || 'failed'}`);

    if (statsRes.status === 'fulfilled') state.stats = statsRes.value;
    if (configRes.status === 'fulfilled') state.config = configRes.value;
    if (invRes.status === 'fulfilled') state.inventory = invRes.value;
    if (peersRes.status === 'fulfilled') state.peers = peersRes.value;
    if (transfersRes.status === 'fulfilled') state.transfers = transfersRes.value;
    if (storageCfgRes.status === 'fulfilled') state.storageConfig = storageCfgRes.value;
    if (tsRes.status === 'fulfilled') state.timeseries = tsRes.value;
    if (lbRes.status === 'fulfilled' && lbRes.value) {
      state.leaderboard = lbRes.value;
    } else if (state.summary?.leaderboard) {
      state.leaderboard = state.summary.leaderboard;
    }

    if (sgRes.status === 'fulfilled') {
      state.seedGate = sgRes.value;
      state.seedGateError = null;
    } else {
      state.seedGateError = sgRes.reason?.message || 'unavailable';
    }

    if (metricsRes.status === 'fulfilled' && metricsRes.value?.ok) {
      state.metricsStatus = metricsRes.value.hasSeedMetrics ? 'ok-sg' : 'ok';
    } else {
      state.metricsStatus = 'unavailable';
    }

    if (failures.length > 0 && (!state.health && !state.summary)) {
      extractErrorBanner(`Mesh API unreachable (${failures.join('; ')}).`);
    } else if (state.health && state.health.status === 'degraded') {
      extractErrorBanner('Upstream nosignalmesh-node is unreachable from nosignalmaps-slicer (status: degraded).');
    } else if (failures.length > 0) {
      extractErrorBanner(`Partial telemetry warning: ${failures.join('; ')}`);
    } else {
      extractErrorBanner(null);
    }

    renderStatusStrip();
    renderTelemetry();
    renderSwarmTelemetry();
    renderSeedGate();
    renderGauges();
    populateForms(forceForms);
    renderInventory();
    renderPeers();
    renderTransfers();
    renderBasicSetup();
    renderBasicOverview();
    renderLeaderboard();
    state.lastCommittedEpoch = startEpoch;
    return { committed: true, startEpoch };
  }

  async function refreshAll(opts = {}) {
    let pendingOpts = {
      forceForms: Boolean(opts.forceForms),
      refreshInventory: Boolean(opts.refreshInventory),
      afterMutation: Boolean(opts.afterMutation),
    };
    const isPriority = pendingOpts.afterMutation || pendingOpts.refreshInventory || pendingOpts.forceForms;
    const targetEpoch = state.mutationEpoch;

    while (true) {
      if (state.activeRefreshPromise !== null) {
        if (!isPriority) {
          return state.activeRefreshPromise;
        }
        state.queuedRefreshOpts = mergeRefreshOpts(state.queuedRefreshOpts, pendingOpts);
        await state.activeRefreshPromise;
        if (state.lastCommittedEpoch >= targetEpoch && state.queuedRefreshOpts === null) {
          return;
        }
        pendingOpts = state.queuedRefreshOpts || { ...pendingOpts, afterMutation: true };
        state.queuedRefreshOpts = null;
        continue;
      }

      state.isRefreshing = true;
      const refreshBtn = $('refresh-now-btn');
      if (refreshBtn) {
        refreshBtn.classList.add('is-loading');
        refreshBtn.disabled = true;
      }

      const runPromise = (async () => {
        let cycleOpts = pendingOpts;
        try {
          while (true) {
            const result = await runSingleRefreshCycle(cycleOpts);
            if (!result.committed) {
              const merged = mergeRefreshOpts(cycleOpts, state.queuedRefreshOpts);
              merged.afterMutation = true;
              state.queuedRefreshOpts = null;
              cycleOpts = merged;
              continue;
            }
            if (state.queuedRefreshOpts !== null) {
              cycleOpts = state.queuedRefreshOpts;
              state.queuedRefreshOpts = null;
              continue;
            }
            break;
          }
        } finally {
          state.activeRefreshPromise = null;
          state.isRefreshing = false;
          if (refreshBtn) {
            refreshBtn.classList.remove('is-loading');
            refreshBtn.disabled = false;
          }
        }
      })();

      state.activeRefreshPromise = runPromise;
      await runPromise;
      if (!isPriority || (state.lastCommittedEpoch >= targetEpoch && state.queuedRefreshOpts === null)) {
        return;
      }
      pendingOpts = state.queuedRefreshOpts || { ...pendingOpts, afterMutation: true };
      state.queuedRefreshOpts = null;
    }
  }

  function startAutoRefresh() {
    stopAutoRefresh();
    if (isProtectedAccessBlocked()) return;
    const toggle = $('auto-refresh-toggle');
    if (toggle && toggle.checked) {
      state.refreshTimer = window.setInterval(() => {
        if (isProtectedAccessBlocked()) {
          stopAutoRefresh();
          return;
        }
        refreshAll({ forceForms: false });
      }, 5000);
    }
  }

  function stopAutoRefresh() {
    if (state.refreshTimer !== null) {
      window.clearInterval(state.refreshTimer);
      state.refreshTimer = null;
    }
  }

  // ---------- Form Submissions & Actions ----------

  function bindWorkbenchTabs() {
    const tabs = Array.from(document.querySelectorAll('[data-tab-filter]'));
    const panels = Array.from(document.querySelectorAll('[data-panel]'));
    tabs.forEach((tab) => {
      tab.addEventListener('click', () => {
        const filter = tab.getAttribute('data-tab-filter') || 'all';
        state.activeTab = filter;
        tabs.forEach((t) => t.setAttribute('aria-selected', t === tab ? 'true' : 'false'));
        panels.forEach((p) => {
          const panelName = p.getAttribute('data-panel');
          p.hidden = filter !== 'all' && panelName !== filter;
        });
      });
    });
  }

  function parseNumberInput(inputEl, fieldLabel) {
    const raw = (inputEl?.value ?? '').trim();
    if (raw === '') {
      throw new Error(`${fieldLabel} is required.`);
    }
    const num = Number(raw);
    if (!Number.isFinite(num)) {
      throw new Error(`${fieldLabel} must be a valid finite number.`);
    }
    return num;
  }

  function bindForms() {
    // Track dirty state
    const attachDirty = (formId, panelKey) => {
      const form = $(formId);
      if (!form) return;
      form.addEventListener('input', () => state.dirtyPanels.add(panelKey));
      form.addEventListener('change', () => state.dirtyPanels.add(panelKey));
    };
    attachDirty('rate-limits-form', 'rate-limits');
    attachDirty('quotas-form', 'quotas');
    attachDirty('policy-form', 'policy');
    attachDirty('schedules-form', 'schedules');
    attachDirty('storage-config-form', 'storage');

    $('relay_mode')?.addEventListener('change', syncProbeLockUI);
    $('network_mode')?.addEventListener('change', syncProbeLockUI);
    $('bwprobe_enabled')?.addEventListener('change', syncProbeLockUI);

    // 1. Rate limits form
    $('rate-limits-form')?.addEventListener('submit', async (e) => {
      e.preventDefault();
      const fb = $('rate-limits-feedback');
      const btn = $('save-rate-limits-btn');
      clearFeedback(fb);
      try {
        const payload = {
          global_upload_kib_s: parseNumberInput($('global_upload_kib_s'), 'Global Upload Cap'),
          global_download_kib_s: parseNumberInput($('global_download_kib_s'), 'Global Download Cap'),
          per_peer_upload_kib_s: parseNumberInput($('per_peer_upload_kib_s'), 'Per-Peer Upload Cap'),
          per_peer_download_kib_s: parseNumberInput($('per_peer_download_kib_s'), 'Per-Peer Download Cap'),
          ledbat_enabled: Boolean($('ledbat_enabled').checked),
          target_rtt_ms: parseNumberInput($('target_rtt_ms'), 'LEDBAT Target RTT'),
          backoff_factor: parseNumberInput($('backoff_factor'), 'AIMD Backoff Factor'),
        };
        if (btn) btn.disabled = true;
        const res = await apiFetch('/config/rate-limits', {
          method: 'PUT',
          body: JSON.stringify(payload),
        });
        state.mutationEpoch += 1;
        state.dirtyPanels.delete('rate-limits');
        if (!state.config) state.config = {};
        if (res?.rate_limits) state.config.rate_limits = res.rate_limits;
        if (res?.effective_policy) state.config.effective_policy = res.effective_policy;
        await refreshAll({ forceForms: false, afterMutation: true });
        showFeedback(fb, 'Rate limits and LEDBAT settings saved.', false);
      } catch (err) {
        showFeedback(fb, err.message || 'Failed to update rate limits.', true);
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    // 2. Quotas form
    $('quotas-form')?.addEventListener('submit', async (e) => {
      e.preventDefault();
      const fb = $('quotas-feedback');
      const btn = $('save-quotas-btn');
      clearFeedback(fb);
      try {
        const payload = {
          daily_upload_limit_mib: parseNumberInput($('daily_upload_limit_mib'), 'Daily Upload Limit'),
          daily_download_limit_mib: parseNumberInput($('daily_download_limit_mib'), 'Daily Download Limit'),
          monthly_upload_limit_gib: parseNumberInput($('monthly_upload_limit_gib'), 'Monthly Upload Limit'),
          monthly_download_limit_gib: parseNumberInput($('monthly_download_limit_gib'), 'Monthly Download Limit'),
          reset_daily_counters: Boolean($('reset_daily_counters').checked),
          reset_monthly_counters: Boolean($('reset_monthly_counters').checked),
        };
        if (btn) btn.disabled = true;
        const res = await apiFetch('/config/quotas', {
          method: 'PUT',
          body: JSON.stringify(payload),
        });
        state.mutationEpoch += 1;
        state.dirtyPanels.delete('quotas');
        if (!state.config) state.config = {};
        if (res?.quotas) state.config.quotas = res.quotas;
        if (res?.effective_policy) state.config.effective_policy = res.effective_policy;
        $('reset_daily_counters').checked = false;
        $('reset_monthly_counters').checked = false;
        await refreshAll({ forceForms: false, afterMutation: true });
        showFeedback(fb, 'Rolling WAN quotas saved.', false);
      } catch (err) {
        showFeedback(fb, err.message || 'Failed to update quotas.', true);
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    // 3. Policy form + Probe trigger
    $('policy-form')?.addEventListener('submit', async (e) => {
      e.preventDefault();
      const fb = $('policy-feedback');
      const btn = $('save-policy-btn');
      clearFeedback(fb);
      try {
        const payload = {
          relay_mode: $('relay_mode').value,
          network_mode: $('network_mode').value,
          lan_mdns_exempt: Boolean($('lan_mdns_exempt').checked),
          bwprobe_enabled: Boolean($('bwprobe_enabled').checked),
        };
        if (btn) btn.disabled = true;
        const res = await apiFetch('/config/policy', {
          method: 'PUT',
          body: JSON.stringify(payload),
        });
        state.mutationEpoch += 1;
        state.dirtyPanels.delete('policy');
        if (!state.config) state.config = {};
        if (res?.policy) state.config.policy = res.policy;
        if (res?.effective_policy) state.config.effective_policy = res.effective_policy;
        await refreshAll({ forceForms: false, afterMutation: true });
        showFeedback(fb, `Transport policy updated (${res?.policy?.network_mode || payload.network_mode}, relay ${res?.policy?.relay_mode || payload.relay_mode}).`, false);
      } catch (err) {
        showFeedback(fb, err.message || 'Failed to update policy.', true);
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    $('run-bwprobe-btn')?.addEventListener('click', async () => {
      const fb = $('policy-feedback');
      const btn = $('run-bwprobe-btn');
      clearFeedback(fb);
      if (btn) btn.disabled = true;
      try {
        const res = await apiFetch('/bwprobe/run', {
          method: 'POST',
          body: JSON.stringify({}),
        });
        state.mutationEpoch += 1;
        const probe = res?.probe || res?.bwprobe?.last_probe || res?.last_probe || res || {};
        await refreshAll({ forceForms: false, afterMutation: true });
        showFeedback(
          fb,
          `Bandwidth probe completed: ${Number(probe.upload_kib_s || 0).toFixed(1)} KiB/s ↑ · ${Number(probe.download_kib_s || 0).toFixed(1)} KiB/s ↓ (${Number(probe.duration_s || 0).toFixed(2)}s).`,
          false
        );
      } catch (err) {
        showFeedback(fb, err.message || 'Bandwidth probe rejected.', true);
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    // 4. Schedules form
    $('add-schedule-window-btn')?.addEventListener('click', () => {
      const list = $('schedule-windows-list');
      if (!list) return;
      const idx = list.querySelectorAll('.window-row').length + 1;
      list.appendChild(createWindowRow({
        id: `window_${idx}`,
        label: `Window ${idx}`,
        mode: 'off_peak',
        start_hhmm: '22:00',
        end_hhmm: '06:00',
        days: [...DAYS],
        upload_kib_s: 0,
        download_kib_s: 0,
      }));
      state.dirtyPanels.add('schedules');
      renderScheduleEmptyState();
    });

    $('schedules-form')?.addEventListener('submit', async (e) => {
      e.preventDefault();
      const fb = $('schedules-feedback');
      const btn = $('save-schedules-btn');
      clearFeedback(fb);
      try {
        const list = $('schedule-windows-list');
        const rows = Array.from(list ? list.querySelectorAll('.window-row') : []);
        const windows = rows.map((row, idx) => {
          const id = (row.querySelector('[data-win-field="id"]')?.value || '').trim();
          const label = (row.querySelector('[data-win-field="label"]')?.value || '').trim();
          const mode = row.querySelector('[data-win-field="mode"]')?.value || 'off_peak';
          const start_hhmm = (row.querySelector('[data-win-field="start_hhmm"]')?.value || '').trim();
          const end_hhmm = (row.querySelector('[data-win-field="end_hhmm"]')?.value || '').trim();
          const upload_kib_s = parseNumberInput(row.querySelector('[data-win-field="upload_kib_s"]'), `Window ${idx + 1} Upload`);
          const download_kib_s = parseNumberInput(row.querySelector('[data-win-field="download_kib_s"]'), `Window ${idx + 1} Download`);
          const days = Array.from(row.querySelectorAll('[data-win-day]:checked')).map((cb) => cb.getAttribute('data-win-day'));
          return { id, label, mode, start_hhmm, end_hhmm, days, upload_kib_s, download_kib_s };
        });

        const payload = {
          enabled: Boolean($('schedules_enabled').checked),
          timezone: ($('schedules_timezone').value || '').trim() || 'UTC',
          windows,
        };
        if (btn) btn.disabled = true;
        const res = await apiFetch('/config/schedules', {
          method: 'PUT',
          body: JSON.stringify(payload),
        });
        state.mutationEpoch += 1;
        state.dirtyPanels.delete('schedules');
        if (!state.config) state.config = {};
        if (res?.schedules) state.config.schedules = res.schedules;
        if (res?.effective_policy) state.config.effective_policy = res.effective_policy;
        await refreshAll({ forceForms: false, afterMutation: true });
        showFeedback(fb, `Saved ${windows.length} schedule window(s) in ${payload.timezone}.`, false);
      } catch (err) {
        showFeedback(fb, err.message || 'Failed to save schedules.', true);
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    // 5. Storage Location & Mounted Shares form
    $('storage-config-form')?.addEventListener('submit', async (e) => {
      e.preventDefault();
      const fb = $('storage-config-feedback');
      const btn = $('save-storage-config-btn');
      clearFeedback(fb);
      try {
        const downloads_dir = ($('storage_downloads_dir')?.value || '').trim();
        const extraRaw = ($('storage_extra_dirs')?.value || '');
        const extra_scan_dirs = extraRaw.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
        const max_storage_mib = Math.max(0, Math.round(parseNumberInput($('storage_max_mib'), 'Storage Budget Cap')));
        const create_if_missing = Boolean($('storage_create_if_missing')?.checked);
        const payload = { extra_scan_dirs, max_storage_mib, create_if_missing };
        if (downloads_dir) payload.downloads_dir = downloads_dir;
        if (btn) btn.disabled = true;
        const res = await apiFetch('/storage/config', {
          method: 'PUT',
          body: JSON.stringify(payload),
        });
        state.mutationEpoch += 1;
        state.dirtyPanels.delete('storage');
        state.storageConfig = res;
        await refreshAll({ forceForms: false, refreshInventory: true, afterMutation: true });
        showFeedback(fb, `Saved storage config (${(res?.shares || []).length} configured path(s)).`, false);
      } catch (err) {
        showFeedback(fb, err.message || 'Failed to update storage config.', true);
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    // Inline metadata save inside Inspect drawer
    $('inventory-tbody')?.addEventListener('submit', async (e) => {
      const form = e.target;
      if (!(form instanceof HTMLFormElement) || !form.hasAttribute('data-meta-form')) return;
      e.preventDefault();
      const fname = form.getAttribute('data-meta-form') || '';
      if (!fname) return;
      const statusEl = form.querySelector('[data-meta-status]');
      const fd = new FormData(form);
      const tags = String(fd.get('tags') || '').split(',').map((s) => s.trim()).filter(Boolean).slice(0, 12);
      const payload = {
        title: String(fd.get('title') || '').trim() || undefined,
        description: String(fd.get('description') || '').trim() || undefined,
        category: String(fd.get('category') || '').trim() || undefined,
        tags,
        author: String(fd.get('author') || '').trim() || undefined,
        license: String(fd.get('license') || '').trim() || undefined,
        visibility: fd.get('visibility') === 'catalog' ? 'catalog' : 'link_only',
      };
      if (statusEl) statusEl.textContent = 'Saving…';
      try {
        await apiFetch(`/files/${encodeURIComponent(fname)}/metadata`, {
          method: 'PUT',
          body: JSON.stringify(payload),
        });
        const info = await apiFetch(`/files/${encodeURIComponent(fname)}/inspect`).catch(() => null);
        if (info) state.inspectedFiles.set(fname, info);
        if (statusEl) statusEl.textContent = 'Saved.';
        state.mutationEpoch += 1;
        await refreshAll({ forceForms: false, refreshInventory: true, afterMutation: true });
      } catch (err) {
        if (statusEl) statusEl.textContent = err?.payload?.error || err?.message || 'Save failed';
      }
    });
  }

  function renderUploadQueue() {
    const el = $('upload-queue');
    if (!el) return;
    if (state.uploadQueue.length === 0) {
      el.hidden = true;
      el.innerHTML = '';
      return;
    }
    el.hidden = false;
    el.innerHTML = state.uploadQueue.map((item) => {
      const pillCls = item.status === 'done' ? 'is-sage' : item.status === 'error' ? 'is-locked' : 'is-neutral';
      return `
        <div class="upload-row">
          <span class="upload-row-name" title="${escapeHtml(item.name)}">${escapeHtml(item.name)}</span>
          <div class="upload-progress-track">
            <div class="upload-progress-fill ${item.status === 'error' ? 'is-err' : ''}" style="width: ${Math.max(0, Math.min(100, item.pct))}%"></div>
          </div>
          <span class="status-pill ${pillCls}">${escapeHtml(item.label)}</span>
        </div>
      `;
    }).join('');
  }

  function uploadSingleFile(file, overwrite) {
    return new Promise((resolve) => {
      const entry = { name: file.name, pct: 0, status: 'uploading', label: '0%' };
      state.uploadQueue.unshift(entry);
      if (state.uploadQueue.length > 8) state.uploadQueue.pop();
      renderUploadQueue();

      const xhr = new XMLHttpRequest();
      const qs = overwrite ? '?overwrite=1' : '';
      xhr.open('POST', `${API_BASE}/files/upload${qs}`);
      xhr.withCredentials = true;
      xhr.setRequestHeader('X-Filename', file.name);
      xhr.upload.onprogress = (ev) => {
        if (ev.lengthComputable && ev.total > 0) {
          const pct = Math.round((ev.loaded / ev.total) * 100);
          entry.pct = pct;
          entry.label = `${pct}%`;
          renderUploadQueue();
        }
      };
      xhr.onload = () => {
        let data = null;
        try { data = JSON.parse(xhr.responseText || '{}'); } catch { data = null; }
        if (xhr.status >= 200 && xhr.status < 300) {
          entry.pct = 100;
          entry.status = 'done';
          entry.label = 'Indexed';
          renderUploadQueue();
          resolve(true);
        } else {
          if (xhr.status === 401 && data?.code === 'AUTH_REQUIRED') {
            handleAuthError({ status: 401, payload: data });
          } else if (xhr.status === 403 && data?.code === 'PASSWORD_CHANGE_REQUIRED') {
            handleAuthError({ status: 403, payload: data });
          }
          entry.pct = 100;
          entry.status = 'error';
          entry.label = data?.code === 'FILE_EXISTS' ? 'Exists' : `HTTP ${xhr.status}`;
          renderUploadQueue();
          resolve(false);
        }
      };
      xhr.onerror = () => {
        entry.pct = 100;
        entry.status = 'error';
        entry.label = 'Network Err';
        renderUploadQueue();
        resolve(false);
      };
      xhr.send(file);
    });
  }

  async function handlePackFiles(fileList) {
    const files = Array.from(fileList || []);
    if (files.length === 0) return;
    const overwrite = Boolean($('upload-overwrite-toggle')?.checked);
    const metaPayload = {
      title: ($('upload-meta-title')?.value || '').trim() || undefined,
      description: ($('upload-meta-description')?.value || '').trim() || undefined,
      category: ($('upload-meta-category')?.value || '').trim() || undefined,
      tags: ($('upload-meta-tags')?.value || '').split(',').map((s) => s.trim()).filter(Boolean).slice(0, 12),
      author: ($('upload-meta-author')?.value || '').trim() || undefined,
      license: ($('upload-meta-license')?.value || '').trim() || undefined,
      visibility: $('upload-meta-visibility')?.value === 'catalog' ? 'catalog' : 'link_only',
    };
    const hasMeta = Boolean(
      metaPayload.title || metaPayload.description || metaPayload.category
      || metaPayload.tags.length > 0 || metaPayload.author || metaPayload.license
      || metaPayload.visibility !== 'link_only'
    );
    let okCount = 0;
    for (const f of files) {
      const ok = await uploadSingleFile(f, overwrite);
      if (ok) {
        okCount += 1;
        if (hasMeta) {
          try {
            await apiFetch(`/files/${encodeURIComponent(f.name)}/metadata`, {
              method: 'PUT',
              body: JSON.stringify(metaPayload),
            });
          } catch {
            // non-fatal metadata write error
          }
        }
      }
    }
    if (okCount > 0) {
      state.mutationEpoch += 1;
      await refreshAll({ forceForms: false, refreshInventory: true, afterMutation: true });
    }
  }

  function bindPackFileTool() {
    // Throughput chart range tabs
    document.querySelectorAll('[data-ts-window]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const win = btn.getAttribute('data-ts-window') || '1m';
        state.tsWindow = win;
        document.querySelectorAll('[data-ts-window]').forEach((b) => {
          b.setAttribute('aria-selected', b === btn ? 'true' : 'false');
        });
        try {
          state.timeseries = await apiFetch(`/timeseries?window=${encodeURIComponent(win)}&limit=60`);
        } catch {
          state.timeseries = null;
        }
        renderThroughputChart();
      });
    });

    // Pack tool mode tabs
    const pTabs = Array.from(document.querySelectorAll('[data-pack-tab]'));
    const pPanels = Array.from(document.querySelectorAll('[data-pack-panel]'));
    pTabs.forEach((tab) => {
      tab.addEventListener('click', () => {
        const key = tab.getAttribute('data-pack-tab') || 'upload';
        pTabs.forEach((t) => t.setAttribute('aria-selected', t === tab ? 'true' : 'false'));
        pPanels.forEach((p) => {
          p.hidden = p.getAttribute('data-pack-panel') !== key;
        });
      });
    });

    // Dropzone & file input
    const dz = $('file-dropzone');
    const input = $('pack-file-input');
    const browseBtn = $('browse-pack-files-btn');
    browseBtn?.addEventListener('click', (e) => {
      e.stopPropagation();
      input?.click();
    });
    dz?.addEventListener('click', () => input?.click());
    dz?.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        input?.click();
      }
    });
    input?.addEventListener('change', () => {
      handlePackFiles(input.files);
      input.value = '';
    });
    dz?.addEventListener('dragover', (e) => {
      e.preventDefault();
      dz.classList.add('is-dragover');
    });
    dz?.addEventListener('dragleave', () => dz.classList.remove('is-dragover'));
    dz?.addEventListener('drop', (e) => {
      e.preventDefault();
      dz.classList.remove('is-dragover');
      handlePackFiles(e.dataTransfer?.files);
    });

    // Ticket / Catalog pull
    $('start-ticket-pull-btn')?.addEventListener('click', async () => {
      const fb = $('ticket-pull-feedback');
      const btn = $('start-ticket-pull-btn');
      clearFeedback(fb);
      const raw = ($('ticket-pull-input')?.value || '').trim();
      const filename = ($('ticket-pull-filename')?.value || '').trim();
      if (!raw) {
        showFeedback(fb, 'Paste a nosignalmesh:// ticket URI or signed catalog JSON.', true);
        return;
      }
      let payload = {};
      if (raw.startsWith('{')) {
        try {
          payload.catalog = JSON.parse(raw);
        } catch {
          showFeedback(fb, 'Catalog JSON could not be parsed.', true);
          return;
        }
      } else {
        payload.ticket = raw;
      }
      if (filename) payload.filename = filename;
      if (btn) btn.disabled = true;
      try {
        const res = await apiFetch('/bootstrap/import', {
          method: 'POST',
          body: JSON.stringify(payload),
        });
        state.mutationEpoch += 1;
        await refreshAll({ forceForms: false, afterMutation: true });
        showFeedback(fb, `Mesh pull accepted (${res?.status || 'queued'}). Check Peers & Swarm for live progress.`, false);
      } catch (err) {
        showFeedback(fb, err.message || 'Failed to start mesh pull.', true);
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    // Scan mounted shares button
    $('scan-import-dir-btn')?.addEventListener('click', async () => {
      const fb = $('scan-shares-feedback');
      const btn = $('scan-import-dir-btn');
      clearFeedback(fb);
      if (btn) btn.disabled = true;
      try {
        const res = await apiFetch('/blobs/import-dir', { method: 'POST' });
        state.mutationEpoch += 1;
        await refreshAll({ forceForms: false, refreshInventory: true, afterMutation: true });
        const count = res?.imported_count ?? res?.inventory_count ?? 0;
        showFeedback(fb, `Scan complete (${count} archive(s) indexed).`, false);
      } catch (err) {
        showFeedback(fb, err.message || 'Directory scan failed.', true);
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    // Inventory search & category pills
    $('inventory-search')?.addEventListener('input', (e) => {
      state.invSearch = e.target.value || '';
      renderInventory();
    });
    document.querySelectorAll('[data-cat-filter]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.invCategory = btn.getAttribute('data-cat-filter') || 'all';
        document.querySelectorAll('[data-cat-filter]').forEach((b) => {
          b.setAttribute('aria-selected', b === btn ? 'true' : 'false');
        });
        renderInventory();
      });
    });
  }

  function bindAuthAndQrModals() {
    // Auth login submit
    $('auth-login-form')?.addEventListener('submit', async (e) => {
      e.preventDefault();
      setAuthError('auth-login-error', '');
      const username = ($('auth-username')?.value || '').trim();
      const password = $('auth-password')?.value || '';
      const submitBtn = $('auth-login-submit');
      if (!username || !password) {
        setAuthError('auth-login-error', 'Enter both username and password.');
        return;
      }
      if (submitBtn) submitBtn.disabled = true;
      try {
        const res = await apiFetch('/auth/login', {
          method: 'POST',
          body: JSON.stringify({ username, password }),
        });
        authState.auth_enabled = true;
        authState.authenticated = true;
        authState.username = res?.username || username;
        authState.must_change_password = Boolean(res?.must_change_password);
        const pwInput = $('auth-password');
        if (pwInput) pwInput.value = '';
        updateAuthControlsUI();
        if (authState.must_change_password) {
          openAuthModal('change-password', { mandatory: true });
        } else {
          closeAuthModal();
          refreshAll({ forceForms: true }).then(() => startAutoRefresh());
        }
      } catch (err) {
        setAuthError('auth-login-error', err?.payload?.error || err?.message || 'Sign in failed.');
      } finally {
        if (submitBtn) submitBtn.disabled = false;
      }
    });

    // Live password requirements & match feedback
    ['auth-current-password', 'auth-new-password', 'auth-confirm-password'].forEach((id) => {
      $(id)?.addEventListener('input', () => {
        setAuthError('auth-change-error', '');
        updatePasswordValidationUI();
      });
    });

    // Auth password change submit
    $('auth-change-form')?.addEventListener('submit', async (e) => {
      e.preventDefault();
      setAuthError('auth-change-error', '');
      const current_password = $('auth-current-password')?.value || '';
      const new_password = $('auth-new-password')?.value || '';
      const confirm_password = $('auth-confirm-password')?.value || '';
      const submitBtn = $('auth-change-submit');

      if (!current_password) {
        setAuthError('auth-change-error', 'Enter your current password.');
        return;
      }
      if (new_password.length < 12) {
        setAuthError('auth-change-error', 'New password must be at least 12 characters.');
        return;
      }
      if (new_password !== confirm_password) {
        setAuthError('auth-change-error', 'New password and confirmation do not match.');
        return;
      }
      if (new_password === current_password) {
        setAuthError('auth-change-error', 'New password must differ from current password.');
        return;
      }

      const wasMandatory = authState.must_change_password;
      if (submitBtn) submitBtn.disabled = true;
      try {
        const res = await apiFetch('/auth/change-password', {
          method: 'POST',
          body: JSON.stringify({ current_password, new_password }),
        });
        authState.authenticated = true;
        authState.must_change_password = false;
        authState.username = res?.username || authState.username;
        ['auth-current-password', 'auth-new-password', 'auth-confirm-password'].forEach((id) => {
          const el = $(id);
          if (el) el.value = '';
        });
        updatePasswordValidationUI();
        updateAuthControlsUI();
        closeAuthModal();
        if (wasMandatory) {
          refreshAll({ forceForms: true }).then(() => startAutoRefresh());
        }
      } catch (err) {
        setAuthError('auth-change-error', err?.payload?.error || err?.message || 'Password update failed.');
      } finally {
        if (submitBtn) submitBtn.disabled = false;
      }
    });

    $('auth-change-cancel-btn')?.addEventListener('click', () => {
      if (authModalClosable) closeAuthModal();
    });

    $('open-change-password-btn')?.addEventListener('click', () => {
      if (!authState.auth_enabled || !authState.authenticated) return;
      openAuthModal('change-password', { mandatory: authState.must_change_password });
    });

    $('logout-btn')?.addEventListener('click', async () => {
      stopAutoRefresh();
      try {
        await apiFetch('/auth/logout', { method: 'POST' });
      } catch {
        // Proceed with client logout regardless of transient error
      }
      clearOperatorState();
      authState.auth_enabled = true;
      authState.authenticated = false;
      authState.must_change_password = false;
      updateAuthControlsUI();
      closeQrModal();
      openAuthModal('login');
    });

    $('auth-modal')?.addEventListener('click', (e) => {
      if (e.target === $('auth-modal') && authModalClosable) {
        closeAuthModal();
      }
    });

    // QR modal controls
    $('show-node-qr-btn')?.addEventListener('click', () => openNodeQrModal());
    $('qr-modal-close')?.addEventListener('click', () => closeQrModal());
    $('qr-modal')?.addEventListener('click', (e) => {
      if (e.target === $('qr-modal')) closeQrModal();
    });
    document.querySelectorAll('[data-qr-mode]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const mode = btn.getAttribute('data-qr-mode') || 'blob';
        if (state.qrModal.filename) {
          openFileQrModal(state.qrModal.filename, mode);
        }
      });
    });
    $('qr-copy-uri-btn')?.addEventListener('click', () => {
      copyText(state.qrModal.uri, $('qr-copy-uri-btn'));
    });
    $('qr-download-svg-btn')?.addEventListener('click', () => {
      if (!state.qrModal.svg) return;
      const baseName = state.qrModal.mode === 'node'
        ? sanitizeFilenameSlug(state.fullNodeId ? `node-${state.fullNodeId.slice(0, 12)}` : 'node')
        : sanitizeFilenameSlug(state.qrModal.filename);
      const dlName = `${baseName}-${state.qrModal.mode}-qr.svg`;
      const blob = new Blob([state.qrModal.svg], { type: 'image/svg+xml;charset=utf-8' });
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = dlName;
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    });

    $('qr-create-drop-btn')?.addEventListener('click', async () => {
      const fname = state.qrModal.filename;
      if (!fname) return;
      const btn = $('qr-create-drop-btn');
      const out = $('qr-drop-output');
      const linkEl = $('qr-drop-link');
      const hint = $('qr-drop-hint');
      const invMatch = (state.inventory?.archives || []).find((a) => a.filename === fname) || {};
      const low = fname.toLowerCase();
      const fmt = low.endsWith('.zim') ? 'zim' : low.endsWith('.mbtiles') ? 'mbtiles' : low.endsWith('.gpx') ? 'gpx' : low.endsWith('.kml') ? 'kml' : 'any';
      if (btn) btn.disabled = true;
      try {
        const res = await apiFetch('/manifests', {
          method: 'POST',
          body: JSON.stringify({
            schema: 'nosignalmaps.mission-manifest.v1',
            manifest_version: 1,
            mission_name: invMatch.title || fname,
            created_at: new Date().toISOString(),
            share_scope: 'manifest_only',
            aoi: { mode: 'full_pack' },
            packs: [{
              filename: fname,
              layer: invMatch.file_kind || 'other',
              format: fmt,
              blake3_root: invMatch.blake3_root || '',
              size_bytes: invMatch.size_bytes || 0,
            }],
          }),
        });
        const root = res?.manifest_root || res?.root || '';
        const rel = res?.drop_url || (root ? `/drop/${root}` : '');
        if (rel && linkEl && out) {
          const full = rel.startsWith('http') ? rel : `${window.location.origin}${rel.startsWith('/') ? rel : `/${rel}`}`;
          state.qrModal.dropUrl = full;
          linkEl.href = full;
          linkEl.textContent = full;
          out.hidden = false;
          if (hint) hint.textContent = `Captive /drop manifest published (${fmt}).`;
        }
      } catch (err) {
        if (hint) hint.textContent = err?.payload?.error || err?.message || 'Could not publish /drop manifest.';
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    $('qr-copy-drop-btn')?.addEventListener('click', () => {
      if (state.qrModal.dropUrl) copyText(state.qrModal.dropUrl, $('qr-copy-drop-btn'));
    });

    $('qr-copy-catalog-btn')?.addEventListener('click', () => {
      if (state.qrModal.catalogJson) copyText(state.qrModal.catalogJson, $('qr-copy-catalog-btn'));
    });

    document.addEventListener('keydown', (e) => {
      if (e.key !== 'Escape') return;
      const qrModal = $('qr-modal');
      if (qrModal && !qrModal.hidden) {
        closeQrModal();
        return;
      }
      const authModal = $('auth-modal');
      if (authModal && !authModal.hidden && authModalClosable) {
        closeAuthModal();
      }
    });

    // Inline metadata save inside Inspect drawer
    $('inventory-tbody')?.addEventListener('submit', async (e) => {
      const form = e.target;
      if (!(form instanceof HTMLFormElement) || !form.hasAttribute('data-meta-form')) return;
      e.preventDefault();
      const fname = form.getAttribute('data-meta-form') || '';
      if (!fname) return;
      const statusEl = form.querySelector('[data-meta-status]');
      const fd = new FormData(form);
      const tags = String(fd.get('tags') || '').split(',').map((s) => s.trim()).filter(Boolean).slice(0, 12);
      const payload = {
        title: String(fd.get('title') || '').trim() || undefined,
        description: String(fd.get('description') || '').trim() || undefined,
        category: String(fd.get('category') || '').trim() || undefined,
        tags,
        author: String(fd.get('author') || '').trim() || undefined,
        license: String(fd.get('license') || '').trim() || undefined,
        visibility: fd.get('visibility') === 'catalog' ? 'catalog' : 'link_only',
      };
      if (statusEl) statusEl.textContent = 'Saving…';
      try {
        await apiFetch(`/files/${encodeURIComponent(fname)}/metadata`, {
          method: 'PUT',
          body: JSON.stringify(payload),
        });
        const info = await apiFetch(`/files/${encodeURIComponent(fname)}/inspect`).catch(() => null);
        if (info) state.inspectedFiles.set(fname, info);
        if (statusEl) statusEl.textContent = 'Saved.';
        state.mutationEpoch += 1;
        await refreshAll({ forceForms: false, refreshInventory: true, afterMutation: true });
      } catch (err) {
        if (statusEl) statusEl.textContent = err?.payload?.error || err?.message || 'Save failed';
      }
    });
  }

  function bindGlobalActions() {
    $('copy-node-id-btn')?.addEventListener('click', () => {
      const fullId = $('status-node-id')?.dataset.fullId || '';
      copyText(fullId, $('copy-node-id-btn'));
    });

    $('refresh-now-btn')?.addEventListener('click', () => {
      if (isProtectedAccessBlocked()) return;
      refreshAll({ forceForms: false });
    });

    $('retry-connect-btn')?.addEventListener('click', () => {
      if (isProtectedAccessBlocked()) return;
      refreshAll({ forceForms: true });
    });

    $('auto-refresh-toggle')?.addEventListener('change', () => {
      startAutoRefresh();
    });

    $('refresh-inventory-btn')?.addEventListener('click', async () => {
      const btn = $('refresh-inventory-btn');
      if (btn) btn.disabled = true;
      try {
        await refreshAll({ forceForms: false, refreshInventory: true });
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    // Event delegation on inventory table (Verify Chunks & Copy)
    $('inventory-tbody')?.addEventListener('click', async (e) => {
      const target = e.target;
      if (!(target instanceof HTMLElement)) return;

      const qrBtn = target.closest('[data-qr-file]');
      if (qrBtn instanceof HTMLButtonElement) {
        const fname = qrBtn.getAttribute('data-qr-file') || '';
        openFileQrModal(fname, 'blob');
        return;
      }

      const copyBtn = target.closest('[data-copy-value]');
      if (copyBtn instanceof HTMLButtonElement) {
        const val = copyBtn.getAttribute('data-copy-value') || '';
        await copyText(val, copyBtn);
        return;
      }

      const inspectBtn = target.closest('[data-inspect-file]');
      if (inspectBtn instanceof HTMLButtonElement) {
        const fname = inspectBtn.getAttribute('data-inspect-file') || '';
        if (!fname) return;
        if (state.openInspectFile === fname) {
          state.openInspectFile = null;
          renderInventory();
          return;
        }
        state.openInspectFile = fname;
        try {
          const info = await apiFetch(`/files/${encodeURIComponent(fname)}/inspect`);
          state.inspectedFiles.set(fname, info);
        } catch {
          // Fallback to existing inventory entry if backend lacks /inspect
        }
        renderInventory();
        return;
      }

      const deleteBtn = target.closest('[data-delete-file]');
      if (deleteBtn instanceof HTMLButtonElement && !deleteBtn.disabled) {
        const fname = deleteBtn.getAttribute('data-delete-file') || '';
        if (!fname) return;
        if (state.armedDeleteFile !== fname) {
          if (state.armedDeleteTimer) window.clearTimeout(state.armedDeleteTimer);
          state.armedDeleteFile = fname;
          renderInventory();
          state.armedDeleteTimer = window.setTimeout(() => {
            if (state.armedDeleteFile === fname) {
              state.armedDeleteFile = null;
              renderInventory();
            }
          }, 5000);
          return;
        }
        if (state.armedDeleteTimer) window.clearTimeout(state.armedDeleteTimer);
        state.armedDeleteFile = null;
        deleteBtn.disabled = true;
        deleteBtn.textContent = 'Deleting…';
        try {
          await apiFetch(`/files/${encodeURIComponent(fname)}?delete_idx=1`, {
            method: 'DELETE',
            headers: { 'X-Confirm-Delete': 'true' },
          });
          if (state.openInspectFile === fname) state.openInspectFile = null;
          state.inspectedFiles.delete(fname);
          state.mutationEpoch += 1;
          await refreshAll({ forceForms: false, refreshInventory: true, afterMutation: true });
        } catch (err) {
          extractErrorBanner(`Delete failed for ${fname}: ${err.message || 'error'}`);
          renderInventory();
        }
        return;
      }

      const verifyBtn = target.closest('[data-verify-root]');
      if (verifyBtn instanceof HTMLButtonElement) {
        const root = verifyBtn.getAttribute('data-verify-root') || '';
        if (!root) return;
        verifyBtn.disabled = true;
        const oldText = verifyBtn.textContent;
        verifyBtn.textContent = 'Verifying…';
        try {
          const res = await apiFetch(`/blobs/${encodeURIComponent(root)}/verify`);
          state.mutationEpoch += 1;
          state.verifyResults.set(root, {
            ok: Boolean(res?.verified),
            message: `Verified ${res?.verified_chunks ?? 0}/${res?.chunk_count ?? 0} chunks (${res?.chunk_size_bytes ?? 1024} B)`,
          });
          await refreshAll({ forceForms: false, afterMutation: true });
        } catch (err) {
          state.verifyResults.set(root, {
            ok: false,
            message: err.message || 'Verification failed',
          });
          renderInventory();
        } finally {
          verifyBtn.disabled = false;
          verifyBtn.textContent = oldText;
        }
      }
    });

    // Inline metadata save inside Inspect drawer
    $('inventory-tbody')?.addEventListener('submit', async (e) => {
      const form = e.target;
      if (!(form instanceof HTMLFormElement) || !form.hasAttribute('data-meta-form')) return;
      e.preventDefault();
      const fname = form.getAttribute('data-meta-form') || '';
      if (!fname) return;
      const statusEl = form.querySelector('[data-meta-status]');
      const fd = new FormData(form);
      const tags = String(fd.get('tags') || '').split(',').map((s) => s.trim()).filter(Boolean).slice(0, 12);
      const payload = {
        title: String(fd.get('title') || '').trim() || undefined,
        description: String(fd.get('description') || '').trim() || undefined,
        category: String(fd.get('category') || '').trim() || undefined,
        tags,
        author: String(fd.get('author') || '').trim() || undefined,
        license: String(fd.get('license') || '').trim() || undefined,
        visibility: fd.get('visibility') === 'catalog' ? 'catalog' : 'link_only',
      };
      if (statusEl) statusEl.textContent = 'Saving…';
      try {
        await apiFetch(`/files/${encodeURIComponent(fname)}/metadata`, {
          method: 'PUT',
          body: JSON.stringify(payload),
        });
        const info = await apiFetch(`/files/${encodeURIComponent(fname)}/inspect`).catch(() => null);
        if (info) state.inspectedFiles.set(fname, info);
        if (statusEl) statusEl.textContent = 'Saved.';
        state.mutationEpoch += 1;
        await refreshAll({ forceForms: false, refreshInventory: true, afterMutation: true });
      } catch (err) {
        if (statusEl) statusEl.textContent = err?.payload?.error || err?.message || 'Save failed';
      }
    });
  }

  function bindConsoleNavHighlight() {
    const links = Array.from(document.querySelectorAll('.mesh-page .nav-links a[href^="#"]'));
    if (links.length === 0) return;

    const setActive = (hash) => {
      links.forEach((a) => {
        if (a.getAttribute('href') === hash) {
          a.setAttribute('aria-current', 'page');
        } else {
          a.removeAttribute('aria-current');
        }
      });
    };

    links.forEach((a) => {
      a.addEventListener('click', () => {
        const href = a.getAttribute('href');
        if (href) setActive(href);
      });
    });

    if (typeof IntersectionObserver !== 'function') return;
    const targets = links
      .map((a) => document.querySelector(a.getAttribute('href') || ''))
      .filter((el) => el instanceof HTMLElement);
    if (targets.length === 0) return;

    const observer = new IntersectionObserver(
      (entries) => {
        const visible = entries
          .filter((e) => e.isIntersecting)
          .sort((a, b) => b.intersectionRatio - a.intersectionRatio)[0];
        if (visible?.target?.id) {
          setActive(`#${visible.target.id}`);
        }
      },
      { rootMargin: '-20% 0px -65% 0px', threshold: [0.05, 0.25, 0.5] }
    );
    targets.forEach((el) => observer.observe(el));
  }

  function bindTooltips() {
    const tipEl = $('mesh-tooltip');
    if (!tipEl) return;

    let activeBtn = null;
    let pinnedBtn = null;

    const positionTooltip = (btn) => {
      const rect = btn.getBoundingClientRect();
      const pad = 12;
      tipEl.style.left = '0px';
      tipEl.style.top = '0px';
      const tipRect = tipEl.getBoundingClientRect();
      const vw = window.innerWidth;
      const vh = window.innerHeight;

      let left = rect.left + rect.width / 2 - tipRect.width / 2;
      left = Math.max(pad, Math.min(vw - tipRect.width - pad, left));

      let top = rect.top - tipRect.height - 8;
      if (top < pad) {
        top = Math.min(vh - tipRect.height - pad, rect.bottom + 8);
      }
      top = Math.max(pad, top);

      tipEl.style.left = `${Math.round(left)}px`;
      tipEl.style.top = `${Math.round(top)}px`;
    };

    const showTip = (btn, pin = false) => {
      const text = btn.getAttribute('data-tip') || '';
      if (!text) return;
      const rec = btn.getAttribute('data-tip-rec') || '';
      const why = btn.getAttribute('data-tip-why') || '';
      if (activeBtn && activeBtn !== btn) {
        activeBtn.removeAttribute('aria-describedby');
        activeBtn.setAttribute('aria-expanded', 'false');
      }
      activeBtn = btn;
      if (pin) pinnedBtn = btn;

      tipEl.textContent = '';
      const body = document.createElement('p');
      body.className = 'tip-body';
      body.textContent = text;
      tipEl.appendChild(body);

      if (rec || why) {
        const recBox = document.createElement('div');
        recBox.className = 'tip-rec';
        if (rec) {
          const recHead = document.createElement('div');
          recHead.className = 'tip-rec-head';
          const tag = document.createElement('span');
          tag.className = 'tip-rec-tag';
          tag.textContent = 'Recommended';
          const val = document.createElement('span');
          val.className = 'tip-rec-val';
          val.textContent = rec;
          recHead.appendChild(tag);
          recHead.appendChild(val);
          recBox.appendChild(recHead);
        }
        if (why) {
          const whyEl = document.createElement('p');
          whyEl.className = 'tip-why';
          whyEl.textContent = why;
          recBox.appendChild(whyEl);
        }
        tipEl.appendChild(recBox);
      }

      tipEl.hidden = false;
      btn.setAttribute('aria-describedby', 'mesh-tooltip');
      btn.setAttribute('aria-expanded', 'true');
      positionTooltip(btn);
    };

    const hideTip = (force = false) => {
      if (!force && pinnedBtn) return;
      if (activeBtn) {
        activeBtn.removeAttribute('aria-describedby');
        activeBtn.setAttribute('aria-expanded', 'false');
      }
      activeBtn = null;
      pinnedBtn = null;
      tipEl.hidden = true;
    };

    document.addEventListener('mouseover', (e) => {
      const btn = e.target instanceof Element ? e.target.closest('.tip-btn[data-tip]') : null;
      if (btn instanceof HTMLButtonElement) showTip(btn, false);
    });
    document.addEventListener('mouseout', (e) => {
      const btn = e.target instanceof Element ? e.target.closest('.tip-btn[data-tip]') : null;
      if (btn instanceof HTMLButtonElement && btn !== pinnedBtn) hideTip(false);
    });
    document.addEventListener('focusin', (e) => {
      const btn = e.target instanceof Element ? e.target.closest('.tip-btn[data-tip]') : null;
      if (btn instanceof HTMLButtonElement) showTip(btn, false);
    });
    document.addEventListener('focusout', (e) => {
      const btn = e.target instanceof Element ? e.target.closest('.tip-btn[data-tip]') : null;
      if (btn instanceof HTMLButtonElement && btn !== pinnedBtn) hideTip(false);
    });
    document.addEventListener('click', (e) => {
      const btn = e.target instanceof Element ? e.target.closest('.tip-btn[data-tip]') : null;
      if (btn instanceof HTMLButtonElement) {
        e.preventDefault();
        e.stopPropagation();
        if (pinnedBtn === btn) hideTip(true);
        else showTip(btn, true);
        return;
      }
      if (pinnedBtn) hideTip(true);
    });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && activeBtn) hideTip(true);
    });
    window.addEventListener('scroll', () => {
      if (activeBtn) hideTip(true);
    }, { passive: true });
    window.addEventListener('resize', () => {
      if (activeBtn) positionTooltip(activeBtn);
    });
  }

  // ---------- Garmin Watch (.kmz) Export ----------

  const GARMIN_AOI_PRESETS = {
    alpine: [-119.65, 37.72, -119.61, 37.75],
    basin: [-111.55, 39.48, -111.48, 39.53],
    coastal: [-122.42, 37.82, -122.36, 37.87],
  };

  function parseGarminBbox(raw) {
    const parts = String(raw || '').split(',').map((s) => Number(s.trim()));
    if (parts.length !== 4 || parts.some((n) => !Number.isFinite(n))) return null;
    const [w, s, e, n] = parts;
    if (w < -180 || e > 180 || s < -90 || n > 90 || w >= e || s >= n) return null;
    return [w, s, e, n];
  }

  function garminLonLatToTile(lon, lat, z) {
    const cLat = Math.max(-85.05112878, Math.min(85.05112878, lat));
    const n = 1 << z;
    const x = Math.max(0, Math.min(n - 1, Math.floor(((lon + 180) / 360) * n)));
    const r = (cLat * Math.PI) / 180;
    const y = Math.max(
      0,
      Math.min(n - 1, Math.floor(((1 - Math.log(Math.tan(r) + 1 / Math.cos(r)) / Math.PI) / 2) * n))
    );
    return { x, y };
  }

  function estimateGarminLocal(bbox, profile, mode, drawOrder) {
    const maxTiles = profile === 'handheld' ? 500 : 100;
    const avgBytes = mode === 'imagery' ? 145000 : mode === 'slope' ? 92000 : 88000;
    let effectiveZoom = 6;
    let tileCount = 1;
    for (let z = 14; z >= 6; z--) {
      const tl = garminLonLatToTile(bbox[0], bbox[3], z);
      const br = garminLonLatToTile(bbox[2], bbox[1], z);
      const cols = Math.max(1, Math.ceil((br.x - tl.x + 1) / 4));
      const rows = Math.max(1, Math.ceil((br.y - tl.y + 1) / 4));
      const count = cols * rows;
      if (count <= maxTiles || z === 6) {
        effectiveZoom = z;
        tileCount = count;
        break;
      }
    }
    return {
      profile,
      mode,
      draw_order: drawOrder,
      tile_count: tileCount,
      max_tiles: maxTiles,
      effective_zoom: effectiveZoom,
      estimated_bytes: 1024 + tileCount * avgBytes,
      fits_device: tileCount <= maxTiles,
      target_folder: 'GARMIN/CustomMaps/',
    };
  }

  function buildGarminPayload() {
    const preset = $('garmin-aoi-preset')?.value || 'alpine';
    const bbox = parseGarminBbox($('garmin-bbox')?.value);
    const profile = $('garmin-profile')?.value === 'handheld' ? 'handheld' : 'watch';
    const rawMode = $('garmin-mode')?.value || 'hillshade';
    const mode = (rawMode === 'slope' || rawMode === 'imagery') ? rawMode : 'hillshade';
    const rawOrder = Number($('garmin-draw-order')?.value ?? 50);
    const draw_order = Number.isFinite(rawOrder) ? Math.max(0, Math.min(100, Math.round(rawOrder))) : 50;
    return { bbox, profile, mode, draw_order, name: preset === 'custom' ? 'custom_aoi' : `${preset}_sector` };
  }

  async function missionApiFetch(path, options = {}) {
    const resp = await fetch(`/api/mission${path}`, {
      credentials: 'same-origin',
      ...options,
      headers: {
        ...(options.body ? { 'Content-Type': 'application/json' } : {}),
        ...(options.headers || {}),
      },
    });
    if (!resp.ok) {
      let data = null;
      const ct = resp.headers.get('content-type') || '';
      if (ct.includes('application/json')) {
        try { data = await resp.json(); } catch { data = null; }
      } else {
        const txt = await resp.text().catch(() => '');
        data = txt ? { error: txt } : null;
      }
      const errMsg = data?.error || data?.message || resp.statusText || `HTTP ${resp.status}`;
      const code = data?.code ? `${data.code}: ` : '';
      const err = new Error(`HTTP ${resp.status} — ${code}${errMsg}`);
      err.status = resp.status;
      err.payload = data;
      handleAuthError(err);
      throw err;
    }
    return resp;
  }

  function renderGarminBadge(est, sourceLabel) {
    const badge = $('garmin-kmz-badge');
    if (!badge || !est) return;
    const fits = Boolean(est.fits_device);
    const label = `${est.tile_count}/${est.max_tiles} tiles · z${est.effective_zoom} · ${formatBytes(est.estimated_bytes)}${sourceLabel ? ` · ${sourceLabel}` : ''}`;
    setPill(badge, label, fits ? 'is-sage' : 'is-warn');
  }

  function bindGarminExportWidget() {
    const card = $('garmin-export-card');
    if (!card) return;
    const presetEl = $('garmin-aoi-preset');
    const bboxEl = $('garmin-bbox');
    const profileEl = $('garmin-profile');
    const modeEl = $('garmin-mode');
    const orderEl = $('garmin-draw-order');
    const orderValEl = $('garmin-draw-order-val');
    const estBtn = $('garmin-estimate-btn');
    const exportBtn = $('garmin-export-btn');
    const fb = $('garmin-export-feedback');
    let estTimer = null;

    const updateLocalBadge = () => {
      const p = buildGarminPayload();
      if (orderValEl) orderValEl.textContent = String(p.draw_order);
      if (!p.bbox) {
        setPill($('garmin-kmz-badge'), 'Invalid BBox', 'is-locked');
        return null;
      }
      const local = estimateGarminLocal(p.bbox, p.profile, p.mode, p.draw_order);
      renderGarminBadge(local, 'local');
      return p;
    };

    const runEstimate = async () => {
      clearFeedback(fb);
      const p = updateLocalBadge();
      if (!p) {
        showFeedback(fb, 'Enter valid WGS84 bbox as W,S,E,N (west < east, south < north).', true);
        return;
      }
      if (isProtectedAccessBlocked()) return;
      if (estBtn) estBtn.disabled = true;
      try {
        const resp = await missionApiFetch('/garmin-kmz/estimate', {
          method: 'POST',
          body: JSON.stringify(p),
        });
        const data = await resp.json();
        renderGarminBadge(data, 'API');
        const target = data?.target_folder || 'GARMIN/CustomMaps/';
        showFeedback(fb, `Ready: ${data.tile_count}/${data.max_tiles} tiles at z${data.effective_zoom} (${formatBytes(data.estimated_bytes)}). USB target: ${target}`, false);
      } catch (err) {
        if (err?.status === 401 || err?.status === 403) {
          showFeedback(fb, 'Authentication required to query Mission Slicer API.', true);
          return;
        }
        const local = estimateGarminLocal(p.bbox, p.profile, p.mode, p.draw_order);
        renderGarminBadge(local, 'local');
        showFeedback(fb, `Slicer estimate API unavailable (${err?.message || 'offline'}); showing client-side budget estimate.`, false);
      } finally {
        if (estBtn) estBtn.disabled = false;
      }
    };

    const scheduleEstimate = () => {
      updateLocalBadge();
      if (estTimer) window.clearTimeout(estTimer);
      estTimer = window.setTimeout(() => { void runEstimate(); }, 280);
    };

    presetEl?.addEventListener('change', () => {
      const coords = GARMIN_AOI_PRESETS[presetEl.value];
      if (coords && bboxEl) {
        bboxEl.value = coords.join(',');
      }
      scheduleEstimate();
    });

    bboxEl?.addEventListener('input', () => {
      if (presetEl && presetEl.value !== 'custom') {
        const cur = parseGarminBbox(bboxEl.value);
        const match = Object.entries(GARMIN_AOI_PRESETS).find(([, c]) => cur && c.every((v, i) => Math.abs(v - cur[i]) < 1e-6));
        if (!match) presetEl.value = 'custom';
      }
      scheduleEstimate();
    });

    profileEl?.addEventListener('change', scheduleEstimate);
    modeEl?.addEventListener('change', scheduleEstimate);
    orderEl?.addEventListener('input', () => {
      if (orderValEl && orderEl) orderValEl.textContent = String(orderEl.value);
      scheduleEstimate();
    });

    estBtn?.addEventListener('click', () => { void runEstimate(); });

    exportBtn?.addEventListener('click', async () => {
      clearFeedback(fb);
      const p = buildGarminPayload();
      if (!p.bbox) {
        showFeedback(fb, 'Enter valid WGS84 bbox as W,S,E,N (west < east, south < north).', true);
        return;
      }
      if (isProtectedAccessBlocked()) return;
      if (exportBtn) exportBtn.disabled = true;
      try {
        const resp = await missionApiFetch('/garmin-kmz', {
          method: 'POST',
          body: JSON.stringify(p),
        });
        const blob = await resp.blob();
        const disp = resp.headers.get('content-disposition') || '';
        const match = /filename\*?=(?:UTF-8'')?"?([^";\n]+)"?/i.exec(disp);
        const filename = match ? match[1].trim() : `nosignal_garmin_${p.name}_${p.profile}.kmz`;
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = filename;
        document.body.appendChild(link);
        link.click();
        link.remove();
        window.setTimeout(() => URL.revokeObjectURL(url), 1500);
        const hdrTiles = resp.headers.get('x-nosignal-garmin-tiles') || '?';
        const hdrZoom = resp.headers.get('x-nosignal-garmin-zoom') || '?';
        showFeedback(fb, `Downloaded ${filename} (${hdrTiles} tiles, z${hdrZoom}, ${formatBytes(blob.size)}). Copy via USB to GARMIN/CustomMaps/.`, false);
      } catch (err) {
        if (err?.status === 401 || err?.status === 403) {
          showFeedback(fb, 'Sign in required before exporting Garmin .kmz.', true);
        } else {
          showFeedback(fb, `Garmin .kmz export failed: ${err?.message || 'Slicer API unavailable'}.`, true);
        }
      } finally {
        if (exportBtn) exportBtn.disabled = false;
      }
    });

    // Local preview immediately on load (no unauthenticated network calls / 404 noise).
    updateLocalBadge();
  }

  // ---------- View Mode Switch (Basic / Advanced) ----------

  const VIEW_MODE_STORAGE_KEY = 'nosignalmesh.view_mode';
  const BASELINE_STORAGE_KEY = 'nosignalmesh.isp_baseline';

  function resolveInitialViewMode() {
    try {
      const params = new URLSearchParams(window.location.search);
      const q = (params.get('view') || '').toLowerCase();
      if (q === 'basic' || q === 'advanced') return q;
    } catch {
      // ignore URL parse error
    }
    try {
      const saved = window.localStorage.getItem(VIEW_MODE_STORAGE_KEY);
      if (saved === 'basic' || saved === 'advanced') return saved;
    } catch {
      // ignore storage error
    }
    return 'basic';
  }

  function setViewMode(mode, { persist = false } = {}) {
    const next = mode === 'advanced' ? 'advanced' : 'basic';
    state.viewMode = next;
    document.body.setAttribute('data-active-view', next);
    document.querySelectorAll('[data-view-mode]').forEach((btn) => {
      const match = btn.getAttribute('data-view-mode') === next;
      btn.setAttribute('aria-pressed', match ? 'true' : 'false');
    });
    if (persist) {
      try {
        window.localStorage.setItem(VIEW_MODE_STORAGE_KEY, next);
      } catch {
        // ignore storage error
      }
      try {
        const url = new URL(window.location.href);
        if (url.searchParams.has('view')) {
          url.searchParams.delete('view');
          window.history.replaceState({}, '', url.pathname + url.search + url.hash);
        }
      } catch {
        // ignore history error
      }
    }
    if (next === 'advanced') {
      renderGauges();
      renderStorageDonut();
      renderThroughputChart();
    } else {
      renderBasicSetup();
      renderBasicOverview();
      renderLeaderboard();
    }
  }

  function bindViewSwitch() {
    document.querySelectorAll('[data-view-mode]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const mode = btn.getAttribute('data-view-mode') || 'basic';
        setViewMode(mode, { persist: true });
      });
    });
    document.querySelectorAll('[data-jump-advanced]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const targetId = btn.getAttribute('data-jump-advanced');
        setViewMode('advanced', { persist: true });
        if (targetId) {
          window.setTimeout(() => {
            $(targetId)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
          }, 40);
        }
      });
    });
    setViewMode(resolveInitialViewMode(), { persist: false });
  }

  // ---------- Basic View: Speed Test, Auto-Tune & 24h Allowance Picker ----------

  const SHARING_PRESETS = {
    quiet: {
      label: 'Quiet / Metered',
      quietStart: 7,
      quietEnd: 23,
      dayUpPct: 10,
      dayDownPct: 20,
      nightUpPct: 25,
      nightDownPct: 35,
      ledbatEnabled: true,
      targetRttMs: 120,
      backoffFactor: 0.4,
      template: 'overnight_boost',
    },
    balanced: {
      label: 'Balanced Home',
      quietStart: 7,
      quietEnd: 23,
      dayUpPct: 25,
      dayDownPct: 35,
      nightUpPct: 75,
      nightDownPct: 75,
      ledbatEnabled: true,
      targetRttMs: 80,
      backoffFactor: 0.5,
      template: 'overnight_boost',
    },
    dedicated: {
      label: 'Dedicated Seeder',
      quietStart: 0,
      quietEnd: 0,
      dayUpPct: 90,
      dayDownPct: 90,
      nightUpPct: 90,
      nightDownPct: 90,
      ledbatEnabled: true,
      targetRttMs: 150,
      backoffFactor: 0.7,
      template: 'steady_247',
    },
  };

  const TOD_TEMPLATES = {
    overnight_boost: { quietStart: 7, quietEnd: 23, dayUpPct: 25, dayDownPct: 35, nightUpPct: 75, nightDownPct: 75 },
    night_only: { quietStart: 7, quietEnd: 23, dayUpPct: 0, dayDownPct: 0, nightUpPct: 80, nightDownPct: 80 },
    workday_quiet: { quietStart: 9, quietEnd: 17, dayUpPct: 20, dayDownPct: 30, nightUpPct: 75, nightDownPct: 75 },
    steady_247: { quietStart: 0, quietEnd: 0, dayUpPct: 75, dayDownPct: 75, nightUpPct: 75, nightDownPct: 75 },
  };

  function kibToMbps(kibS) {
    return (Number(kibS) * 8) / 1024;
  }

  function mbpsToKib(mbps) {
    return (Number(mbps) * 1024) / 8;
  }

  function computeMedian(values) {
    const nums = values.map(Number).filter((n) => Number.isFinite(n) && n >= 0).sort((a, b) => a - b);
    if (nums.length === 0) return 0;
    const mid = Math.floor(nums.length / 2);
    return nums.length % 2 === 1 ? nums[mid] : (nums[mid - 1] + nums[mid]) / 2;
  }

  function padHour(h) {
    const hh = ((Math.floor(Number(h) || 0) % 24) + 24) % 24;
    return `${String(hh).padStart(2, '0')}:00`;
  }

  function detectLocalTimezone() {
    try {
      return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
    } catch {
      return 'UTC';
    }
  }

  function loadStoredBaseline() {
    try {
      const raw = window.localStorage.getItem(BASELINE_STORAGE_KEY);
      if (!raw) return;
      const parsed = JSON.parse(raw);
      if (parsed && Number(parsed.up_kib_s) > 0 && Number(parsed.down_kib_s) > 0) {
        state.basic.baselineUpKib = Number(parsed.up_kib_s);
        state.basic.baselineDownKib = Number(parsed.down_kib_s);
        state.basic.source = String(parsed.source || 'saved');
        state.basic.testedAt = parsed.tested_at || null;
        if (parsed.preset && SHARING_PRESETS[parsed.preset]) state.basic.preset = parsed.preset;
      }
    } catch {
      // ignore invalid storage
    }
  }

  function saveStoredBaseline() {
    if (!(state.basic.baselineUpKib > 0 && state.basic.baselineDownKib > 0)) return;
    try {
      window.localStorage.setItem(BASELINE_STORAGE_KEY, JSON.stringify({
        up_kib_s: state.basic.baselineUpKib,
        down_kib_s: state.basic.baselineDownKib,
        source: state.basic.source,
        tested_at: state.basic.testedAt || new Date().toISOString(),
        preset: state.basic.preset,
      }));
    } catch {
      // ignore storage error
    }
  }

  function isBwprobeLocked() {
    const policy = state.config?.policy || state.summary?.effective_policy || {};
    const relay = state.health?.relay_mode || policy.relay_mode || 'disabled';
    const net = state.health?.network_mode || policy.network_mode || 'lan_mdns';
    const explicitAllowed = state.health?.bwprobe_allowed ?? state.summary?.bwprobe?.bwprobe_allowed;
    if (explicitAllowed === false) return { locked: true, relay, net };
    if (relay === 'disabled' || net !== 'internet_mesh') return { locked: true, relay, net };
    return { locked: false, relay, net };
  }

  function syncBasicFromConfig(force = false) {
    if (!force && state.basic.dirty) return;
    const cfg = state.config || {};
    const rl = cfg.rate_limits || state.summary?.rate_limits || {};
    const sc = cfg.schedules || state.summary?.schedules || {};

    if (sc.timezone) {
      state.basic.timezone = sc.timezone;
    } else if (!state.basic.timezone || state.basic.timezone === 'UTC') {
      state.basic.timezone = detectLocalTimezone();
    }

    if (rl.ledbat_enabled !== undefined) state.basic.ledbatEnabled = Boolean(rl.ledbat_enabled);
    if (rl.target_rtt_ms != null) state.basic.targetRttMs = Number(rl.target_rtt_ms);
    if (rl.backoff_factor != null) state.basic.backoffFactor = Number(rl.backoff_factor);

    // If a baseline exists and schedules have daytime/overnight windows, reflect hours
    const wins = Array.isArray(sc.windows) ? sc.windows : [];
    const quietWin = wins.find((w) => w.mode === 'peak' || w.mode === 'paused');
    if (sc.enabled && quietWin && typeof quietWin.start_hhmm === 'string' && typeof quietWin.end_hhmm === 'string') {
      const sh = parseInt(quietWin.start_hhmm.split(':')[0], 10);
      const eh = parseInt(quietWin.end_hhmm.split(':')[0], 10);
      if (Number.isFinite(sh) && Number.isFinite(eh)) {
        state.basic.quietStart = sh;
        state.basic.quietEnd = eh;
      }
      const nightWin = wins.find((w) => w.mode === 'off_peak');
      if (state.basic.baselineUpKib > 0 && state.basic.baselineDownKib > 0) {
        state.basic.dayUpPct = Math.max(0, Math.min(100, Math.round((Number(quietWin.upload_kib_s || 0) / state.basic.baselineUpKib) * 100 / 5) * 5));
        state.basic.dayDownPct = Math.max(0, Math.min(100, Math.round((Number(quietWin.download_kib_s || 0) / state.basic.baselineDownKib) * 100 / 5) * 5));
        if (nightWin) {
          state.basic.nightUpPct = Math.max(0, Math.min(100, Math.round((Number(nightWin.upload_kib_s || 0) / state.basic.baselineUpKib) * 100 / 5) * 5));
          state.basic.nightDownPct = Math.max(0, Math.min(100, Math.round((Number(nightWin.download_kib_s || 0) / state.basic.baselineDownKib) * 100 / 5) * 5));
        }
      }
    } else if (!sc.enabled && state.basic.baselineUpKib > 0 && state.basic.baselineDownKib > 0) {
      if (Number(rl.global_upload_kib_s || 0) > 0) {
        const upPct = Math.max(0, Math.min(100, Math.round((Number(rl.global_upload_kib_s) / state.basic.baselineUpKib) * 100 / 5) * 5));
        state.basic.dayUpPct = upPct;
        state.basic.nightUpPct = upPct;
      }
      if (Number(rl.global_download_kib_s || 0) > 0) {
        const dnPct = Math.max(0, Math.min(100, Math.round((Number(rl.global_download_kib_s) / state.basic.baselineDownKib) * 100 / 5) * 5));
        state.basic.dayDownPct = dnPct;
        state.basic.nightDownPct = dnPct;
      }
    }

    // Seed baseline from last server probe if local baseline is empty
    const lastProbe = state.summary?.bwprobe?.last_probe;
    if (!(state.basic.baselineUpKib > 0) && lastProbe && Number(lastProbe.upload_kib_s) > 0 && Number(lastProbe.download_kib_s) > 0) {
      state.basic.baselineUpKib = Number(lastProbe.upload_kib_s);
      state.basic.baselineDownKib = Number(lastProbe.download_kib_s);
      state.basic.source = 'probe';
      state.basic.testedAt = lastProbe.measured_at || null;
    }
  }

  function updateBasicNowCursor() {
    const cursor = $('basic-tod-now-cursor');
    const lbl = $('basic-tod-now-label');
    if (!cursor && !lbl) return;
    const tz = state.basic.timezone || 'UTC';
    let hh = 12;
    let mm = 0;
    try {
      const parts = new Intl.DateTimeFormat('en-GB', {
        timeZone: tz,
        hour: '2-digit',
        minute: '2-digit',
        hour12: false,
      }).formatToParts(new Date());
      hh = Number(parts.find((p) => p.type === 'hour')?.value ?? 12);
      mm = Number(parts.find((p) => p.type === 'minute')?.value ?? 0);
      if (hh === 24) hh = 0;
    } catch {
      const d = new Date();
      hh = d.getUTCHours();
      mm = d.getUTCMinutes();
    }
    const pct = Math.max(0, Math.min(100, ((hh * 60 + mm) / 1440) * 100));
    if (cursor) cursor.style.left = `${pct.toFixed(2)}%`;
    if (lbl) {
      const clampedLbl = Math.max(6, Math.min(94, pct));
      lbl.style.left = `${clampedLbl.toFixed(2)}%`;
      lbl.textContent = `NOW ${String(hh).padStart(2, '0')}:${String(mm).padStart(2, '0')}`;
    }
  }

  function renderBasicTodBar() {
    const bar = $('basic-tod-bar');
    if (!bar) return;
    const { quietStart, quietEnd, dayUpPct, dayDownPct, nightUpPct, nightDownPct } = state.basic;
    const isSteady = quietStart === quietEnd;
    const isDayPaused = dayUpPct === 0 && dayDownPct === 0;

    let segsHtml = '';
    if (isSteady) {
      const cls = (nightUpPct === 0 && nightDownPct === 0) ? 'tod-seg-paused' : 'tod-seg-boost';
      segsHtml = `<div class="tod-seg ${cls}" style="left:0%;width:100%"></div>`;
    } else if (quietStart < quietEnd) {
      const qLeft = (quietStart / 24) * 100;
      const qWidth = ((quietEnd - quietStart) / 24) * 100;
      const rightStart = (quietEnd / 24) * 100;
      const rightWidth = 100 - rightStart;
      segsHtml = `
        ${qLeft > 0 ? `<div class="tod-seg tod-seg-boost" style="left:0%;width:${qLeft.toFixed(2)}%"></div>` : ''}
        <div class="tod-seg ${isDayPaused ? 'tod-seg-paused' : 'tod-seg-quiet'}" style="left:${qLeft.toFixed(2)}%;width:${qWidth.toFixed(2)}%"></div>
        ${rightWidth > 0 ? `<div class="tod-seg tod-seg-boost" style="left:${rightStart.toFixed(2)}%;width:${rightWidth.toFixed(2)}%"></div>` : ''}
      `;
    } else {
      // Quiet wraps overnight (e.g., 22 -> 06)
      const leftWidth = (quietEnd / 24) * 100;
      const bLeft = leftWidth;
      const bWidth = ((quietStart - quietEnd) / 24) * 100;
      const rightStart = (quietStart / 24) * 100;
      const rightWidth = 100 - rightStart;
      segsHtml = `
        ${leftWidth > 0 ? `<div class="tod-seg ${isDayPaused ? 'tod-seg-paused' : 'tod-seg-quiet'}" style="left:0%;width:${leftWidth.toFixed(2)}%"></div>` : ''}
        <div class="tod-seg tod-seg-boost" style="left:${bLeft.toFixed(2)}%;width:${bWidth.toFixed(2)}%"></div>
        ${rightWidth > 0 ? `<div class="tod-seg ${isDayPaused ? 'tod-seg-paused' : 'tod-seg-quiet'}" style="left:${rightStart.toFixed(2)}%;width:${rightWidth.toFixed(2)}%"></div>` : ''}
      `;
    }

    bar.innerHTML = `${segsHtml}<div class="tod-now-cursor" id="basic-tod-now-cursor" style="left:50%"></div>`;
    updateBasicNowCursor();

    const upBase = state.basic.baselineUpKib;
    const dnBase = state.basic.baselineDownKib;
    const dayReadout = $('basic-tod-day-readout');
    const nightReadout = $('basic-tod-night-readout');
    if (dayReadout) {
      if (isSteady) {
        dayReadout.textContent = '24/7 steady mode (no daytime throttle window)';
      } else if (upBase > 0 && dnBase > 0) {
        const dUp = (upBase * dayUpPct) / 100;
        const dDn = (dnBase * dayDownPct) / 100;
        dayReadout.textContent = `Daytime (${padHour(quietStart)}–${padHour(quietEnd)}): ${kibToMbps(dUp).toFixed(1)}/${kibToMbps(dDn).toFixed(1)} Mbps · ${Math.round(dUp)}/${Math.round(dDn)} KiB/s`;
      } else {
        dayReadout.textContent = `Daytime (${padHour(quietStart)}–${padHour(quietEnd)}): ${dayUpPct}% ↑ / ${dayDownPct}% ↓`;
      }
    }
    if (nightReadout) {
      const span = isSteady ? 'All Day' : `${padHour(quietEnd)}–${padHour(quietStart)}`;
      if (upBase > 0 && dnBase > 0) {
        const nUp = (upBase * nightUpPct) / 100;
        const nDn = (dnBase * nightDownPct) / 100;
        nightReadout.textContent = `Overnight (${span}): ${kibToMbps(nUp).toFixed(1)}/${kibToMbps(nDn).toFixed(1)} Mbps · ${Math.round(nUp)}/${Math.round(nDn)} KiB/s`;
      } else {
        nightReadout.textContent = `Overnight (${span}): ${nightUpPct}% ↑ / ${nightDownPct}% ↓`;
      }
    }
  }

  function renderBasicSetup() {
    const b = state.basic;
    const statusPill = $('basic-tune-status-pill');
    const upMbpsEl = $('basic-speed-up-mbps');
    const upKibEl = $('basic-speed-up-kib');
    const dnMbpsEl = $('basic-speed-down-mbps');
    const dnKibEl = $('basic-speed-down-kib');
    const srcPill = $('basic-speed-source');
    const ledbatSum = $('basic-ledbat-summary');
    const ledbatSub = $('basic-ledbat-sub');
    const fallbackEl = $('basic-manual-fallback');
    const reasonEl = $('basic-manual-reason');
    const switchBtn = $('basic-switch-internet-btn');

    if (b.baselineUpKib > 0 && b.baselineDownKib > 0) {
      if (upMbpsEl) upMbpsEl.textContent = `${kibToMbps(b.baselineUpKib).toFixed(1)} Mbps`;
      if (upKibEl) upKibEl.textContent = `${Math.round(b.baselineUpKib)} KiB/s`;
      if (dnMbpsEl) dnMbpsEl.textContent = `${kibToMbps(b.baselineDownKib).toFixed(1)} Mbps`;
      if (dnKibEl) dnKibEl.textContent = `${Math.round(b.baselineDownKib)} KiB/s`;
      if (srcPill) {
        const label = b.source === 'probe' ? '3-burst probe' : b.source === 'manual' ? 'Manual ISP' : 'Saved baseline';
        setPill(srcPill, label, b.source === 'probe' ? 'is-sage' : 'is-blaze');
      }
      if (statusPill && !b.probing) {
        setPill(statusPill, `Calibrated · ${SHARING_PRESETS[b.preset]?.label || 'Custom'}`, 'is-sage');
      }
    } else if (statusPill && !b.probing) {
      setPill(statusPill, 'Not Calibrated', 'is-neutral');
    }

    if (ledbatSum) ledbatSum.textContent = b.ledbatEnabled ? 'LEDBAT ON' : 'LEDBAT OFF';
    if (ledbatSub) ledbatSub.textContent = `Target ${Math.round(b.targetRttMs)} ms · Backoff ×${Number(b.backoffFactor).toFixed(2)}`;

    // Sync presets & template buttons
    document.querySelectorAll('[data-preset]').forEach((btn) => {
      const sel = btn.getAttribute('data-preset') === b.preset;
      btn.setAttribute('aria-pressed', sel ? 'true' : 'false');
      btn.classList.toggle('is-selected', sel);
    });
    document.querySelectorAll('[data-tod-tpl]').forEach((btn) => {
      const sel = btn.getAttribute('data-tod-tpl') === b.template;
      btn.setAttribute('aria-pressed', sel ? 'true' : 'false');
      btn.classList.toggle('is-selected', sel);
    });

    // Sync inputs
    const qStart = $('basic-tod-quiet-start');
    const qEnd = $('basic-tod-quiet-end');
    const dUp = $('basic-tod-day-up-pct');
    const dDn = $('basic-tod-day-down-pct');
    const nUp = $('basic-tod-night-up-pct');
    const nDn = $('basic-tod-night-down-pct');
    const tzEl = $('basic-tod-tz');
    if (qStart && document.activeElement !== qStart) qStart.value = String(b.quietStart);
    if (qEnd && document.activeElement !== qEnd) qEnd.value = String(b.quietEnd);
    if (dUp && document.activeElement !== dUp) dUp.value = String(b.dayUpPct);
    if (dDn && document.activeElement !== dDn) dDn.value = String(b.dayDownPct);
    if (nUp && document.activeElement !== nUp) nUp.value = String(b.nightUpPct);
    if (nDn && document.activeElement !== nDn) nDn.value = String(b.nightDownPct);
    if (tzEl && document.activeElement !== tzEl) tzEl.value = b.timezone || 'UTC';

    if ($('basic-tod-day-up-val')) $('basic-tod-day-up-val').textContent = `${b.dayUpPct}%`;
    if ($('basic-tod-day-down-val')) $('basic-tod-day-down-val').textContent = `${b.dayDownPct}%`;
    if ($('basic-tod-night-up-val')) $('basic-tod-night-up-val').textContent = `${b.nightUpPct}%`;
    if ($('basic-tod-night-down-val')) $('basic-tod-night-down-val').textContent = `${b.nightDownPct}%`;

    // Show graceful manual fallback automatically when probe is locked
    const lock = isBwprobeLocked();
    if (fallbackEl) {
      const showFallback = lock.locked || b.manualOpen;
      fallbackEl.hidden = !showFallback;
      if (showFallback && reasonEl) {
        reasonEl.textContent = lock.locked
          ? `Active speed probing is locked off (network_mode="${lock.net}", relay_mode="${lock.relay}"). Enter your ISP plan speeds or choose a quick profile below.`
          : 'Enter your ISP plan speeds or pick a quick profile below to auto-calculate daytime and overnight seeding caps.';
      }
      if (switchBtn) switchBtn.hidden = !lock.locked;
    }

    renderBasicTodBar();
  }

  function renderBasicOverview() {
    const s = state.summary || {};
    const ds = s.data_shared || state.stats?.data_shared || {};
    const wanBytes = Number(ds.wan_upload_bytes || 0) + Number(ds.wan_download_bytes || 0);
    const lanBytes = Number(ds.wan_exempt_lan_bytes ?? (Number(ds.lan_upload_bytes || 0) + Number(ds.lan_download_bytes || 0)));
    const totalShared = Number(ds.total_shared_bytes ?? (wanBytes + lanBytes));
    const policy = state.config?.policy || s.effective_policy || {};
    const netMode = state.health?.network_mode || policy.network_mode || '—';
    const archives = state.inventory?.archives || [];

    if ($('basic-ov-shared')) $('basic-ov-shared').textContent = formatBytes(totalShared);
    if ($('basic-ov-mode')) $('basic-ov-mode').textContent = netMode;
    if ($('basic-ov-storage')) $('basic-ov-storage').textContent = formatBytes(s.storage?.total_consumed_bytes);
    if ($('basic-ov-packs')) $('basic-ov-packs').textContent = `${archives.length} pack${archives.length === 1 ? '' : 's'}`;
  }

  function buildSchedulePayloadFromBasic() {
    const b = state.basic;
    const upBase = b.baselineUpKib > 0 ? b.baselineUpKib : mbpsToKib(20);
    const dnBase = b.baselineDownKib > 0 ? b.baselineDownKib : mbpsToKib(300);
    const dayUpKib = Math.max(0, Math.round((upBase * b.dayUpPct) / 100));
    const dayDnKib = Math.max(0, Math.round((dnBase * b.dayDownPct) / 100));
    const nightUpKib = Math.max(0, Math.round((upBase * b.nightUpPct) / 100));
    const nightDnKib = Math.max(0, Math.round((dnBase * b.nightDownPct) / 100));

    const isSteady = b.quietStart === b.quietEnd;
    const globalUp = Math.max(1, isSteady ? nightUpKib : Math.max(dayUpKib, nightUpKib));
    const globalDn = Math.max(1, isSteady ? nightDnKib : Math.max(dayDnKib, nightDnKib));

    const rateLimitsPayload = {
      global_upload_kib_s: globalUp,
      global_download_kib_s: globalDn,
      per_peer_upload_kib_s: Math.max(1, Math.min(globalUp, Math.round(globalUp * 0.5))),
      per_peer_download_kib_s: Math.max(1, Math.min(globalDn, Math.round(globalDn * 0.5))),
      ledbat_enabled: Boolean(b.ledbatEnabled),
      target_rtt_ms: Number(b.targetRttMs) || 80,
      backoff_factor: Number(b.backoffFactor) || 0.5,
    };

    const tz = (b.timezone || '').trim() || 'UTC';
    const schedulesPayload = isSteady
      ? { enabled: false, timezone: tz, windows: [] }
      : {
          enabled: true,
          timezone: tz,
          windows: [
            {
              id: 'daytime_quiet',
              label: 'Daytime Quiet',
              mode: (dayUpKib === 0 && dayDnKib === 0) ? 'paused' : 'peak',
              start_hhmm: padHour(b.quietStart),
              end_hhmm: padHour(b.quietEnd),
              days: [...DAYS],
              upload_kib_s: dayUpKib,
              download_kib_s: dayDnKib,
            },
            {
              id: 'overnight_boost',
              label: 'Overnight Boost',
              mode: 'off_peak',
              start_hhmm: padHour(b.quietEnd),
              end_hhmm: padHour(b.quietStart),
              days: [...DAYS],
              upload_kib_s: nightUpKib,
              download_kib_s: nightDnKib,
            },
          ],
        };

    return { rateLimitsPayload, schedulesPayload };
  }

  async function saveBasicTuning({ statusMessage = '' } = {}) {
    const fb = $('basic-setup-feedback');
    const saveBtn = $('basic-save-schedule-btn');
    clearFeedback(fb);
    if (saveBtn) saveBtn.disabled = true;
    try {
      const { rateLimitsPayload, schedulesPayload } = buildSchedulePayloadFromBasic();
      const rlRes = await apiFetch('/config/rate-limits', {
        method: 'PUT',
        body: JSON.stringify(rateLimitsPayload),
      });
      const scRes = await apiFetch('/config/schedules', {
        method: 'PUT',
        body: JSON.stringify(schedulesPayload),
      });
      state.mutationEpoch += 1;
      state.basic.dirty = false;
      state.dirtyPanels.delete('rate-limits');
      state.dirtyPanels.delete('schedules');
      if (!state.config) state.config = {};
      if (rlRes?.rate_limits) state.config.rate_limits = rlRes.rate_limits;
      if (scRes?.schedules) state.config.schedules = scRes.schedules;
      if (scRes?.effective_policy) state.config.effective_policy = scRes.effective_policy;
      saveStoredBaseline();
      await refreshAll({ forceForms: true, afterMutation: true });
      showFeedback(
        fb,
        statusMessage || `Saved ${SHARING_PRESETS[state.basic.preset]?.label || 'custom'} caps (${kibToMbps(rateLimitsPayload.global_upload_kib_s).toFixed(1)} ↑ / ${kibToMbps(rateLimitsPayload.global_download_kib_s).toFixed(1)} ↓ Mbps max, ${schedulesPayload.enabled ? `${schedulesPayload.windows.length} windows in ${schedulesPayload.timezone}` : '24/7 steady'}).`,
        false
      );
    } catch (err) {
      showFeedback(fb, err.message || 'Failed to save speed and schedule settings.', true);
    } finally {
      if (saveBtn) saveBtn.disabled = false;
    }
  }

  function setBurstProgress(step, mode = 'running', label = '') {
    const labelEl = $('basic-probe-progress');
    if (labelEl && label) labelEl.textContent = label;
    document.querySelectorAll('#basic-probe-panel .burst-seg').forEach((seg) => {
      const idx = Number(seg.getAttribute('data-burst'));
      seg.classList.remove('is-running', 'is-done', 'is-error');
      if (mode === 'error') {
        if (idx <= step) seg.classList.add('is-error');
      } else if (mode === 'done') {
        seg.classList.add('is-done');
      } else {
        if (idx < step) seg.classList.add('is-done');
        else if (idx === step) seg.classList.add('is-running');
      }
    });

    // Inline metadata save inside Inspect drawer
    $('inventory-tbody')?.addEventListener('submit', async (e) => {
      const form = e.target;
      if (!(form instanceof HTMLFormElement) || !form.hasAttribute('data-meta-form')) return;
      e.preventDefault();
      const fname = form.getAttribute('data-meta-form') || '';
      if (!fname) return;
      const statusEl = form.querySelector('[data-meta-status]');
      const fd = new FormData(form);
      const tags = String(fd.get('tags') || '').split(',').map((s) => s.trim()).filter(Boolean).slice(0, 12);
      const payload = {
        title: String(fd.get('title') || '').trim() || undefined,
        description: String(fd.get('description') || '').trim() || undefined,
        category: String(fd.get('category') || '').trim() || undefined,
        tags,
        author: String(fd.get('author') || '').trim() || undefined,
        license: String(fd.get('license') || '').trim() || undefined,
        visibility: fd.get('visibility') === 'catalog' ? 'catalog' : 'link_only',
      };
      if (statusEl) statusEl.textContent = 'Saving…';
      try {
        await apiFetch(`/files/${encodeURIComponent(fname)}/metadata`, {
          method: 'PUT',
          body: JSON.stringify(payload),
        });
        const info = await apiFetch(`/files/${encodeURIComponent(fname)}/inspect`).catch(() => null);
        if (info) state.inspectedFiles.set(fname, info);
        if (statusEl) statusEl.textContent = 'Saved.';
        state.mutationEpoch += 1;
        await refreshAll({ forceForms: false, refreshInventory: true, afterMutation: true });
      } catch (err) {
        if (statusEl) statusEl.textContent = err?.payload?.error || err?.message || 'Save failed';
      }
    });
  }

  async function runBasicSpeedTest() {
    const fb = $('basic-setup-feedback');
    const runBtn = $('basic-run-speedtest-btn');
    const statusPill = $('basic-tune-status-pill');
    clearFeedback(fb);

    const lock = isBwprobeLocked();
    if (lock.locked) {
      state.basic.manualOpen = true;
      renderBasicSetup();
      setBurstProgress(1, 'error', `Locked in ${lock.net} / relay=${lock.relay}`);
      showFeedback(fb, `Active speed test is locked in ${lock.net} mode (relay=${lock.relay}). Use Manual ISP Speed Entry below or click "Switch to Internet Mesh & Test".`, true);
      return;
    }

    state.basic.probing = true;
    if (runBtn) runBtn.disabled = true;
    if (statusPill) setPill(statusPill, 'Probing…', 'is-blaze');

    const upSamples = [];
    const downSamples = [];
    try {
      for (let i = 1; i <= 3; i += 1) {
        setBurstProgress(i, 'running', `Burst ${i}/3 measuring throughput…`);
        const res = await apiFetch('/bwprobe/run', {
          method: 'POST',
          body: JSON.stringify({ duration_s: 1.0, bytes: 2097152 }),
        });
        const probe = res?.probe || res?.bwprobe?.last_probe || res?.last_probe || res || {};
        upSamples.push(Number(probe.upload_kib_s || 0));
        downSamples.push(Number(probe.download_kib_s || 0));
      }

      const medUp = computeMedian(upSamples);
      const medDown = computeMedian(downSamples);
      state.basic.baselineUpKib = Math.max(1, medUp);
      state.basic.baselineDownKib = Math.max(1, medDown);
      state.basic.source = 'probe';
      state.basic.testedAt = new Date().toISOString();

      // Auto-apply Balanced Home defaults immediately on completion
      const preset = SHARING_PRESETS.balanced;
      state.basic.preset = 'balanced';
      state.basic.template = preset.template;
      state.basic.quietStart = preset.quietStart;
      state.basic.quietEnd = preset.quietEnd;
      state.basic.dayUpPct = preset.dayUpPct;
      state.basic.dayDownPct = preset.dayDownPct;
      state.basic.nightUpPct = preset.nightUpPct;
      state.basic.nightDownPct = preset.nightDownPct;
      state.basic.ledbatEnabled = true;
      state.basic.targetRttMs = 80;
      state.basic.backoffFactor = 0.5;
      state.basic.manualOpen = false;
      state.basic.probing = false;

      setBurstProgress(3, 'done', `Completed · Median ${kibToMbps(medUp).toFixed(1)} ↑ / ${kibToMbps(medDown).toFixed(1)} ↓ Mbps`);
      saveStoredBaseline();
      await saveBasicTuning({
        statusMessage: `3-burst test complete (${kibToMbps(medUp).toFixed(1)} ↑ / ${kibToMbps(medDown).toFixed(1)} ↓ Mbps). Balanced Home defaults applied automatically.`,
      });
    } catch (err) {
      state.basic.probing = false;
      state.basic.manualOpen = true;
      setBurstProgress(1, 'error', 'Probe unavailable — use Manual Entry');
      renderBasicSetup();
      showFeedback(fb, `${err.message || 'Speed test unavailable.'} Switched to Manual ISP Speed Entry.`, true);
    } finally {
      state.basic.probing = false;
      if (runBtn) runBtn.disabled = false;
    }
  }

  async function applyManualSpeeds(downMbps, upMbps, label = 'Manual ISP') {
    const fb = $('basic-setup-feedback');
    clearFeedback(fb);
    if (!Number.isFinite(downMbps) || downMbps <= 0 || !Number.isFinite(upMbps) || upMbps <= 0) {
      showFeedback(fb, 'Enter positive Upload and Download speeds in Mbps.', true);
      return;
    }
    state.basic.baselineDownKib = Math.max(1, mbpsToKib(downMbps));
    state.basic.baselineUpKib = Math.max(1, mbpsToKib(upMbps));
    state.basic.source = 'manual';
    state.basic.testedAt = new Date().toISOString();
    const activePreset = SHARING_PRESETS[state.basic.preset] || SHARING_PRESETS.balanced;
    state.basic.ledbatEnabled = activePreset.ledbatEnabled;
    state.basic.targetRttMs = activePreset.targetRttMs;
    state.basic.backoffFactor = activePreset.backoffFactor;
    saveStoredBaseline();
    renderBasicSetup();
    await saveBasicTuning({
      statusMessage: `Applied ${label} baseline (${upMbps.toFixed(1)} ↑ / ${downMbps.toFixed(1)} ↓ Mbps) with ${activePreset.label} defaults.`,
    });
  }

  function bindBasicSetup() {
    loadStoredBaseline();
    state.basic.timezone = detectLocalTimezone();

    // Populate 00:00..23:00 hour selects
    const qStart = $('basic-tod-quiet-start');
    const qEnd = $('basic-tod-quiet-end');
    const optsHtml = Array.from({ length: 24 }, (_, h) => `<option value="${h}">${padHour(h)}</option>`).join('');
    if (qStart) qStart.innerHTML = optsHtml;
    if (qEnd) qEnd.innerHTML = optsHtml;

    $('basic-run-speedtest-btn')?.addEventListener('click', () => { void runBasicSpeedTest(); });
    $('basic-toggle-manual-btn')?.addEventListener('click', () => {
      state.basic.manualOpen = !state.basic.manualOpen;
      renderBasicSetup();
    });

    $('basic-switch-internet-btn')?.addEventListener('click', async () => {
      const btn = $('basic-switch-internet-btn');
      const fb = $('basic-setup-feedback');
      clearFeedback(fb);
      if (btn) btn.disabled = true;
      try {
        await apiFetch('/config/policy', {
          method: 'PUT',
          body: JSON.stringify({
            relay_mode: 'default',
            network_mode: 'internet_mesh',
            bwprobe_enabled: true,
          }),
        });
        state.mutationEpoch += 1;
        state.dirtyPanels.delete('policy');
        await refreshAll({ forceForms: true, afterMutation: true });
        await runBasicSpeedTest();
      } catch (err) {
        showFeedback(fb, err.message || 'Unable to switch to internet_mesh mode.', true);
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    document.querySelectorAll('.isp-chip').forEach((chip) => {
      chip.addEventListener('click', () => {
        const down = Number(chip.getAttribute('data-isp-down'));
        const up = Number(chip.getAttribute('data-isp-up'));
        document.querySelectorAll('.isp-chip').forEach((c) => c.classList.toggle('is-selected', c === chip));
        if ($('basic-manual-down-mbps')) $('basic-manual-down-mbps').value = String(down);
        if ($('basic-manual-up-mbps')) $('basic-manual-up-mbps').value = String(up);
      });
    });

    $('basic-apply-manual-btn')?.addEventListener('click', () => {
      const dn = Number($('basic-manual-down-mbps')?.value);
      const up = Number($('basic-manual-up-mbps')?.value);
      void applyManualSpeeds(dn, up, 'Manual ISP');
    });

    // Presets
    document.querySelectorAll('[data-preset]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const key = btn.getAttribute('data-preset');
        const preset = SHARING_PRESETS[key];
        if (!preset) return;
        state.basic.preset = key;
        state.basic.template = preset.template;
        state.basic.quietStart = preset.quietStart;
        state.basic.quietEnd = preset.quietEnd;
        state.basic.dayUpPct = preset.dayUpPct;
        state.basic.dayDownPct = preset.dayDownPct;
        state.basic.nightUpPct = preset.nightUpPct;
        state.basic.nightDownPct = preset.nightDownPct;
        state.basic.ledbatEnabled = preset.ledbatEnabled;
        state.basic.targetRttMs = preset.targetRttMs;
        state.basic.backoffFactor = preset.backoffFactor;
        state.basic.dirty = true;
        renderBasicSetup();
      });
    });

    // Quick allowance templates
    document.querySelectorAll('[data-tod-tpl]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const key = btn.getAttribute('data-tod-tpl');
        const tpl = TOD_TEMPLATES[key];
        if (!tpl) return;
        state.basic.template = key;
        state.basic.quietStart = tpl.quietStart;
        state.basic.quietEnd = tpl.quietEnd;
        state.basic.dayUpPct = tpl.dayUpPct;
        state.basic.dayDownPct = tpl.dayDownPct;
        state.basic.nightUpPct = tpl.nightUpPct;
        state.basic.nightDownPct = tpl.nightDownPct;
        state.basic.dirty = true;
        renderBasicSetup();
      });
    });

    const onTodChange = () => {
      state.basic.dirty = true;
      state.basic.template = '';
      if (qStart) state.basic.quietStart = Number(qStart.value);
      if (qEnd) state.basic.quietEnd = Number(qEnd.value);
      state.basic.dayUpPct = Number($('basic-tod-day-up-pct')?.value ?? 25);
      state.basic.dayDownPct = Number($('basic-tod-day-down-pct')?.value ?? 35);
      state.basic.nightUpPct = Number($('basic-tod-night-up-pct')?.value ?? 75);
      state.basic.nightDownPct = Number($('basic-tod-night-down-pct')?.value ?? 75);
      if ($('basic-tod-tz')) state.basic.timezone = ($('basic-tod-tz').value || '').trim() || 'UTC';
      renderBasicSetup();
    };
    [qStart, qEnd, $('basic-tod-day-up-pct'), $('basic-tod-day-down-pct'), $('basic-tod-night-up-pct'), $('basic-tod-night-down-pct'), $('basic-tod-tz')]
      .forEach((el) => {
        el?.addEventListener('input', onTodChange);
        el?.addEventListener('change', onTodChange);
      });

    $('basic-save-schedule-btn')?.addEventListener('click', () => {
      void saveBasicTuning();
    });

    renderBasicSetup();
  }

  // ---------- Community Seeder Leaderboard Opt-In ----------

  async function leaderboardApiFetch(path, options = {}) {
    const resp = await fetch(`/api/leaderboard${path}`, {
      credentials: 'same-origin',
      ...options,
      headers: {
        ...(options.body ? { 'Content-Type': 'application/json' } : {}),
        ...(options.headers || {}),
      },
    });
    let data = null;
    const ct = resp.headers.get('content-type') || '';
    if (ct.includes('application/json')) {
      try { data = await resp.json(); } catch { data = null; }
    } else {
      const txt = await resp.text().catch(() => '');
      data = txt ? { error: txt } : null;
    }
    if (!resp.ok) {
      const errMsg = data?.error || data?.message || resp.statusText || `HTTP ${resp.status}`;
      const code = data?.code ? `${data.code}: ` : '';
      const err = new Error(`HTTP ${resp.status} — ${code}${errMsg}`);
      err.status = resp.status;
      err.payload = data;
      handleAuthError(err);
      throw err;
    }
    return data;
  }

  function renderLeaderboard() {
    const lb = state.leaderboard || state.summary?.leaderboard || null;
    const policy = state.config?.policy || state.summary?.effective_policy || {};
    const optIn = Boolean(lb?.leaderboard_opt_in ?? policy.leaderboard_opt_in ?? false);
    const active = Boolean(lb?.active ?? (optIn && policy.network_mode === 'internet_mesh' && policy.relay_mode === 'default'));
    const netMode = lb?.network_mode || state.health?.network_mode || policy.network_mode || 'lan_mdns';
    const relayMode = lb?.relay_mode || state.health?.relay_mode || policy.relay_mode || 'disabled';

    const toggleBtn = $('leaderboard-toggle-btn');
    const toggleLabel = $('leaderboard-toggle-label');
    const statusPill = $('leaderboard-status-pill');
    const lockNotice = $('leaderboard-lock-notice');
    const lockText = $('leaderboard-lock-text');
    const activeStrip = $('leaderboard-active-strip');

    if (toggleBtn) toggleBtn.setAttribute('aria-checked', optIn ? 'true' : 'false');
    if (toggleLabel) toggleLabel.textContent = optIn ? 'On' : 'Opt In';

    if (statusPill) {
      if (active) {
        setPill(statusPill, 'Active · Earning Receipts', 'is-sage');
      } else if (optIn) {
        setPill(statusPill, `Paused · ${netMode}`, 'is-warn');
      } else {
        setPill(statusPill, 'Off', 'is-neutral');
      }
    }

    if (lockNotice) {
      const showLock = optIn && !active;
      lockNotice.hidden = !showLock;
      if (showLock && lockText) {
        lockText.textContent = `Opt-in is saved, but leaderboard receipts stay strictly paused while network_mode="${netMode}" or relay_mode="${relayMode}". Switch to internet_mesh + relay=default to activate.`;
      }
    }

    if (activeStrip) {
      activeStrip.hidden = !active;
      if (active) {
        const lid = lb?.seeder_lid || '—';
        if ($('lb-callsign')) $('lb-callsign').textContent = lb?.callsign || '—';
        if ($('lb-seeder-lid')) {
          $('lb-seeder-lid').textContent = lid;
          $('lb-seeder-lid').dataset.fullLid = lid === '—' ? '' : lid;
        }
        const pending = Number(lb?.pending_receipts || 0);
        const maxPending = Number(lb?.max_pending_receipts || 4096);
        if ($('lb-pending-receipts')) $('lb-pending-receipts').textContent = `${pending} / ${maxPending}`;
        const handleInput = $('lb-claim-handle');
        if (handleInput && !handleInput.value && lb?.callsign) {
          handleInput.placeholder = lb.callsign.toLowerCase().replace(/[^a-z0-9_-]/g, '_').slice(0, 32);
        }
      }
    }
  }

  function bindLeaderboard() {
    $('leaderboard-toggle-btn')?.addEventListener('click', async () => {
      const btn = $('leaderboard-toggle-btn');
      const fb = $('leaderboard-feedback');
      clearFeedback(fb);
      const current = btn?.getAttribute('aria-checked') === 'true';
      const next = !current;
      if (btn) btn.disabled = true;
      try {
        const res = await apiFetch('/config/policy', {
          method: 'PUT',
          body: JSON.stringify({ leaderboard_opt_in: next }),
        });
        state.mutationEpoch += 1;
        if (!state.config) state.config = {};
        if (res?.policy) state.config.policy = res.policy;
        if (res?.effective_policy) state.config.effective_policy = res.effective_policy;
        await refreshAll({ forceForms: false, afterMutation: true });
        showFeedback(
          fb,
          next
            ? (state.leaderboard?.active
              ? 'Leaderboard opt-in enabled and active.'
              : 'Leaderboard opt-in saved (paused until internet_mesh + relay=default).')
            : 'Leaderboard disabled. No receipts will be sent.',
          false
        );
      } catch (err) {
        showFeedback(fb, err.message || 'Failed to update leaderboard opt-in.', true);
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    $('lb-copy-lid-btn')?.addEventListener('click', () => {
      const lid = $('lb-seeder-lid')?.dataset.fullLid || '';
      if (lid) void copyText(lid, $('lb-copy-lid-btn'));
    });

    $('lb-flush-btn')?.addEventListener('click', async () => {
      const btn = $('lb-flush-btn');
      const fb = $('leaderboard-feedback');
      clearFeedback(fb);
      if (btn) btn.disabled = true;
      try {
        const res = await leaderboardApiFetch('/receipts/flush', {
          method: 'POST',
          body: JSON.stringify({}),
        });
        await refreshAll({ forceForms: false, afterMutation: true });
        showFeedback(fb, `Flushed ${res?.sent ?? 0} receipt(s) (${res?.accepted ?? 0} accepted).`, false);
      } catch (err) {
        showFeedback(fb, err.message || 'Receipt flush unavailable.', true);
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    $('lb-gen-nonce-btn')?.addEventListener('click', () => {
      const input = $('lb-claim-nonce');
      if (!input) return;
      const bytes = new Uint8Array(16);
      if (window.crypto?.getRandomValues) window.crypto.getRandomValues(bytes);
      else for (let i = 0; i < 16; i += 1) bytes[i] = Math.floor(Math.random() * 256);
      input.value = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
    });

    $('lb-claim-form')?.addEventListener('submit', async (e) => {
      e.preventDefault();
      const fb = $('leaderboard-feedback');
      const out = $('lb-claim-output');
      const btn = $('lb-claim-submit-btn');
      clearFeedback(fb);
      if (out) out.hidden = true;
      const handle = ($('lb-claim-handle')?.value || '').trim();
      const nonce = ($('lb-claim-nonce')?.value || '').trim();
      if (!nonce) {
        showFeedback(fb, 'Enter or generate a verification nonce before signing.', true);
        return;
      }
      if (btn) btn.disabled = true;
      try {
        const payload = { nonce };
        if (handle) payload.handle = handle;
        const res = await leaderboardApiFetch('/claim-sign', {
          method: 'POST',
          body: JSON.stringify(payload),
        });
        if (out) {
          out.textContent = JSON.stringify(res, null, 2);
          out.hidden = false;
        }
        showFeedback(fb, `Signed handle claim for "${res?.handle || handle}" with isolated leaderboard key.`, false);
      } catch (err) {
        showFeedback(fb, err.message || 'Failed to sign handle claim.', true);
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    renderLeaderboard();
  }

  // ---------- Init ----------
  bindTooltips();
  bindConsoleNavHighlight();
  bindViewSwitch();
  bindBasicSetup();
  bindLeaderboard();
  bindWorkbenchTabs();
  bindForms();
  bindPackFileTool();
  bindGarminExportWidget();
  bindGlobalActions();
  bindAuthAndQrModals();
  checkAuthStatus();
})();
