import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import {
  IMAGERY_RANK_COASTAL_UHD,
  IMAGERY_RANK_LAND_UHD,
  IMAGERY_RANK_REGIONAL,
  parseImagerySiblingConfig,
  resolveImageryAttribution,
  resolveImageryLayerRank,
} from '../src/tools/imagery_bridge';
import {
  buildFsr1EasuFragmentShader,
  buildFsr1RcasFragmentShader,
  buildRasterBlendMode,
  Fsr1OverzoomLayer,
  resolveDayPansharpenPaint,
  shouldActivateFsr1,
} from '../src/shaders/gpu_relief_layer';

test('parseImagerySiblingConfig parses terrazim.imagery-config.v2 fields and preserves v1 backwards compatibility', () => {
  const v2Coastal = parseImagerySiblingConfig(
    {
      schema: 'terrazim.imagery-config.v2',
      title: 'FL Keys + Miami Coastal UHD',
      layerKind: 'imagery',
      layerType: 'imagery-coastal-uhd',
      tier: 'coastal-uhd',
      priorityRank: 31,
      dedupOwner: 'coastal',
      license: 'Public-Domain',
      commercialUseAllowed: true,
      minZoom: 14,
      maxZoom: 18,
      bounds: [-81.9, 24.4, -80.1, 25.95],
      uhdCoverageBoxes: [
        [-81.85, 24.5, -81.7, 24.6],
        [-80.22, 25.74, -80.1, 25.82],
      ],
      uhd: {
        minZoom: 15,
        maxZoom: 18,
        tileCount: 4200,
        zoomBounds: {
          '15': [-81.9, 24.4, -80.1, 25.95],
          '18': [-81.82, 24.54, -81.77, 24.57],
        },
        source: 'USDA NAIP / NOAA NGS',
      },
      counts: { eox_tiles: 0, usgs_tiles: 4200, total_tiles: 4200 },
    },
    { configUrl: 'http://127.0.0.1:8080/content/nosignal_imagery_coastal_fl_keys/map-config.json' },
  );

  assert.equal(v2Coastal.schema, 'terrazim.imagery-config.v2');
  assert.equal(v2Coastal.tier, 'coastal-uhd');
  assert.equal(v2Coastal.layerType, 'imagery-coastal-uhd');
  assert.equal(v2Coastal.priorityRank, 31);
  assert.equal(v2Coastal.dedupOwner, 'coastal');
  assert.equal(v2Coastal.license, 'Public-Domain');
  assert.equal(v2Coastal.commercialUseAllowed, true);
  assert.equal(v2Coastal.maxZoom, 18);
  assert.equal(v2Coastal.uhdMaxZoom, 18);
  assert.equal(v2Coastal.uhdCoverageBoxes.length, 2);
  assert.equal(v2Coastal.uhdLayers.length, 2);
  assert.match(v2Coastal.attribution, /Public-Domain/);
  assert.doesNotMatch(v2Coastal.attribution, /EOX/i);

  // Legacy v1 archive (missing all v2 fields)
  const v1 = parseImagerySiblingConfig(
    {
      title: 'Legacy Sierra Imagery',
      minZoom: 0,
      maxZoom: 15,
      bounds: [-120.0, 37.5, -119.0, 38.2],
      counts: { eox_tiles: 1000, usgs_tiles: 500 },
    },
    { configUrl: 'http://127.0.0.1:8080/content/terrazim_imagery_sierra/map-config.json' },
  );
  assert.equal(v1.tier, null);
  assert.equal(v1.layerType, null);
  assert.equal(v1.priorityRank, IMAGERY_RANK_LAND_UHD);
  assert.equal(v1.dedupOwner, null);
  assert.equal(v1.license, null);
  assert.equal(v1.commercialUseAllowed, null);
  assert.deepEqual(v1.uhdCoverageBoxes, []);
  assert.match(v1.attribution, /CC-BY-NC-SA 4\.0/);
  assert.doesNotMatch(v1.attribution, /\(CC-BY 4\.0\)/);

  // Explicit snake_case aliases
  const v2LandSnake = parseImagerySiblingConfig(
    {
      layer_type: 'imagery-land-uhd',
      priority_rank: 30,
      dedup_owner: 'land',
      commercial_use_allowed: true,
      uhd_coverage_boxes: [[-80.4, 25.6, -80.2, 25.9]],
      license: 'Public-Domain',
      counts: { eox_tiles: 0, usgs_tiles: 800 },
    },
    { configUrl: 'http://127.0.0.1:8080/content/nosignal_imagery_uhd_miami_dade/map-config.json' },
  );
  assert.equal(v2LandSnake.tier, 'land-uhd');
  assert.equal(v2LandSnake.priorityRank, 30);
  assert.equal(v2LandSnake.dedupOwner, 'land');
  assert.equal(v2LandSnake.commercialUseAllowed, true);
  assert.equal(v2LandSnake.uhdCoverageBoxes.length, 1);
});

test('resolveImageryLayerRank enforces explicit 28 / 30 / 31 stacking order', () => {
  assert.equal(resolveImageryLayerRank({ layerType: 'imagery-regional' }), IMAGERY_RANK_REGIONAL);
  assert.equal(resolveImageryLayerRank({ tier: 'land-uhd' }), IMAGERY_RANK_LAND_UHD);
  assert.equal(resolveImageryLayerRank({ tier: 'coastal-uhd' }), IMAGERY_RANK_COASTAL_UHD);
  assert.equal(resolveImageryLayerRank({ priorityRank: 31, tier: 'land-uhd' }), 31);
  assert.equal(resolveImageryLayerRank({ layerId: 'terrazim-imagery-layer-coastal-fl' }), 31);
  assert.equal(resolveImageryLayerRank({ layerId: 'terrazim-imagery-layer-regional-us' }), 28);
  assert.equal(resolveImageryLayerRank({ layerId: 'terrazim-imagery-layer-legacy' }), 30);
  assert.ok(IMAGERY_RANK_REGIONAL < IMAGERY_RANK_LAND_UHD);
  assert.ok(IMAGERY_RANK_LAND_UHD < IMAGERY_RANK_COASTAL_UHD);
});

test('resolveImageryAttribution never falls back to stale CC-BY 4.0 for EOX S2', () => {
  const eoxOnly = resolveImageryAttribution({ counts: { eox_tiles: 200, usgs_tiles: 0 } });
  assert.match(eoxOnly, /CC-BY-NC-SA 4\.0/);
  assert.doesNotMatch(eoxOnly, /\(CC-BY 4\.0\)/);

  const naipOnly = resolveImageryAttribution({
    license: 'Public-Domain',
    counts: { eox_tiles: 0, usgs_tiles: 500 },
  });
  assert.match(naipOnly, /Public-Domain/);
  assert.doesNotMatch(naipOnly, /EOX/i);

  const explicit = resolveImageryAttribution({ attribution: 'Custom Source Attribution (CC0)' });
  assert.equal(explicit, 'Custom Source Attribution (CC0)');
});

test('day-mode multiply relief pansharpening and FSR 1 auto-overzoom behave correctly', () => {
  assert.equal(buildRasterBlendMode('day', 'imagery'), 'normal');
  assert.equal(buildRasterBlendMode('day', 'imagery', { pansharpen: true }), 'multiply');
  assert.equal(buildRasterBlendMode('day', 'relief', { pansharpen: true }), 'multiply');
  assert.equal(buildRasterBlendMode('dim-night', 'relief', { pansharpen: true }), 'luminosity');

  const dayOff = resolveDayPansharpenPaint({
    themeMode: 'day',
    dayPansharpen: false,
    baseImageryOpacity: 0.85,
  });
  assert.equal(dayOff.blendMode, 'normal');
  assert.equal(dayOff.reliefVisible, false);

  const dayOn = resolveDayPansharpenPaint({
    themeMode: 'day',
    dayPansharpen: true,
    strength: 0.7,
    baseImageryOpacity: 0.9,
  });
  assert.equal(dayOn.blendMode, 'multiply');
  assert.equal(dayOn.reliefVisible, true);
  assert.equal(dayOn.reliefOpacity, 0.7);

  // FSR 1 auto-overzoom activation
  assert.equal(shouldActivateFsr1({ enabled: false, zoom: 18.5, activeImageryMaxZoom: 17 }).active, false);
  assert.equal(shouldActivateFsr1({ enabled: true, zoom: 16.0, activeImageryMaxZoom: 17 }).active, false);
  assert.equal(shouldActivateFsr1({ enabled: true, zoom: 17.0, activeImageryMaxZoom: 17 }).active, false);
  const over = shouldActivateFsr1({ enabled: true, zoom: 18.0, activeImageryMaxZoom: 17 });
  assert.equal(over.active, true);
  assert.equal(over.scale, 2.0);
  assert.ok(over.sharpness > 0 && over.sharpness < 1.2);

  const fsrLayer = new Fsr1OverzoomLayer('terrazim-imagery-fsr1-layer', true);
  fsrLayer.setImageryVisible(true);
  assert.equal(fsrLayer.updateForZoom(17.0, 17).active, false);
  assert.equal(fsrLayer.updateForZoom(18.0, 17).active, true);
  assert.equal(fsrLayer.setImageryVisible(false).active, false);
  assert.equal(fsrLayer.setImageryVisible(true).active, true);
  assert.equal(fsrLayer.updateForZoom(16.5, 17).active, false);

  // Safari/WKWebView safety preserved
  assert.match(buildFsr1EasuFragmentShader(), /texelFetch\(/);
  assert.doesNotMatch(buildFsr1EasuFragmentShader(), /textureGather/);
  assert.match(buildFsr1RcasFragmentShader(), /texelFetch\(/);
  assert.doesNotMatch(buildFsr1RcasFragmentShader(), /textureGather/);
});

test('main.ts lifts Math.min(15, ...) imagery cap and splits imagery z-order ranks', () => {
  const mainSrc = readFileSync(resolve(process.cwd(), 'src/main.ts'), 'utf8');
  assert.doesNotMatch(mainSrc, /maxzoom:\s*Math\.min\(15,/);
  assert.match(mainSrc, /resolveImageryLayerRank/);
  assert.match(mainSrc, /terrazim-imagery-fsr1-layer/);
  assert.match(mainSrc, /if \(id === 'terrazim-marine-relief-layer'\) return 5[01];/);
  assert.match(mainSrc, /map\.on\('zoom'/);
});
