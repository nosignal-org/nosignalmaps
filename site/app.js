(() => {
  // Interactive split-slider comparators (pointer + keyboard)
  document.querySelectorAll('[data-split-stage]').forEach((stage) => {
    const handle = stage.querySelector('.compare-handle');
    if (!handle) return;

    let pct = 50;
    const setPct = (nextPct) => {
      pct = Math.max(4, Math.min(96, nextPct));
      stage.style.setProperty('--split', `${pct}%`);
      handle.setAttribute('aria-valuenow', String(Math.round(pct)));
    };

    const updateFromClientX = (clientX) => {
      const rect = stage.getBoundingClientRect();
      if (rect.width <= 0) return;
      setPct(((clientX - rect.left) / rect.width) * 100);
    };

    let dragging = false;
    stage.addEventListener('pointerdown', (e) => {
      dragging = true;
      stage.setPointerCapture?.(e.pointerId);
      updateFromClientX(e.clientX);
    });
    stage.addEventListener('pointermove', (e) => {
      if (!dragging) return;
      updateFromClientX(e.clientX);
    });
    const endDrag = () => { dragging = false; };
    stage.addEventListener('pointerup', endDrag);
    stage.addEventListener('pointercancel', endDrag);

    handle.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowLeft') { e.preventDefault(); setPct(pct - 4); }
      else if (e.key === 'ArrowRight') { e.preventDefault(); setPct(pct + 4); }
      else if (e.key === 'Home') { e.preventDefault(); setPct(6); }
      else if (e.key === 'End') { e.preventDefault(); setPct(94); }
    });
  });

  // Copyable command buttons
  document.querySelectorAll('[data-copy-target]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const id = btn.getAttribute('data-copy-target');
      const pre = id ? document.getElementById(id) : null;
      if (!pre) return;
      const text = pre.textContent || '';
      try {
        await navigator.clipboard.writeText(text);
        const old = btn.textContent;
        btn.textContent = 'Copied';
        window.setTimeout(() => { btn.textContent = old; }, 1400);
      } catch {
        // Ignore clipboard errors in restricted contexts
      }
    });
  });

  // Storage & Ecosystem Calculator + PACE Bullseye Comparator (compare.html & storage.html)
  const calcRoot = document.getElementById('storage-calculator');
  const bullseyeRoot = document.getElementById('bullseye-comparator');
  if (!calcRoot && !bullseyeRoot) return;

  const humanSize = (bytes) => {
    if (bytes < 1_000_000) return `${(bytes / 1_000).toFixed(1)} KB`;
    if (bytes < 1_000_000_000) return `${(bytes / 1_000_000).toFixed(1)} MB`;
    if (bytes < 1_000_000_000_000) return `${(bytes / 1_000_000_000).toFixed(2)} GB`;
    return `${(bytes / 1_000_000_000_000).toFixed(2)} TB`;
  };

  let model = null;
  let activeScale = 'state';
  let lidarPct = 20;
  let includeStreetzim = true;

  const scaleButtons = calcRoot ? Array.from(calcRoot.querySelectorAll('[data-scale-id]')) : [];
  const sliderLidar = document.getElementById('calc-lidar-pct');
  const outLidar = document.getElementById('calc-lidar-out');
  const chkStreetzim = document.getElementById('calc-include-streetzim');
  const barsContainer = document.getElementById('calc-bars');
  const summaryArea = document.getElementById('calc-area');
  const summaryTerrazim = document.getElementById('calc-terrazim-size');
  const summarySavings = document.getElementById('calc-savings-stock');
  const summarySavingsTrex = document.getElementById('calc-savings-trex');
  const summaryTrexBakes = document.getElementById('calc-trex-bakes');
  const breakdownEl = document.getElementById('calc-breakdown');

  const computeScenario = (scaleId, pct, withStreetzim) => {
    const s = model.scales[scaleId];
    const c = model.unit_constants;
    const bpk = c.bytes_per_km2;
    const area = s.area_km2;

    const overviewBytes = Math.round(c.global_overview_bytes * s.overview_factor);
    const tier30m = overviewBytes + Math.round(area * bpk.z0_11_30m);
    const tier10m = Math.round(area * bpk.z12_13_10m);
    const tier1m = Math.round(area * (pct / 100.0) * bpk.z14_15_1m_lidar);
    const viewer = c.viewer_overhead_bytes;
    const streetzimAddon = withStreetzim ? s.streetzim_bytes : 0;
    const terrazimTotal = tier30m + tier10m + tier1m + viewer + streetzimAddon;

    const trexRawTiles = area * c.tiles_per_km2.z12_16;
    const bakesRequired = Math.max(
      1,
      Math.ceil(Math.max(trexRawTiles / c.trex_max_tiles_per_bake, area / c.trex_max_area_km2_per_bake))
    );
    const trexTotal = Math.round(area * bpk.trex_jpeg_z12_16);
    const stockRaster = Math.round(area * bpk.stock_atak_raster_z0_16);
    const stockDted2 = Math.max(85_000_000, Math.round(area * bpk.stock_atak_dted2));
    const stockTotal = stockRaster + stockDted2;
    const nomadTotal = s.nomad_pmtiles_bytes;
    const streetzimStandalone = s.streetzim_bytes;

    return {
      s,
      terrazimTotal,
      breakdown: { tier30m, tier10m, tier1m, viewer, streetzimAddon },
      trexTotal,
      bakesRequired,
      stockTotal,
      stockDted2,
      nomadTotal,
      streetzimStandalone,
    };
  };

  const renderCalculator = () => {
    if (!model || !calcRoot) return;
    const res = computeScenario(activeScale, lidarPct, includeStreetzim);

    scaleButtons.forEach((btn) => {
      btn.setAttribute('aria-pressed', btn.getAttribute('data-scale-id') === activeScale ? 'true' : 'false');
    });
    if (outLidar) outLidar.textContent = `${lidarPct}%`;

    const stockSavingsPct = ((1 - res.terrazimTotal / res.stockTotal) * 100).toFixed(1);
    const stockMult = (res.stockTotal / res.terrazimTotal).toFixed(1);
    const trexSavingsNum = (1 - res.terrazimTotal / res.trexTotal) * 100;
    const trexMult = (res.trexTotal / res.terrazimTotal).toFixed(1);

    if (summaryArea) summaryArea.textContent = `${res.s.area_km2.toLocaleString('en-US')} km²`;
    if (summaryTerrazim) summaryTerrazim.textContent = humanSize(res.terrazimTotal);
    if (summarySavings) {
      summarySavings.textContent = `${stockSavingsPct}% smaller (${stockMult}×)`;
    }
    if (summarySavingsTrex) {
      if (trexSavingsNum > 0.5) {
        summarySavingsTrex.textContent = `${trexSavingsNum.toFixed(1)}% smaller (${trexMult}×)`;
      } else {
        summarySavingsTrex.textContent = '1 bake · adds 1m 3D + OSM';
      }
    }
    if (summaryTrexBakes) {
      summaryTrexBakes.textContent = res.bakesRequired === 1
        ? '1 browser bake (vs 1 .zim)'
        : `${res.bakesRequired.toLocaleString('en-US')} bakes → 1 .zim`;
    }

    if (breakdownEl) {
      const b = res.breakdown;
      breakdownEl.textContent =
        `Breakdown: 30m Base ${humanSize(b.tier30m)} · 10m CONUS ${humanSize(b.tier10m)} · ` +
        `1m LiDAR (${lidarPct}%) ${humanSize(b.tier1m)} · Viewer/POIs ${humanSize(b.viewer)}` +
        (includeStreetzim ? ` · StreetZIM ${humanSize(b.streetzimAddon)}` : ' · StreetZIM Off');
    }

    const trexSavedPct = ((1 - res.terrazimTotal / res.trexTotal) * 100).toFixed(1);
    const rows = [
      {
        name: includeStreetzim ? 'NoSignalMaps (Terrain + StreetZIM)' : 'NoSignalMaps (Terrain + POIs)',
        sub: `${lidarPct}% 1m LiDAR + 10m/30m + 3D/LOS + ATAK Baker`,
        bytes: res.terrazimTotal,
        cls: 'is-terrazim',
        rowCls: 'is-terrazim-row',
        delta: 'Baseline (1m 3D + LOS)',
        deltaCls: '',
      },
      {
        name: 'T.REX Map Server (ATAK JPEG Bake)',
        sub: `${res.bakesRequired.toLocaleString('en-US')} bake(s) · 40k-tile cap per bake · frozen layers`,
        bytes: res.trexTotal,
        cls: '',
        rowCls: '',
        delta: trexSavingsNum > 0.5
          ? `${trexSavedPct}% saved (${trexMult}× larger)`
          : 'Frozen JPEG (no 3D/LOS)',
        deltaCls: trexSavingsNum > 0.5 ? '' : 'is-warn',
      },
      {
        name: 'Stock ATAK (Raster MBTiles + DTED-2)',
        sub: `Includes ${humanSize(res.stockDted2)} bare 30m DTED-2`,
        bytes: res.stockTotal,
        cls: '',
        rowCls: '',
        delta: `${stockSavingsPct}% saved (${stockMult}× larger)`,
        deltaCls: '',
      },
      {
        name: 'StreetZIM Standalone',
        sub: 'OSM vectors + 30m DEM only (no 1m LiDAR)',
        bytes: res.streetzimStandalone,
        cls: '',
        rowCls: '',
        delta: '30m DEM only (no 1m LiDAR)',
        deltaCls: 'is-muted',
      },
      {
        name: 'Project N.O.M.A.D. (/maps)',
        sub: 'Flat Protomaps vector streets (zero elevation)',
        bytes: res.nomadTotal,
        cls: 'is-nomad',
        rowCls: '',
        delta: 'Flat 2D streets · 0 elevation',
        deltaCls: 'is-warn',
      },
    ];

    const maxBytes = Math.max(...rows.map((r) => r.bytes), 1);
    if (barsContainer) {
      barsContainer.innerHTML = rows.map((r) => {
        const widthPct = Math.max(2, Math.round((r.bytes / maxBytes) * 100));
        return `
          <div class="bar-row ${r.rowCls}">
            <div class="bar-name">${r.name}<span class="bar-sub">${r.sub}</span></div>
            <div class="bar-track" aria-hidden="true">
              <div class="bar-fill ${r.cls}" style="width:${widthPct}%"></div>
            </div>
            <div class="bar-metrics">
              <div class="bar-value">${humanSize(r.bytes)}</div>
              <div class="bar-delta ${r.deltaCls}">${r.delta}</div>
            </div>
          </div>
        `;
      }).join('');
    }
  };

  scaleButtons.forEach((btn) => {
    btn.addEventListener('click', () => {
      const id = btn.getAttribute('data-scale-id');
      if (!id || !model?.scales?.[id]) return;
      activeScale = id;
      lidarPct = Math.round(model.scales[id].default_lidar_pct);
      if (sliderLidar) sliderLidar.value = String(lidarPct);
      renderCalculator();
    });
  });

  sliderLidar?.addEventListener('input', () => {
    lidarPct = Number(sliderLidar.value);
    renderCalculator();
  });

  chkStreetzim?.addEventListener('change', () => {
    includeStreetzim = Boolean(chkStreetzim.checked);
    renderCalculator();
  });

  // PACE Multi-Location Bullseye vs. Uniform Comparator
  let paceCount = 1;
  let bullseyeImagery = true;
  let bullseyeStreetzim = true;

  const paceButtons = bullseyeRoot ? Array.from(bullseyeRoot.querySelectorAll('[data-pace-count]')) : [];
  const chkBullseyeImagery = document.getElementById('bullseye-include-imagery');
  const chkBullseyeStreetzim = document.getElementById('bullseye-include-streetzim');
  const bullseyeTotalEl = document.getElementById('bullseye-total-size');
  const bullseyeUniformEl = document.getElementById('bullseye-uniform-size');
  const bullseyeSavingsEl = document.getElementById('bullseye-savings');
  const bullseyeAreaEl = document.getElementById('bullseye-area');
  const bullseyeBarsEl = document.getElementById('bullseye-bars');
  const bullseyeRingsEl = document.getElementById('bullseye-rings');

  const tilesPerKm2 = (z) => {
    const earthKm = 40075.016686;
    const cosLat = Math.cos((38.0 * Math.PI) / 180.0);
    const tileW = (earthKm * cosLat) / (2 ** z);
    return 1.0 / (tileW * tileW);
  };

  const computeBullseye = (nSites, withImagery, withStreetzim) => {
    const bpt = model.unit_constants.bytes_per_tile;
    const mileKm = 1.609344;
    const imageryBpt = 24_000.0;
    const trailsNhdPerSite = 6_000_000;
    const streetzimPerKm2 = 2_000_000_000 / 150_000.0;

    const area1 = Math.PI * (1 * mileKm) ** 2;
    const area5 = Math.PI * (5 * mileKm) ** 2;
    const area25 = Math.PI * (25 * mileKm) ** 2;
    const area100 = Math.PI * (100 * mileKm) ** 2;

    const r1Terrain = area1 * (tilesPerKm2(15) + tilesPerKm2(16)) * bpt.z15_1m;
    const r1Img = withImagery ? area1 * (tilesPerKm2(18) + tilesPerKm2(19)) * imageryBpt : 0;

    const r5Terrain = area5 * (tilesPerKm2(14) + tilesPerKm2(15)) * bpt.z14_1m;
    const r5Img = withImagery ? area5 * tilesPerKm2(17) * imageryBpt : 0;

    const r25Terrain = area25 * (tilesPerKm2(12) * bpt.z12_10m + tilesPerKm2(13) * bpt.z13_10m);
    const r25Vec = withStreetzim ? trailsNhdPerSite : 0;

    const dZ8_11 = tilesPerKm2(8) + tilesPerKm2(9) + tilesPerKm2(10) + tilesPerKm2(11);
    const r100Terrain = area100 * dZ8_11 * bpt.z0_11_30m;
    const r100Vec = withStreetzim ? area100 * streetzimPerKm2 : 0;

    const rings = [
      {
        badge: '1 mi',
        title: 'Core AOI',
        desc: withImagery ? '1m LiDAR (z15–16) + 30cm NAIP (z18–19)' : '1m LiDAR (z15–16)',
        areaKm2: Math.round(area1 * nSites * 10) / 10,
        bytes: Math.round((r1Terrain + r1Img) * nSites),
      },
      {
        badge: '5 mi',
        title: 'Inner Ring',
        desc: withImagery ? '1m LiDAR (z14–15) + 60cm NAIP (z17)' : '1m LiDAR (z14–15)',
        areaKm2: Math.round(area5 * nSites),
        bytes: Math.round((r5Terrain + r5Img) * nSites),
      },
      {
        badge: '25 mi',
        title: 'Operational Ring',
        desc: withStreetzim ? '10m Terrain (z12–13) + Trails & NHD' : '10m Terrain (z12–13)',
        areaKm2: Math.round(area25 * nSites),
        bytes: Math.round((r25Terrain + r25Vec) * nSites),
      },
      {
        badge: '100 mi',
        title: 'Regional Surround',
        desc: withStreetzim ? '30m Terrain (z8–11) + StreetZIM' : '30m Terrain (z8–11)',
        areaKm2: Math.round(area100 * nSites),
        bytes: Math.round((r100Terrain + r100Vec) * nSites),
      },
    ];

    const bullseyeBytes = rings.reduce((acc, r) => acc + r.bytes, 0);
    const totalKm2 = area100 * nSites;
    const uniformTerrain = Math.round(
      totalKm2 * (
        dZ8_11 * bpt.z0_11_30m
        + tilesPerKm2(12) * bpt.z12_10m
        + tilesPerKm2(13) * bpt.z13_10m
        + (tilesPerKm2(14) + tilesPerKm2(15) + tilesPerKm2(16)) * bpt.z15_1m
      ) + (withStreetzim ? totalKm2 * streetzimPerKm2 : 0)
    );
    const uniformImagery = withImagery
      ? Math.round(totalKm2 * (tilesPerKm2(17) + tilesPerKm2(18) + tilesPerKm2(19)) * imageryBpt)
      : 0;
    const uniformBytes = uniformTerrain + uniformImagery;

    return {
      nSites,
      totalKm2: Math.round(totalKm2),
      rings,
      bullseyeBytes,
      uniformTerrain,
      uniformBytes,
    };
  };

  const renderBullseye = () => {
    if (!model || !bullseyeRoot) return;
    const res = computeBullseye(paceCount, bullseyeImagery, bullseyeStreetzim);

    paceButtons.forEach((btn) => {
      btn.setAttribute('aria-pressed', Number(btn.getAttribute('data-pace-count')) === paceCount ? 'true' : 'false');
    });

    const savedPct = ((1 - res.bullseyeBytes / res.uniformBytes) * 100).toFixed(2);
    const mult = (res.uniformBytes / Math.max(1, res.bullseyeBytes)).toFixed(1);

    if (bullseyeTotalEl) bullseyeTotalEl.textContent = humanSize(res.bullseyeBytes);
    if (bullseyeUniformEl) bullseyeUniformEl.textContent = humanSize(res.uniformBytes);
    if (bullseyeSavingsEl) bullseyeSavingsEl.textContent = `${savedPct}% smaller (${mult}×)`;
    if (bullseyeAreaEl) bullseyeAreaEl.textContent = `${res.totalKm2.toLocaleString('en-US')} km²`;

    const paceLabel = ['Primary', 'Primary + Alt', 'P + A + Contingency', 'Full PACE (4 Sites)'][paceCount - 1];
    const barRows = [
      {
        name: `PACE Bullseye (${paceLabel})`,
        sub: 'Concentric 1 / 5 / 25 / 100 mi rings · 0 pre-baked hillshades',
        bytes: res.bullseyeBytes,
        cls: 'is-terrazim',
        rowCls: 'is-terrazim-row',
        delta: `${savedPct}% saved (${mult}× smaller)`,
        deltaCls: '',
      },
      {
        name: 'Uniform 1m LiDAR + 10m/30m Terrain',
        sub: `Full ${res.totalKm2.toLocaleString('en-US')} km² at uniform 1m LiDAR (z14–16)`,
        bytes: res.uniformTerrain,
        cls: 'is-nomad',
        rowCls: '',
        delta: `${((1 - res.bullseyeBytes / res.uniformTerrain) * 100).toFixed(1)}% saved vs uniform terrain`,
        deltaCls: 'is-muted',
      },
      {
        name: bullseyeImagery
          ? 'Uniform Full-Res (1m LiDAR + 30cm Imagery)'
          : 'Uniform Full-Res Baseline',
        sub: bullseyeImagery
          ? `Full ${res.totalKm2.toLocaleString('en-US')} km² at z17–19 NAIP + z14–16 LiDAR`
          : `Full ${res.totalKm2.toLocaleString('en-US')} km² uniform coverage`,
        bytes: res.uniformBytes,
        cls: '',
        rowCls: '',
        delta: `${mult}× larger than Bullseye`,
        deltaCls: 'is-warn',
      },
    ];

    if (bullseyeBarsEl) {
      const maxB = Math.max(...barRows.map((r) => r.bytes), 1);
      bullseyeBarsEl.innerHTML = barRows.map((r) => {
        const wPct = Math.max(2, Math.round((r.bytes / maxB) * 100));
        return `
          <div class="bar-row ${r.rowCls}">
            <div class="bar-name">${r.name}<span class="bar-sub">${r.sub}</span></div>
            <div class="bar-track" aria-hidden="true">
              <div class="bar-fill ${r.cls}" style="width:${wPct}%"></div>
            </div>
            <div class="bar-metrics">
              <div class="bar-value">${humanSize(r.bytes)}</div>
              <div class="bar-delta ${r.deltaCls}">${r.delta}</div>
            </div>
          </div>
        `;
      }).join('');
    }

    if (bullseyeRingsEl) {
      bullseyeRingsEl.innerHTML = res.rings.map((ring) => `
        <div class="bullseye-ring-card">
          <div class="bullseye-ring-top">
            <span class="ring-badge">${ring.badge}</span>
            <span class="ring-size">${humanSize(ring.bytes)}</span>
          </div>
          <div class="bullseye-ring-title">${ring.title}</div>
          <div class="bullseye-ring-meta">${ring.desc}<br>${ring.areaKm2.toLocaleString('en-US')} km²</div>
        </div>
      `).join('');
    }
  };

  paceButtons.forEach((btn) => {
    btn.addEventListener('click', () => {
      const cnt = Number(btn.getAttribute('data-pace-count'));
      if (cnt >= 1 && cnt <= 4) {
        paceCount = cnt;
        renderBullseye();
      }
    });
  });

  chkBullseyeImagery?.addEventListener('change', () => {
    bullseyeImagery = Boolean(chkBullseyeImagery.checked);
    renderBullseye();
  });

  chkBullseyeStreetzim?.addEventListener('change', () => {
    bullseyeStreetzim = Boolean(chkBullseyeStreetzim.checked);
    renderBullseye();
  });

  fetch('data/storage_estimates.json')
    .then((resp) => resp.json())
    .then((json) => {
      model = json;
      renderCalculator();
      renderBullseye();
    })
    .catch(() => {
      if (barsContainer) {
        barsContainer.textContent = 'Unable to load storage_estimates.json.';
      }
      if (bullseyeBarsEl) {
        bullseyeBarsEl.textContent = 'Unable to load storage_estimates.json.';
      }
    });
})();
