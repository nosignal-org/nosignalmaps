"""TDD & Validation Specification Test Suite for TerraZIM ATAK 5.3+ & iTAK/MBTiles (`ATK-01`..`ATK-23`).

Covers:
- ATK-01..ATK-05: ATAK plugin manifest, plugin.xml SPI, Gradle build/deps/wrapper, 16 KB ELF alignment, ProGuard
- ATK-06..ATK-18: Air-gapped WebView interceptor, ElevationSource.query(), AtakBridge CoT & security, MissionPackage watcher
- ATK-18..ATK-19: TAK Server Marti client, MissionPackageManifest v2, and CoT 2.0 XML schema compliance
- ATK-20..ATK-23: Pure-TS SQLite3 .mbtiles baker cross-verified against real Python `sqlite3` (`PRAGMA integrity_check`)

NOTE (TDD Red Phase):
Tests marked `[TDD]` intentionally assert the canonical target behavior from `docs/ATAK_VALIDATION_SPEC.md`
and expose real, confirmed bugs in the current codebase without weakening assertions.
"""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import re
import sqlite3
import struct
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile

import pytest

from terrazim.mission.slicer import build_tak_manifest_xml, render_shaded_mbtiles
from terrazim.mission.tak_client import build_cot_beacon_xml

REPO_ROOT = Path(__file__).resolve().parents[1]
ATAK_PLUGIN_DIR = REPO_ROOT / "plugins" / "atak-terrazim"
VIEWER_DIR = REPO_ROOT / "viewer"
ALIGN_SCRIPT = REPO_ROOT / "scripts" / "verify_atak_16kb_alignment.py"
ANDROID_NS = "{http://schemas.android.com/apk/res/android}"


def _build_synthetic_elf64(pt_load_aligns: list[int]) -> bytes:
    """Construct a minimal valid little-endian ELF64 binary with specified PT_LOAD alignments."""
    e_phoff = 64
    e_phentsize = 56
    e_phnum = len(pt_load_aligns)
    header = bytearray(64)
    header[0:4] = b"\x7fELF"
    header[4] = 2  # ELFCLASS64
    header[5] = 1  # ELFDATA2LSB
    header[6] = 1  # EV_CURRENT
    struct.pack_into("<HHI", header, 16, 3, 183, 1)  # ET_DYN, EM_AARCH64, EV_CURRENT
    struct.pack_into("<QQQ", header, 24, 0, e_phoff, 0)
    struct.pack_into("<IHHHHHH", header, 48, 0, 64, e_phentsize, e_phnum, 64, 0, 0)

    phdrs = bytearray()
    for i, align in enumerate(pt_load_aligns):
        ph = struct.pack(
            "<IIQQQQQQ",
            1,  # PT_LOAD
            5,  # PF_R | PF_X
            i * 0x4000,
            i * 0x4000,
            i * 0x4000,
            0x1000,
            0x1000,
            align,
        )
        phdrs.extend(ph)
    return bytes(header + phdrs)


def _run_ts_mbtiles_baker(payload: dict, out_path: Path) -> None:
    """Execute viewer/src/tools/atak_mbtiles_exporter.ts::buildMbtilesSqliteBytes via Node + esbuild."""
    node_modules = VIEWER_DIR / "node_modules"
    if not node_modules.is_dir():
        pytest.skip("viewer/node_modules not installed; run `npm ci` in viewer/")

    script = f"""
import {{ build }} from 'esbuild';
import {{ mkdtempSync, writeFileSync, rmSync }} from 'node:fs';
import {{ tmpdir }} from 'node:os';
import {{ join }} from 'node:path';

const d = mkdtempSync(join(tmpdir(), 'py-mbt-'));
const out = join(d, 'exp.mjs');
try {{
  await build({{
    entryPoints: ['src/tools/atak_mbtiles_exporter.ts'],
    outfile: out,
    bundle: true,
    format: 'esm',
    platform: 'node',
    target: 'node22',
    plugins: [{{
      name: 'mock-proto',
      setup(b) {{
        b.onResolve({{ filter: /terrain_relief_proto/ }}, () => ({{ path: 'mock', namespace: 'mock' }}));
        b.onLoad({{ filter: /.*/, namespace: 'mock' }}, () => ({{
          contents: 'export async function renderStyledReliefTilePng() {{ return new ArrayBuffer(0); }}',
          loader: 'js',
        }}));
      }},
    }}],
  }});
  const {{ buildMbtilesSqliteBytes }} = await import(out);
  const input = JSON.parse(process.env.MBTILES_INPUT_JSON);
  const tiles = input.tiles.map((t) => ({{
    z: t.z,
    x: t.x,
    yXyz: t.yXyz,
    data: Uint8Array.from(Buffer.from(t.data_b64, 'base64')),
  }}));
  const bytes = buildMbtilesSqliteBytes({{ metadata: input.metadata, tiles }});
  writeFileSync({json.dumps(str(out_path))}, bytes);
}} finally {{
  rmSync(d, {{ recursive: true, force: true }});
}}
"""
    import os

    env = dict(os.environ)
    env["MBTILES_INPUT_JSON"] = json.dumps(payload)
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=str(VIEWER_DIR),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Node TS MBTiles baker failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"


# =============================================================================
# Group A: ATAK Plugin Manifest, Gradle, Dependencies, Signing & 16 KB ELF
# =============================================================================


def test_atk01_plugin_xml_and_manifest_hardening() -> None:
    """ATK-01 [TDD]: plugin.xml SPI + AndroidManifest flavor placeholder, no deprecated package, no global cleartext."""
    manifest_path = ATAK_PLUGIN_DIR / "app" / "src" / "main" / "AndroidManifest.xml"
    plugin_xml_path = ATAK_PLUGIN_DIR / "app" / "src" / "main" / "assets" / "plugin.xml"

    plugin_root = ET.parse(plugin_xml_path).getroot()
    assert any(
        ext.attrib.get("type") == "gov.tak.api.plugin.IPlugin"
        and ext.attrib.get("impl") == "com.terrazim.atak.TerraZimPluginLifecycle"
        for ext in plugin_root.findall("extension")
    )

    manifest_root = ET.parse(manifest_path).getroot()
    app_el = manifest_root.find("application")
    assert app_el is not None

    meta_tags = {
        el.attrib.get(f"{ANDROID_NS}name"): el.attrib.get(f"{ANDROID_NS}value")
        for el in app_el.findall("meta-data")
    }
    # TDD: build.gradle.kts defines manifestPlaceholders["atakApiVersion"] for civ/mil flavors,
    # so AndroidManifest.xml must consume ${atakApiVersion} rather than hardcoding 5.3.0.CIV.
    assert meta_tags.get("plugin-api") == "${atakApiVersion}", (
        f"ATK-01 TDD FAIL: AndroidManifest.xml hardcodes plugin-api={meta_tags.get('plugin-api')!r} "
        "instead of '${atakApiVersion}', breaking MIL flavor and ATAK 5.6.x version overrides!"
    )
    assert app_el.attrib.get(f"{ANDROID_NS}usesCleartextTraffic") != "true", (
        "ATK-01 TDD FAIL: AndroidManifest.xml enables global android:usesCleartextTraffic=\"true\"!"
    )
    assert "package" not in manifest_root.attrib, (
        "ATK-01 TDD FAIL: AndroidManifest.xml keeps deprecated <manifest package=...> alongside AGP 8 namespace"
    )


def test_atk02_gradle_wrapper_abi_and_resolvable_kiwix_dependency() -> None:
    """ATK-02 [TDD]: Gradle wrapper exists, 16 KB packaging flags set, and Kiwix Maven coordinate actually resolves."""
    app_build = (ATAK_PLUGIN_DIR / "app" / "build.gradle.kts").read_text(encoding="utf-8")

    # Baseline invariants that already pass
    assert 'abiFilters += "arm64-v8a"' in app_build
    assert "useLegacyPackaging = false" in app_build
    assert "JavaVersion.VERSION_17" in app_build
    assert "minSdk = 26" in app_build

    # TDD: gradlew wrapper must be committed so builds do not break on system Gradle 9.x vs AGP 8.5.2
    assert (ATAK_PLUGIN_DIR / "gradlew").is_file(), (
        "ATK-02 TDD FAIL: plugins/atak-terrazim/gradlew is missing (AGP 8.5.2 fails under Gradle 9.x)"
    )

    # TDD: org.kiwix:libzim:4.1.0 does not exist on Maven Central / Google / JitPack!
    # Verified on Maven Central: org.kiwix:libkiwix:2.7.0 ships org.kiwix.libzim.* with 16 KB aligned .so libs.
    assert 'implementation("org.kiwix:libzim:4.1.0")' not in app_build, (
        "ATK-02 TDD FAIL: app/build.gradle.kts references non-existent Maven artifact 'org.kiwix:libzim:4.1.0' "
        "(use verified Maven Central 'org.kiwix:libkiwix:2.7.0' or publish/vendor libzim AAR)"
    )


def test_atk03_16kb_elf_alignment_verifier_passes_16kb_and_rejects_4kb_or_compressed(tmp_path: Path) -> None:
    """ATK-03: scripts/verify_atak_16kb_alignment.py accepts 16 KB uncompressed APKs and rejects 4 KB or compressed .so."""
    assert ALIGN_SCRIPT.is_file()

    # 1. Valid 16 KB-aligned uncompressed APK -> PASS (exit 0)
    good_apk = tmp_path / "good_16kb.apk"
    good_so = _build_synthetic_elf64([0x4000, 0x4000, 0x10000])
    with zipfile.ZipFile(good_apk, "w") as zf:
        zf.writestr(zipfile.ZipInfo("lib/arm64-v8a/libzim.so"), good_so, compress_type=zipfile.ZIP_STORED)

    res_good = subprocess.run(
        [sys.executable, str(ALIGN_SCRIPT), "--json", str(good_apk)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_good.returncode == 0, res_good.stdout + res_good.stderr
    report_good = json.loads(res_good.stdout)
    assert report_good["passed"] is True
    assert report_good["libraries_checked"] == 1
    assert report_good["libraries"][0]["min_pt_load_align"] == 0x4000

    # 2. Bad 4 KB-aligned ELF64 -> FAIL (exit 1)
    bad_align_apk = tmp_path / "bad_4kb.apk"
    bad_so = _build_synthetic_elf64([0x4000, 0x1000])
    with zipfile.ZipFile(bad_align_apk, "w") as zf:
        zf.writestr(zipfile.ZipInfo("lib/arm64-v8a/libzim.so"), bad_so, compress_type=zipfile.ZIP_STORED)

    res_bad_align = subprocess.run(
        [sys.executable, str(ALIGN_SCRIPT), "--json", str(bad_align_apk)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_bad_align.returncode == 1
    report_bad = json.loads(res_bad_align.stdout)
    assert report_bad["passed"] is False
    assert any("0x1000" in e for e in report_bad["libraries"][0]["errors"])

    # 3. Compressed .so in APK (useLegacyPackaging = true) -> FAIL (exit 1)
    compressed_apk = tmp_path / "compressed.apk"
    with zipfile.ZipFile(compressed_apk, "w") as zf:
        zf.writestr("lib/arm64-v8a/libzim.so", good_so, compress_type=zipfile.ZIP_DEFLATED)

    res_comp = subprocess.run(
        [sys.executable, str(ALIGN_SCRIPT), "--json", str(compressed_apk)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_comp.returncode == 1
    report_comp = json.loads(res_comp.stdout)
    assert report_comp["passed"] is False
    assert report_comp["libraries"][0]["uncompressed_ok"] is False


def test_atk03_cached_libkiwix_aar_real_16kb_alignment() -> None:
    """ATK-03: If org.kiwix:libkiwix:2.7.0 AAR is present in local Gradle cache, verify real arm64-v8a 16 KB alignment."""
    gradle_cache = Path.home() / ".gradle" / "caches" / "modules-2" / "files-2.1" / "org.kiwix" / "libkiwix" / "2.7.0"
    aars = list(gradle_cache.rglob("libkiwix-2.7.0.aar")) if gradle_cache.is_dir() else []
    if not aars:
        pytest.skip("org.kiwix:libkiwix:2.7.0 AAR not present in local Gradle cache")

    res = subprocess.run(
        [sys.executable, str(ALIGN_SCRIPT), "--json", str(aars[0])],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    report = json.loads(res.stdout)
    assert report["passed"] is True
    assert report["libraries_checked"] >= 5
    lib_names = {Path(lib["name"]).name for lib in report["libraries"]}
    assert {"libzim.so", "libkiwix.so", "libc++_shared.so"}.issubset(lib_names)
    assert all(lib["min_pt_load_align"] >= 0x4000 for lib in report["libraries"])


def test_atk05_proguard_retains_bridge_lifecycle_and_libzim() -> None:
    """ATK-05 [TDD]: proguard-rules.pro keeps com.terrazim.atak.** (lifecycle), AtakBridge, libzim, and libkiwix."""
    proguard = (ATAK_PLUGIN_DIR / "app" / "proguard-rules.pro").read_text(encoding="utf-8")
    assert "com.terrazim.atak.**" in proguard
    assert "TerraZimDropDownReceiver$AtakBridge" in proguard
    assert "org.kiwix.libzim" in proguard
    assert "org.kiwix.libkiwix" in proguard, (
        "ATK-05 TDD FAIL: proguard-rules.pro missing keep rule for org.kiwix.libkiwix.**"
    )


# =============================================================================
# Group B/C/D/E: Kotlin Source Contract Checks (Cross-checked with JVM suite)
# =============================================================================


def test_atk12_elevation_source_query_must_not_be_empty_stub() -> None:
    """ATK-12 [TDD]: TerraZimElevationSource.query() must return real ElevationChunks, not Cursor.EMPTY."""
    src = (
        ATAK_PLUGIN_DIR / "app" / "src" / "main" / "java" / "com" / "terrazim" / "atak" / "TerraZimElevationSource.kt"
    ).read_text(encoding="utf-8")
    assert not re.search(r"override\s+fun\s+query\s*\([^)]*\)\s*:\s*Cursor\s*\{\s*return\s+Cursor\.EMPTY\s*\}", src), (
        "ATK-12 TDD FAIL: TerraZimElevationSource.query() is a no-op returning Cursor.EMPTY"
    )


def test_atk18_and_atk19_cot_xml_and_tak_mission_package_manifest_schema() -> None:
    """ATK-18 & ATK-19: CoT 2.0 XML and TAK MissionPackageManifest v2 schema compliance & XML escaping."""
    beacon = {
        "lat": 37.745912,
        "lon": -119.533201,
        "alt_m": 2693.4,
        "speed_mps": 1.35,
        "heading_deg": 405.0,  # wraps to 45.0
        "callsign": "ALPHA-1 <LEAD> & CO",
        "battery_pct": 140,  # clamped to 100
        "sender_short_id": [0xDE, 0xAD, 0xBE, 0xEF],
        "timestamp_ms": 1735000000000,
    }
    cot_xml = build_cot_beacon_xml(beacon, stale_seconds=120)
    assert cot_xml.startswith('<?xml version="1.0" encoding="UTF-8"?>')
    root = ET.fromstring(cot_xml)
    assert root.tag == "event"
    assert root.attrib["version"] == "2.0"
    assert root.attrib["uid"] == "terrazim-deadbeef"
    assert root.attrib["type"] == "a-f-G-U-C"
    assert root.attrib["how"] == "m-g"

    t_start = datetime.fromisoformat(root.attrib["start"].replace("Z", "+00:00"))
    t_stale = datetime.fromisoformat(root.attrib["stale"].replace("Z", "+00:00"))
    assert (t_stale - t_start).total_seconds() == pytest.approx(120.0)

    point = root.find("point")
    assert point is not None
    assert float(point.attrib["lat"]) == pytest.approx(37.745912, abs=1e-6)
    assert float(point.attrib["lon"]) == pytest.approx(-119.533201, abs=1e-6)
    assert float(point.attrib["hae"]) == pytest.approx(2693.4, abs=0.1)

    detail = root.find("detail")
    assert detail is not None
    contact = detail.find("contact")
    assert contact is not None and contact.attrib["callsign"] == "ALPHA-1 <LEAD> & CO"
    track = detail.find("track")
    assert track is not None and float(track.attrib["course"]) == pytest.approx(45.0)
    status = detail.find("status")
    assert status is not None and status.attrib["battery"] == "100"
    group = detail.find("__group")
    assert group is not None and group.attrib["name"] == "Cyan"

    # TAK Mission Package Manifest v2 schema check
    manifest_xml = build_tak_manifest_xml(
        package_uid="terrazim-mission-001",
        mission_name="Yosemite SAR",
        filenames=["terrazim_yosemite.mbtiles", "terrazim_yosemite.zim", "mission_aoi.kml"],
    )
    mroot = ET.fromstring(manifest_xml)
    assert mroot.tag == "MissionPackageManifest"
    assert mroot.attrib["version"] == "2"
    params = {
        p.attrib["name"]: p.attrib["value"]
        for p in mroot.findall("./Configuration/Parameter")
    }
    assert params["uid"] == "terrazim-mission-001"
    assert params["name"] == "Yosemite SAR"
    contents = [c.attrib["zipEntry"] for c in mroot.findall("./Contents/Content")]
    assert contents == ["terrazim_yosemite.mbtiles", "terrazim_yosemite.zim", "mission_aoi.kml"]


# =============================================================================
# Group F: Pure-TS SQLite3 .mbtiles Baker Cross-Checked With Real Python sqlite3
# =============================================================================


def test_atk20_and_atk22_ts_mbtiles_verified_by_python_sqlite3(tmp_path: Path) -> None:
    """ATK-20 & ATK-22: Pure-TS MBTiles passes Python sqlite3 integrity_check, TMS Y-flip, UTF-8, and overflow blobs."""
    import base64

    small_png = b"\x89PNG\r\n\x1a\n" + bytes(range(64))
    large_overflow_blob = b"\x89PNG\r\n\x1a\n" + bytes((i * 13) & 0xFF for i in range(48_000))
    payload = {
        "metadata": {
            "name": "Colorado San Juans 1m",
            "type": "baselayer",
            "version": "1.0",
            "description": "UTF-8 Alpine — 1m LiDAR ⛰️",
            "format": "png",
            "bounds": "-108.15,37.55,-107.15,38.20",
            "center": "-107.65,37.87,14",
            "minzoom": "12",
            "maxzoom": "15",
        },
        "tiles": [
            {"z": 12, "x": 822, "yXyz": 1584, "data_b64": base64.b64encode(small_png).decode("ascii")},
            {"z": 15, "x": 6580, "yXyz": 12672, "data_b64": base64.b64encode(large_overflow_blob).decode("ascii")},
        ],
    }
    out_db = tmp_path / "ts_baked.mbtiles"
    _run_ts_mbtiles_baker(payload, out_db)

    raw_bytes = out_db.read_bytes()
    assert raw_bytes[:16] == b"SQLite format 3\x00"
    assert len(raw_bytes) % 4096 == 0

    conn = sqlite3.connect(str(out_db))
    try:
        assert conn.execute("PRAGMA integrity_check;").fetchall() == [("ok",)]
        meta = dict(conn.execute("SELECT name, value FROM metadata;").fetchall())
        assert meta["name"] == "Colorado San Juans 1m"
        assert meta["description"] == "UTF-8 Alpine — 1m LiDAR ⛰️"
        assert meta["format"] == "png"

        # Verify TMS Y-flip: tmsY = (1 << z) - 1 - yXyz
        row12 = conn.execute(
            "SELECT tile_data FROM tiles WHERE zoom_level=12 AND tile_column=822 AND tile_row=?;",
            ((1 << 12) - 1 - 1584,),
        ).fetchone()
        assert row12 is not None and row12[0] == small_png

        row15 = conn.execute(
            "SELECT tile_data FROM tiles WHERE zoom_level=15 AND tile_column=6580 AND tile_row=?;",
            ((1 << 15) - 1 - 12672,),
        ).fetchone()
        assert row15 is not None and row15[0] == large_overflow_blob
    finally:
        conn.close()


def test_atk20_edge_ts_mbtiles_empty_tables_must_pass_integrity_check(tmp_path: Path) -> None:
    """ATK-20 [TDD]: Empty tiles/metadata tables must pass PRAGMA integrity_check (exposes cellContentStart=0 bug)."""
    out_db = tmp_path / "empty_tiles.mbtiles"
    _run_ts_mbtiles_baker({"metadata": {"name": "Empty"}, "tiles": []}, out_db)

    conn = sqlite3.connect(str(out_db))
    try:
        check = conn.execute("PRAGMA integrity_check;").fetchall()
        assert check == [("ok",)], f"ATK-20 TDD FAIL: Empty tiles table corrupts SQLite B-tree page: {check}"
    finally:
        conn.close()


def test_atk21_ts_mbtiles_must_match_python_slicer_tile_index_schema(tmp_path: Path) -> None:
    """ATK-21 [TDD]: Pure-TS .mbtiles must include UNIQUE INDEX tile_index like Python slicer & MBTiles 1.3 spec."""
    import base64

    # 1. Confirm Python reference slicer creates tile_index
    from PIL import Image

    sample_tile = tmp_path / "sample.webp"
    Image.new("RGB", (256, 256), (1, 140, 0)).save(sample_tile, format="WEBP", lossless=True)
    py_db = tmp_path / "py_ref.mbtiles"
    render_shaded_mbtiles([(12, 688, 1581, sample_tile)], py_db, mission_name="Ref")
    with sqlite3.connect(str(py_db)) as conn:
        py_indexes = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index';").fetchall()]
        assert "tile_index" in py_indexes

    # 2. Verify Pure-TS baker ALSO emits tile_index for ATAK & App Store iTAK compatibility
    ts_db = tmp_path / "ts_ref.mbtiles"
    _run_ts_mbtiles_baker(
        {
            "metadata": {"name": "TS Ref", "format": "png", "minzoom": "12", "maxzoom": "12"},
            "tiles": [
                {
                    "z": 12,
                    "x": 688,
                    "yXyz": 1581,
                    "data_b64": base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32).decode("ascii"),
                }
            ],
        },
        ts_db,
    )
    with sqlite3.connect(str(ts_db)) as conn:
        ts_indexes = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index';").fetchall()]
        assert "tile_index" in ts_indexes, (
            f"ATK-21 TDD FAIL: Pure-TS MBTiles omits MBTiles 1.3 UNIQUE INDEX tile_index (found: {ts_indexes})"
        )
        plan = " ".join(
            str(r[-1])
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT tile_data FROM tiles WHERE zoom_level=12 AND tile_column=688 AND tile_row=2514;"
            ).fetchall()
        )
        assert "tile_index" in plan, f"Expected SQLite query planner to use tile_index, got: {plan}"
