"""Offline Playwright E2E, visual, accessibility, and RF numeric verification for HAM-UI."""

from __future__ import annotations

import http.server
import json
import os
from pathlib import Path
import socket
import socketserver
import subprocess
import threading
from typing import Any
from urllib.parse import urlparse

import libzim.reader
from playwright.sync_api import Page, Route, sync_playwright
import pytest

from terrazim.zim.ham_pack import pack_ham_ui_zim

REPO_ROOT = Path(__file__).resolve().parents[1]
VIEWER_DIR = REPO_ROOT / "viewer"
VIEWER_DIST_HAM_DIR = VIEWER_DIR / "dist-ham"
HAM_PROFILE_PATH = VIEWER_DIR / "src" / "ui_profiles" / "ham_field.json"
HAM_TS_DIR = VIEWER_DIR / "src" / "tools" / "ham"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _serve_zim_ui_and_callsigns(zim_path: Path):
    """Serve extracted entries from nosignal_ui_ham.zim + synthetic callsign shard over loopback."""
    archive = libzim.reader.Archive(zim_path)
    entries: dict[str, tuple[str, bytes]] = {}
    for i in range(archive.all_entry_count):
        e = archive.get_entry_by_id(i)
        if e.is_redirect:
            continue
        item = e.get_item()
        entries[e.path.lstrip("/")] = (item.mimetype or "application/octet-stream", bytes(item.content))

    # Add sibling pure-ZIM callsign catalog + shard for offline lookup verification
    entries["api/catalog.json"] = (
        "application/json",
        json.dumps(
            {
                "packs": [
                    {
                        "filename": "ham_callsigns_na.zim",
                        "layer_kind": "ham",
                        "content_base": "/ham_calls/",
                        "data_only": True,
                    }
                ]
            }
        ).encode("utf-8"),
    )
    entries["ham_calls/map-config.json"] = (
        "application/json",
        json.dumps(
            {
                "schema": "openmapzim.ham-config.v1",
                "layerKind": "ham",
                "packTier": "ham_callsigns",
                "dataOnly": True,
                "sources": {"hamCallsigns": "uls/{c0}/{c1}{c2}.json"},
            }
        ).encode("utf-8"),
    )
    entries["catalog/v2/entries"] = (
        "application/atom+xml",
        b'<?xml version="1.0" encoding="utf-8"?><feed xmlns="http://www.w3.org/2005/Atom"></feed>',
    )
    entries["ham_calls/index/stations.json"] = ("application/json", b'{"stations":[]}')
    entries["ham_calls/satellites/amateur.json"] = ("application/json", b'{"satellites":[]}')
    entries["favicon.ico"] = ("image/x-icon", b"")
    entries["ham_calls/uls/W/1A.json"] = (
        "application/json",
        json.dumps(
            {
                "prefix": "uls/W/1A.json",
                "records": [
                    {
                        "callsign": "W1AW",
                        "country": "US",
                        "name": "ARRL Headquarters",
                        "license_class": "E",
                        "city": "Newington",
                        "state": "CT",
                    }
                ],
            }
        ).encode("utf-8"),
    )
    entries["ham_calls/uls/K/6_.json"] = (
        "application/json",
        json.dumps(
            {
                "prefix": "uls/K/6_.json",
                "records": [
                    {
                        "callsign": "K6TEST",
                        "country": "US",
                        "name": "Sierra Two-Char Test",
                        "license_class": "G",
                        "city": "Yosemite",
                        "state": "CA",
                    }
                ],
            }
        ).encode("utf-8"),
    )
    entries["ham_calls/uls/W/6K.json"] = (
        "application/json",
        json.dumps(
            {
                "prefix": "uls/W/6K.json",
                "records": [
                    {
                        "callsign": "W6/K1A",
                        "country": "US",
                        "name": "Portable Slash Test",
                        "license_class": "E",
                        "city": "Bishop",
                        "state": "CA",
                    }
                ],
            }
        ).encode("utf-8"),
    )

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            req_path = urlparse(self.path).path.lstrip("/")
            if not req_path or req_path == "ham.html":
                req_path = "index.html"
            hit = entries.get(req_path)
            if hit is None:
                self.send_response(404)
                self.end_headers()
                return
            mime, data = hit
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    port = _free_port()
    srv = _ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{port}"


def test_ham_ts_math_and_3d_fresnel_layer_numeric_gates(tmp_path: Path) -> None:
    esbuild = VIEWER_DIR / "node_modules" / ".bin" / "esbuild"
    assert esbuild.is_file(), "esbuild must be installed in viewer/node_modules"

    # V13: Minified size delta of rf_fresnel_3d_layer.ts (< 10 KB)
    fresnel_min = tmp_path / "rf_fresnel_3d_layer.min.mjs"
    res_min = subprocess.run(
        [
            str(esbuild),
            str(HAM_TS_DIR / "rf_fresnel_3d_layer.ts"),
            "--bundle",
            "--minify",
            "--format=esm",
            "--external:maplibre-gl",
            f"--outfile={fresnel_min}",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert res_min.returncode == 0, res_min.stderr
    assert fresnel_min.stat().st_size < 10_240, (
        f"rf_fresnel_3d_layer minified size {fresnel_min.stat().st_size} B exceeds 10 KB"
    )

    # Bundle pure HAM TS modules with a lightweight MercatorCoordinate shim for Node 22 math tests
    shim_dir = tmp_path / "node_modules" / "maplibre-gl"
    shim_dir.mkdir(parents=True)
    (shim_dir / "package.json").write_text(
        json.dumps({"name": "maplibre-gl", "type": "module", "exports": "./index.mjs"}),
        encoding="utf-8",
    )
    (shim_dir / "index.mjs").write_text(
        """
export default {
  MercatorCoordinate: {
    fromLngLat([lng, lat], alt = 0) {
      const x = (180 + lng) / 360;
      const sin = Math.sin((lat * Math.PI) / 180);
      const y = 0.5 - (0.25 * Math.log((1 + sin) / (1 - sin))) / Math.PI;
      return { x, y, z: alt / 40075017 };
    }
  }
};
""",
        encoding="utf-8",
    )

    entry_ts = tmp_path / "ham_suite_entry.ts"
    entry_ts.write_text(
        f"""
export * from {json.dumps(str(HAM_TS_DIR / "maidenhead.ts"))};
export * from {json.dumps(str(REPO_ROOT / "viewer" / "src" / "tools" / "mgrs_wmm.ts"))};
export * from {json.dumps(str(HAM_TS_DIR / "rf_physics.ts"))};
export * from {json.dumps(str(HAM_TS_DIR / "rf_fresnel_3d_layer.ts"))};
export * from {json.dumps(str(HAM_TS_DIR / "horizon_mask.ts"))};
export * from {json.dumps(str(HAM_TS_DIR / "great_circle_greyline.ts"))};
export * from {json.dumps(str(HAM_TS_DIR / "rdf_foxhunt.ts"))};
export * from {json.dumps(str(HAM_TS_DIR / "sota_az.ts"))};
export * from {json.dumps(str(HAM_TS_DIR / "chirp_io.ts"))};
""",
        encoding="utf-8",
    )
    bundled_mjs = tmp_path / "ham_suite_bundle.mjs"
    res_bundle = subprocess.run(
        [
            str(esbuild),
            str(entry_ts),
            "--bundle",
            "--format=esm",
            "--platform=node",
            f"--outfile={bundled_mjs}",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert res_bundle.returncode == 0, res_bundle.stderr

    verify_mjs = tmp_path / "verify_ham_math.mjs"
    verify_mjs.write_text(
        f"""
import assert from 'node:assert/strict';
import * as ham from {json.dumps(str(bundled_mjs))};

// V1: Maidenhead 2/4/6/8/10 round-trip, antimeridian, off-center geodesic edge/4-corner <= 1.0 m, viewport grid <= 400
for (const len of [2, 4, 6, 8, 10]) {{
  const loc = ham.encodeMaidenhead(37.7459, -119.5332, len);
  assert.equal(loc.length, len);
  const dec = ham.decodeMaidenhead(loc);
  assert.ok(dec.lat >= dec.bounds[1] && dec.lat <= dec.bounds[3]);
  assert.ok(dec.lon >= dec.bounds[0] && dec.lon <= dec.bounds[2]);
}}
assert.equal(ham.encodeMaidenhead(0.0, 179.9999, 4).slice(0, 2), 'RJ');
assert.equal(ham.encodeMaidenhead(0.0, -179.9999, 4).slice(0, 2), 'AJ');
const offLat = 37.2412, offLon = -119.5123;
const offLoc = ham.encodeMaidenhead(offLat, offLon, 6);
const decOff = ham.decodeMaidenhead(offLoc);
const [bMinLon, bMinLat, bMaxLon, bMaxLat] = decOff.bounds;
const proxOff = ham.distanceToEdgesAndCorner(offLat, offLon, 6, 50);
const refNorthM = ham.geodesicDistanceM(offLon, offLat, offLon, bMaxLat);
const refSouthM = ham.geodesicDistanceM(offLon, offLat, offLon, bMinLat);
const refEastM = ham.geodesicDistanceM(offLon, offLat, bMaxLon, offLat);
const refWestM = ham.geodesicDistanceM(offLon, offLat, bMinLon, offLat);
const corners = [
  [bMinLon, bMinLat], [bMinLon, bMaxLat], [bMaxLon, bMinLat], [bMaxLon, bMaxLat],
];
const refCornerM = Math.min(...corners.map(([cLon, cLat]) => ham.geodesicDistanceM(offLon, offLat, cLon, cLat)));
assert.ok(Math.abs(proxOff.northM - refNorthM) <= 1.0);
assert.ok(Math.abs(proxOff.southM - refSouthM) <= 1.0);
assert.ok(Math.abs(proxOff.eastM - refEastM) <= 1.0);
assert.ok(Math.abs(proxOff.westM - refWestM) <= 1.0);
assert.ok(Math.abs(proxOff.nearestCornerM - refCornerM) <= 1.0);
const gridFc = ham.generateViewportGrid([-125, 25, -65, 50], 6);
assert.ok(gridFc.features.filter((f) => f.properties.kind === 'grid_line').length <= 400);

// V2: RF physics ITU-R P.526 +-0.5 dB, dual-site relay 100%, Reachable ranking, clutter delta
const fsplRef = 32.44 + 20 * Math.log10(146.0) + 20 * Math.log10(25.0);
assert.ok(Math.abs(ham.computeFsplDb(25.0, 146.0) - fsplRef) <= 0.05);
const f1 = ham.computeFirstFresnelRadiusM(10000, 10000, 146.0);
const f1Ref = 17.32 * Math.sqrt((10 * 10) / (0.146 * 20));
assert.ok(Math.abs(f1 - f1Ref) <= 0.5);
const jv0 = ham.computeSingleKnifeEdgeDb(0);
assert.ok(Math.abs(jv0 - 6.02) <= 0.15);
const jv1 = ham.computeSingleKnifeEdgeDb(1.0);
assert.ok(Math.abs(jv1 - 13.85) <= 0.5);
assert.equal(ham.computeClutterLossDb([], 146.0), 0);
assert.ok(ham.computeClutterLossDb([3, 3, 5], 906.875) > 2.0);

const a = new Uint8Array([1, 0, 1, 1, 0, 1]);
const b = new Uint8Array([1, 1, 0, 1, 0, 0]);
const relay = ham.intersectDualSiteViewsheds(a, b, 3, 2);
assert.equal(relay.mutualCount, 2);
assert.deepEqual(Array.from(relay.mask), [1, 0, 0, 1, 0, 0]);

const stations = [
  {{ id: 'blocked', name: 'Blocked St', kind: 'repeater', lat: 37.76, lon: -119.50, elevM: 1200, freqMhz: 146.52, source: 'hearham' }},
  {{ id: 'clear', name: 'Clear St', kind: 'repeater', lat: 37.742, lon: -119.575, elevM: 1400, freqMhz: 146.52, source: 'hearham' }},
];
const ranked = await ham.analyzeReachableStations(
  {{ observerLon: -119.585, observerLat: 37.738, observerAglM: 2, radiusKm: 50, freqMhz: 146.52 }},
  stations,
  (lonA, latA, lonB, latB, steps = 32) => Array.from({{ length: steps }}, (_, i) => {{
    const isBlocked = Math.abs(lonB - (-119.50)) < 0.005;
    if (isBlocked && i > 10 && i < 20) return 2600;
    return 1200;
  }}),
);
assert.equal(ranked[0].stationId, 'clear');
assert.equal(ranked[0].status, 'CLEAR');
assert.equal(ranked[1].stationId, 'blocked');
assert.equal(ranked[1].status, 'BLOCKED');

// V13: 3D Fresnel tube geometry parity (+-0.5 m over 20-120 km)
const geom = ham.buildFresnelTubeGeometry({{
  trueScaleLock: false,
  redLightOled: true,
  path: {{
    start: [-119.585, 37.738],
    end: [-119.0, 37.738],
    startGroundM: 1200,
    endGroundM: 1400,
    startAglM: 10,
    endAglM: 20,
    freqMhz: 146.52,
    kFactor: 4 / 3,
  }},
}}, 1.5);
const mid = geom.diagnostics.centerPoints[Math.floor(geom.diagnostics.centerPoints.length / 2)];
const dTotal = ham.haversineMeters([-119.585, 37.738], [-119.0, 37.738]);
const expectedBulge = ham.computeEarthBulgeM(dTotal * mid.frac, dTotal * (1 - mid.frac), 4 / 3);
const expectedWorldAlt = ((1210 * (1 - mid.frac) + 1420 * mid.frac) - expectedBulge) * 1.5;
assert.ok(Math.abs(mid.worldAltM - expectedWorldAlt) <= 0.5);

// V3: Horizon mask analytical cone slope +-0.1 deg + HFTA .PRO 72 radials & Gpredict .hrz
const w = 101, h = 101;
const hBounds = [-120.0, 37.0, -119.0, 38.0];
const coneGrid = new Float32Array(w * h);
const cLon = -119.5, cLat = 37.5;
const mLat = 111132.92, mLon = 111412.84 * Math.cos((cLat * Math.PI) / 180);
for (let y = 0; y < h; y++) {{
  const lat = hBounds[3] - (y / (h - 1)) * (hBounds[3] - hBounds[1]);
  for (let x = 0; x < w; x++) {{
    const lon = hBounds[0] + (x / (w - 1)) * (hBounds[2] - hBounds[0]);
    const dist = Math.hypot((lon - cLon) * mLon, (lat - cLat) * mLat);
    // Analytical 10 deg cone slope around observer
    coneGrid[y * w + x] = 1000 + dist * Math.tan((10 * Math.PI) / 180);
  }}
}}
const hRes = ham.computeHorizonMask({{
  grid: coneGrid, width: w, height: h, bounds: hBounds,
  obsLon: cLon, obsLat: cLat, obsHeightM: 0.5, maxRadiusM: 5000, azCount: 360, kFactor: 1e9,
}});
assert.ok(Math.abs(hRes.samples[90].elevDeg - 10.0) <= 0.15);
const hfta = ham.exportHftaPro(hRes.samples, hRes.obsElevM, 5, 'feet');
assert.equal(hfta.match(/^AZIMUTH /gm).length, 72);
const hrz = ham.exportGpredictHrz(hRes.samples);
assert.equal(hrz.trim().split('\\n').length, 360);

// V14: SGP4 1s reference curve comparison (stepSec=15 & 30 AOS/MAX/LOS within +-2.0 s) + ridge clipping + NCDXF 18-beacon clock
const tle1 = '1 25544U 98067A   26352.50000000  .00016717  00000-0  10270-3 0  9995';
const tle2 = '2 25544  51.6416 247.4627 0006703 130.5360 325.0288 15.72125391563537';
const satParsed = ham.parseTle(tle1, tle2);
const sgpObs = {{ lat: 37.74, lon: -119.58, elevM: 1200 }};
const flatMask = Array.from({{ length: 360 }}, (_, az) => ({{ azDeg: az, elevDeg: 0, distM: 10000, peakElevM: 1000 }}));
const mask5 = Array.from({{ length: 360 }}, (_, az) => ({{ azDeg: az, elevDeg: 5, distM: 10000, peakElevM: 1500 }}));
const ridgeMask = Array.from({{ length: 360 }}, (_, az) => ({{ azDeg: az, elevDeg: 25, distM: 10000, peakElevM: 5000 }}));

const startMs = new Date('2026-12-18T12:00:00Z').getTime();
const refPasses1s = [];
let inRef = false, refPts = [];
for (let s = 0; s <= 12 * 3600; s++) {{
  const look = ham.computeTopocentricLook(satParsed, new Date(startMs + s * 1000), sgpObs, 436.795);
  const mDeg = Math.max(0, ham.interpolateHorizonElevDeg(mask5, look.azDeg));
  if (look.elevDeg >= mDeg) {{
    inRef = true;
    refPts.push({{ s, elevDeg: look.elevDeg }});
  }} else if (inRef) {{
    const peak = refPts.reduce((a, b) => (b.elevDeg > a.elevDeg ? b : a));
    refPasses1s.push({{ aosS: refPts[0].s, maxS: peak.s, losS: refPts[refPts.length - 1].s }});
    inRef = false;
    refPts = [];
  }}
}}
assert.ok(refPasses1s.length > 0);

for (const stepSec of [15, 30]) {{
  const passes = ham.predictTerrainClippedPasses(tle1, tle2, sgpObs, mask5, '2026-12-18T12:00:00Z', 12, stepSec);
  assert.equal(passes.length, refPasses1s.length);
  for (let i = 0; i < passes.length; i++) {{
    const p = passes[i], r = refPasses1s[i];
    const aosErr = Math.abs((new Date(p.aosUtc).getTime() - startMs) / 1000 - r.aosS);
    const maxErr = Math.abs((new Date(p.maxUtc).getTime() - startMs) / 1000 - r.maxS);
    const losErr = Math.abs((new Date(p.losUtc).getTime() - startMs) / 1000 - r.losS);
    assert.ok(aosErr <= 2.0, `stepSec=${{stepSec}} pass ${{i}} AOS error ${{aosErr}}s > 2s`);
    assert.ok(maxErr <= 2.0, `stepSec=${{stepSec}} pass ${{i}} MAX error ${{maxErr}}s > 2s`);
    assert.ok(losErr <= 2.0, `stepSec=${{stepSec}} pass ${{i}} LOS error ${{losErr}}s > 2s`);
  }}
}}

const passesFlat = ham.predictTerrainClippedPasses(tle1, tle2, sgpObs, flatMask, '2026-12-18T12:00:00Z', 24, 15);
const passesRidge = ham.predictTerrainClippedPasses(tle1, tle2, sgpObs, ridgeMask, '2026-12-18T12:00:00Z', 24, 15);
const flatDur = passesFlat.reduce((s, p) => s + p.durationSec, 0);
const ridgeDur = passesRidge.reduce((s, p) => s + p.durationSec, 0);
assert.ok(ridgeDur < flatDur);

for (let slot = 0; slot < 18; slot++) {{
  const st = ham.getActiveNcdxfBeacon(slot * 10_000 + 3_000);
  assert.equal(st.slotIndex, slot);
  assert.equal(st.secondsRemainingInSlot, 7);
  assert.equal(st.bands[0].beacon.callsign, ham.NCDXF_BEACONS[slot].callsign);
}}

// V4: Great-circle +-0.2 deg vs analytical spherical azimuth + WMM2025 +-0.5 deg + equinox/solstice terminator + auroral oval < 100 KB
function refBearingDeg(fromPt, toPt) {{
  const r = Math.PI / 180;
  const lat1 = fromPt[1] * r, lon1 = fromPt[0] * r;
  const lat2 = toPt[1] * r, lon2 = toPt[0] * r;
  const y = Math.sin(lon2 - lon1) * Math.cos(lat2);
  const x = Math.cos(lat1) * Math.sin(lat2) - Math.sin(lat1) * Math.cos(lat2) * Math.cos(lon2 - lon1);
  return ((Math.atan2(y, x) * 180) / Math.PI + 360) % 360;
}}
const gcFrom = [-122.4194, 37.7749], gcTo = [139.6917, 35.6895];
const refSpTrue = refBearingDeg(gcFrom, gcTo);
const declYose = ham.computeWmm2025DeclinationDeg(37.74, -119.58, 2026.0);
assert.ok(Math.abs(declYose - 12.66) <= 0.5, `WMM2025 Yosemite decl ${{declYose}} outside +-0.5 deg`);
const gc = ham.computeGreatCirclePath(gcFrom, gcTo, 13.1);
assert.ok(Math.abs(gc.shortPathTrueDeg - refSpTrue) <= 0.2, `GC true bearing ${{gc.shortPathTrueDeg}} vs ${{refSpTrue}}`);
assert.ok(Math.abs(gc.longPathTrueDeg - ((refSpTrue + 180) % 360)) <= 0.2);
assert.ok(Math.abs(((gc.shortPathTrueDeg - 13.1 + 360) % 360) - gc.shortPathMagDeg) <= 0.1);
assert.equal(gc.shortPathGeoJson.geometry.type, 'MultiLineString');

function pointInRing(pt, ring) {{
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {{
    const xi = ring[i][0], yi = ring[i][1], xj = ring[j][0], yj = ring[j][1];
    if (((yi > pt[1]) !== (yj > pt[1])) && (pt[0] < ((xj - xi) * (pt[1] - yi)) / ((yj - yi) || 1e-12) + xi)) {{
      inside = !inside;
    }}
  }}
  return inside;
}}
const termEq = ham.buildSolarTerminatorGeoJson(new Date('2026-03-20T12:00:00Z'));
const eqNight = termEq.features.find((f) => f.properties.kind === 'night_hemisphere');
assert.ok(Math.abs(eqNight.properties.subsolarLat) <= 1.0);
assert.ok(!pointInRing([0, 0], eqNight.geometry.coordinates[0]));
assert.ok(pointInRing([180, 0], eqNight.geometry.coordinates[0]));

const termSol = ham.buildSolarTerminatorGeoJson(new Date('2026-06-21T12:00:00Z'));
const solNight = termSol.features.find((f) => f.properties.kind === 'night_hemisphere');
assert.ok(solNight.properties.subsolarLat > 23.0);
assert.ok(!pointInRing([0, 89.0], solNight.geometry.coordinates[0]));
assert.ok(pointInRing([0, -89.0], solNight.geometry.coordinates[0]));
assert.ok(Buffer.byteLength(JSON.stringify(ham.AURORAL_OVAL_GEOJSON)) < 100_000);

// V5: ARDF Foxhunt <= 100 m + terrain-mask suppression
const foxBounds = [-119.65, 37.70, -119.50, 37.80];
const trueTx = [-119.575, 37.75];
const obsPts = [[-119.61, 37.72], [-119.53, 37.72], [-119.575, 37.79]];
const bearings = obsPts.map((pt, i) => ({{
  id: `B${{i}}`, lon: pt[0], lat: pt[1],
  bearingDeg: ham.trueBearingDeg(pt, trueTx),
  isMagnetic: false, beamwidthDeg: 6, weight: 1,
}}));
const foxRes = ham.computeFoxhuntHeatmap(bearings, foxBounds, 128);
const errM = ham.haversineMeters(foxRes.centroid, trueTx);
assert.ok(errM <= 100, `Foxhunt centroid error ${{errM}} m > 100 m`);
const blockedMask = new Map([['B0', new Uint8Array(128 * 128).fill(0)]]);
const maskedFox = ham.computeFoxhuntHeatmap([bearings[0]], foxBounds, 128, blockedMask, false);
assert.equal(maskedFox.peakLikelihood, 0);

// V6: SOTA 25 m Activation Zone on 512x512 (~1 m resolution) Gaussian summit patch (+-0.5 m tolerance)
const sw = 512, sh = 512;
const scLon = -119.58, scLat = 37.74;
const smLat = 111132.92, smLon = 111412.84 * Math.cos((scLat * Math.PI) / 180);
const halfLon = 256 / smLon, halfLat = 256 / smLat;
const sBounds = [scLon - halfLon, scLat - halfLat, scLon + halfLon, scLat + halfLat];
const sPatch = new Float32Array(sw * sh);
for (let y = 0; y < sh; y++) {{
  const lat = sBounds[3] - (y / (sh - 1)) * (sBounds[3] - sBounds[1]);
  const dy = (lat - scLat) * smLat;
  for (let x = 0; x < sw; x++) {{
    const lon = sBounds[0] + (x / (sw - 1)) * (sBounds[2] - sBounds[0]);
    const dx = (lon - scLon) * smLon;
    sPatch[y * sw + x] = 1800 + 600 * Math.exp(-(dx * dx + dy * dy) / (2 * 100 * 100));
  }}
}}
const sota = ham.computeSotaActivationZone(sPatch, sBounds, sw, sh, scLon, scLat, 150);
assert.ok(sota.boundaryRing.length >= 32);
assert.ok(sota.cutoffElevM >= sota.peakElevM - 25.1 && sota.cutoffElevM <= sota.peakElevM - 24.9);
for (const [bLon, bLat] of sota.boundaryRing) {{
  const fx = ((bLon - sBounds[0]) / (sBounds[2] - sBounds[0])) * (sw - 1);
  const fy = ((sBounds[3] - bLat) / (sBounds[3] - sBounds[1])) * (sh - 1);
  const x0 = Math.max(0, Math.min(sw - 2, Math.floor(fx)));
  const y0 = Math.max(0, Math.min(sh - 2, Math.floor(fy)));
  const wx = Math.max(0, Math.min(1, fx - x0));
  const wy = Math.max(0, Math.min(1, fy - y0));
  const elev =
    sPatch[y0 * sw + x0] * (1 - wx) * (1 - wy) +
    sPatch[y0 * sw + x0 + 1] * wx * (1 - wy) +
    sPatch[(y0 + 1) * sw + x0] * (1 - wx) * wy +
    sPatch[(y0 + 1) * sw + x0 + 1] * wx * wy;
  assert.ok(
    elev >= sota.peakElevM - 25.5 && elev <= sota.peakElevM - 24.5,
    `Boundary elev ${{elev}} outside [peak-25.5, peak-24.5]`,
  );
}}

// CHIRP local_byo + ATAK ZIP check
const chirpRows = ham.parseChirpCsv('Location,Name,Frequency,Duplex,Offset,Tone,rToneFreq,cToneFreq,DtcsCode,DtcsPolarity,Mode,TStep,Skip,Comment,Latitude,Longitude\\n1,W6YOS,146.880,-,0.600,Tone,103.5,103.5,023,NN,FM,5.00,,Yosemite,37.7459,-119.5332');
assert.equal(chirpRows.length, 1);
assert.equal(chirpRows[0].source, 'local_byo');
const zipBytes = ham.buildAtakDataPackageZip(ham.byoChannelsToStations(chirpRows));
assert.equal(zipBytes[0], 0x50);
assert.equal(zipBytes[1], 0x4b);
""",
        encoding="utf-8",
    )

    node_res = subprocess.run(
        ["node", str(verify_mjs)],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert node_res.returncode == 0, f"HAM TS math verification failed:\n{node_res.stderr}\n{node_res.stdout}"


def test_ham_ui_offline_playwright_visual_and_accessibility(tmp_path: Path) -> None:
    assert VIEWER_DIST_HAM_DIR.is_dir(), "viewer/dist-ham must be built"
    ui_zim = tmp_path / "nosignal_ui_ham.zim"
    ui_res = pack_ham_ui_zim(VIEWER_DIST_HAM_DIR, HAM_PROFILE_PATH, output_path=ui_zim, workers=2)
    assert ui_res["size_bytes"] < 2_000_000

    srv, base_url = _serve_zim_ui_and_callsigns(ui_zim)
    external_requests: list[str] = []
    console_errors: list[str] = []
    page_errors: list[str] = []

    shot_dir = Path(os.environ.get("HAM_SCREENSHOT_DIR", str(tmp_path / "shots")))
    shot_dir.mkdir(parents=True, exist_ok=True)

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=[
                    "--enable-webgl",
                    "--ignore-gpu-blocklist",
                    "--use-gl=angle",
                    "--use-angle=swiftshader",
                ],
            )

            # 1. Desktop (1280x800) Red-Light OLED + Gloved 56px + All 5 Tabs + CHIRP I/O
            ctx = browser.new_context(viewport={"width": 1280, "height": 800})
            page = ctx.new_page()

            def _route_guard(route: Route) -> None:
                url = route.request.url
                if url.startswith("http://127.0.0.1:") or url.startswith("data:") or url.startswith("blob:"):
                    route.continue_()
                else:
                    external_requests.append(url)
                    route.abort()

            page.route("**/*", _route_guard)
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            page.goto(base_url, wait_until="domcontentloaded")
            page.wait_for_function("() => Boolean(window.__NOSIGNALMAPS_HAM_DEMO__)")
            page.wait_for_timeout(400)

            state = page.evaluate("() => window.__NOSIGNALMAPS_HAM_DEMO__.getState()")
            assert state["theme"] == "day"
            assert state["oledMode"] is False
            assert state["disableBlur"] is False
            assert state["glovedMode"] is True
            assert state["webglErrors"] == []

            # Enable Night / Red-Light OLED mode via single Settings toggle and audit OLED contrast
            page.get_by_test_id("btn-ham-settings").click()
            page.get_by_test_id("btn-ham-theme").click()
            page.get_by_test_id("btn-ham-settings").click()
            page.wait_for_timeout(150)
            state_night = page.evaluate("() => window.__NOSIGNALMAPS_HAM_DEMO__.getState()")
            assert state_night["theme"] == "red-light"
            assert state_night["oledMode"] is True
            assert state_night["disableBlur"] is True

            # Audit Red-Light OLED black bg, zero backdrop-filter, WCAG AA contrast, and >= 56px gloved targets
            audit = page.evaluate(
                """
                () => {
                  const parseRgb = (s) => {
                    const m = /rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)/.exec(s || '');
                    return m ? [Number(m[1]), Number(m[2]), Number(m[3])] : null;
                  };
                  const relLum = ([r, g, b]) => {
                    const f = (c) => {
                      const v = c / 255;
                      return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
                    };
                    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
                  };
                  const contrast = (c1, c2) => {
                    const l1 = relLum(c1), l2 = relLum(c2);
                    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
                  };

                  const bgIds = ['ham-strip', 'ham-workbench'];
                  const bgs = { body: getComputedStyle(document.body).backgroundColor };
                  for (const id of bgIds) {
                    bgs[id] = getComputedStyle(document.getElementById(id)).backgroundColor;
                  }
                  const blurs = [];
                  for (const el of document.querySelectorAll('#ham-strip, #ham-workbench, .ham-card, .ham-status')) {
                    const cs = getComputedStyle(el);
                    const bf = cs.backdropFilter || cs.webkitBackdropFilter || 'none';
                    if (bf && bf !== 'none') blurs.push(bf);
                  }

                  const textCs = getComputedStyle(document.querySelector('.ham-wb-title'));
                  const textRgb = parseRgb(textCs.color);
                  const bgRgb = parseRgb(getComputedStyle(document.body).backgroundColor);
                  const textRatio = contrast(textRgb, bgRgb);

                  const borderCs = getComputedStyle(document.querySelector('.ham-card'));
                  const borderRgb = parseRgb(borderCs.borderTopColor);
                  const borderRatio = contrast(borderRgb, bgRgb);

                  const smallTargets = [];
                  for (const el of document.querySelectorAll('button, input:not([type="checkbox"]):not([hidden]), select, label.ham-btn')) {
                    const r = el.getBoundingClientRect();
                    if (r.width === 0 && r.height === 0) continue;
                    if (r.height < 55.5 || r.width < 55.5) {
                      smallTargets.push({ id: el.id || el.textContent?.trim(), w: r.width, h: r.height });
                    }
                  }
                  return { bgs, blurs, textRatio, borderRatio, smallTargets };
                }
                """
            )
            assert audit["bgs"]["body"] == "rgb(0, 0, 0)"
            assert audit["bgs"]["ham-strip"] == "rgb(0, 0, 0)"
            assert audit["bgs"]["ham-workbench"] == "rgb(0, 0, 0)"
            assert audit["blurs"] == []
            assert audit["textRatio"] >= 4.5, f"WCAG AA text contrast too low: {audit['textRatio']}"
            assert audit["borderRatio"] >= 3.0, f"Border contrast too low: {audit['borderRatio']}"
            assert audit["smallTargets"] == [], f"Gloved targets < 56px: {audit['smallTargets']}"

            # Tab 1: RF Path + 3D Fresnel + Dual-Site Relay (elevate mast/band so 60% Fresnel clears terrain)
            page.click("#btn-rf-analyze")
            page.wait_for_timeout(100)
            assert "dB" in page.text_content("#val-rf-fspl")
            assert page.locator("#ham-rf-chart svg").count() == 1
            page.fill("#input-ham-freq", "5800")
            page.fill("#input-ham-tx-agl", "25")
            page.click("#btn-rf-relay")
            page.wait_for_timeout(150)
            relay_txt = page.text_content("#val-rf-diff") or ""
            assert relay_txt.startswith("Relay ") and "/" in relay_txt
            relay_diag = page.evaluate("() => window.__NOSIGNALMAPS_HAM_DEMO__.runDualSiteRelay()")
            assert relay_diag["mutualCount"] > 0
            page.screenshot(path=str(shot_dir / "ham_ui_desktop_red_oled.png"))

            # Open Settings drawer to toggle standard 44px mode and verify targets >= 44px
            page.click("#btn-ham-settings")
            page.wait_for_selector("#ham-settings-panel", state="visible", timeout=5000)
            page.click("#btn-ham-gloved")
            std_small = page.evaluate(
                """
                () => {
                  const bad = [];
                  for (const el of document.querySelectorAll('button, select, input:not([type="checkbox"]):not([hidden])')) {
                    const r = el.getBoundingClientRect();
                    if (r.width === 0 && r.height === 0) continue;
                    if (r.height < 43.5 || r.width < 43.5) bad.push({ id: el.id, w: r.width, h: r.height });
                  }
                  return bad;
                }
                """
            )
            assert std_small == [], f"Standard targets < 44px: {std_small}"
            page.click("#btn-ham-gloved")  # back to gloved
            page.click("#btn-ham-settings")  # close settings drawer

            # Tab 2: Horizon & HF (including greyline scrubber + Great-Circle input + SGP4)
            page.click("#tab-horizon")
            page.click("#btn-horizon-run")
            assert page.locator("#ham-horizon-svg svg").count() == 1
            page.locator("#input-greyline-min").fill("360")
            page.locator("#input-greyline-min").dispatch_event("input")
            assert page.text_content("#val-greyline-utc") == "06:00"
            page.click("#btn-greyline-toggle")
            assert page.get_attribute("#btn-greyline-toggle", "aria-pressed") == "true"
            page.click("#btn-sgp4-run")
            assert "passes" in (page.text_content("#ham-sgp4-list") or "")
            page.fill("#input-gc-grid", "35.6895,139.6917")
            page.click("#btn-gc-run")
            gc_txt = page.text_content("#ham-gc-readout") or ""
            assert "°T" in gc_txt and "LP " in gc_txt

            # Tab 3: Grids & Parks (SOTA 25m AZ + POTA Point-Only check)
            page.click("#tab-grids")
            page.click("#btn-sota-az")
            assert "Peak" in (page.text_content("#ham-sota-readout") or "")
            page.click("#btn-pota-check")
            page.wait_for_timeout(100)
            assert "Point-Only (Verify Locally)" in (page.text_content("#ham-sota-readout") or "")

            # Tab 4: Stations & Callsign Lookup (3-char, 2-char, and slash callsigns)
            page.click("#tab-stations")
            page.click("#btn-reachable-run")
            page.wait_for_timeout(150)
            assert page.locator("#ham-reachable-tbody tr").count() >= 2
            for call_q, expected in (("W1AW", "W1AW"), ("K6", "K6TEST"), ("W6/K1A", "W6/K1A")):
                page.fill("#input-callsign-q", call_q)
                page.click("#btn-callsign-search")
                page.wait_for_timeout(150)
                assert expected in (page.text_content("#ham-callsign-results") or "")

            # Tab 5: Foxhunt & BYO CHIRP I/O
            page.click("#tab-foxhunt")
            page.click("#btn-fox-solve")
            assert "Centroid" in page.text_content("#ham-fox-readout")
            byo_chans = page.evaluate(
                """
                async () => {
                  const csv = 'Location,Name,Frequency,Duplex,Offset,Tone,rToneFreq,cToneFreq,DtcsCode,DtcsPolarity,Mode,TStep,Skip,Comment,Latitude,Longitude\\n1,LOCAL-SIM,146.520,,0.000,,88.5,88.5,023,NN,FM,5.00,,Test,37.74,-119.58';
                  return await window.__NOSIGNALMAPS_HAM_DEMO__.importChirpCsv(csv);
                }
                """
            )
            assert len(byo_chans) == 1 and byo_chans[0]["source"] == "local_byo"
            exported_csv = page.evaluate("() => window.__NOSIGNALMAPS_HAM_DEMO__.exportChirpCsv()")
            assert "LOCAL-SIM" in exported_csv
            page.screenshot(path=str(shot_dir / "ham_ui_desktop_foxhunt_tab.png"))

            # 2. Mobile (390x844) Bottom-Sheet Layout Verification
            m_ctx = browser.new_context(viewport={"width": 390, "height": 844})
            m_page = m_ctx.new_page()
            m_page.route("**/*", _route_guard)
            m_page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            m_page.on("pageerror", lambda err: page_errors.append(str(err)))
            m_page.goto(base_url, wait_until="domcontentloaded")
            m_page.wait_for_function("() => Boolean(window.__NOSIGNALMAPS_HAM_DEMO__)")
            m_page.wait_for_timeout(300)

            m_layout = m_page.evaluate(
                """
                () => {
                  const wb = document.getElementById('ham-workbench').getBoundingClientRect();
                  return {
                    scrollW: document.documentElement.scrollWidth,
                    wbTop: wb.top,
                    wbWidth: wb.width,
                    wbBottom: wb.bottom,
                  };
                }
                """
            )
            assert m_layout["scrollW"] <= 392, f"Mobile horizontal overflow: {m_layout}"
            assert m_layout["wbWidth"] <= 392
            assert m_layout["wbTop"] > 200, "Mobile workbench should dock as bottom sheet"
            m_page.screenshot(path=str(shot_dir / "ham_ui_mobile_red_oled.png"))

            browser.close()
    finally:
        srv.shutdown()
        srv.server_close()

    assert external_requests == [], f"Air-gap violation: external requests={external_requests}"
    assert console_errors == [], f"Console errors: {console_errors}"
    assert page_errors == [], f"Page errors: {page_errors}"
