"""TDD validation suite for UHD 1m LiDAR cloud builds (Gates 0-4).

Self-contained, fast unit/contract tests verifying:
- Gate 0: 27 staged UHD pack definitions + Alaska raw-LPC deferral from
  ``uhd_lidar_coverage_audit.json``, parent state mapping against ``REGIONS``,
  strict 1m-only source guard for ``z16-z17``.
- Gate 1: Exact ``encode_terrain_rgb`` -> WebP (method=6, quality=100) ->
  ``decode_terrain_rgb`` lossless roundtrip (``max_abs_error == 0.0 m`` and
  size <= method=1, quality=50 on synthetic mountain DEM),
  ``selective_lidar_slope_deg=8.0`` flat-tile omission, and ``.zim`` +
  ``.zim.idx`` integrity.
- Gate 2: Chunk checkpointing with BLAKE3 + SHA-256 manifests, simulated
  SIGTERM/corrupt ``.tmp`` preemption recovery, skipping verified chunks and
  producing bit-identical merged tile digests.
- Gate 4: ``nosignal.catalog.v1`` UHD pack schema validation and multi-ZIM
  priority/fallback resolution (``z17 -> z16 -> z15 base -> z13``).
- Script contracts: ``scripts/gcp_fleet_build.sh`` and
  ``scripts/sync_drive_to_nas_and_r2.sh`` syntax, executability, cost
  guardrail, and structural hooks.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import mercantile
import numpy as np
import pytest
from libzim.writer import Compression, Creator, Hint, Item, StringProvider
from libzim.reader import Archive
from PIL import Image

from terrazim.regions import REGIONS
from terrazim.tiles.chunked_builder import compute_buf_max_slope_deg
from terrazim.tiles.terrain_rgb import (
    BUF,
    HALO,
    TILE_SIZE,
    decode_terrain_rgb,
    encode_terrain_rgb,
)
from terrazim.zim.zim_index import build_zim_spatial_index, read_tile_by_zim_index

try:
    import blake3 as _blake3_mod
except ImportError:  # pragma: no cover - fallback only if blake3 is absent
    _blake3_mod = None

REPO_ROOT = Path(__file__).resolve().parents[1]
FLEET_SCRIPT = REPO_ROOT / "scripts" / "gcp_fleet_build.sh"
SYNC_SCRIPT = REPO_ROOT / "scripts" / "sync_drive_to_nas_and_r2.sh"
SPEC_DOC = REPO_ROOT / "docs" / "UHD_LIDAR_CLOUD_VALIDATION_SPEC.md"

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_SLUG_RE = re.compile(r"^nosignal_terrain_uhd_[a-z0-9_]+\.zim$")

# Non-1m fallback tokens that must NEVER enter UHD z16-z17 tile rendering.
_FORBIDDEN_NON_1M_TOKENS = (
    "copernicus",
    "cop30",
    "glo-30",
    "glo_30",
    "usgs_13_",
    "usgs10m",
    "1/3 arc-second",
    "ned_13",
    "elevation/13/",
)


def _locate_audit_json() -> Path:
    env_override = os.environ.get("UHD_AUDIT_JSON", "").strip()
    if env_override:
        p = Path(env_override)
        if p.is_file():
            return p
    local_fixture = REPO_ROOT / "tests" / "fixtures" / "uhd_lidar_coverage_audit.json"
    if local_fixture.is_file():
        return local_fixture
    home_matches = sorted(
        Path.home().glob(".gemini/antigravity/brain/*/scratch/uhd_lidar_coverage_audit.json")
    )
    if home_matches:
        return home_matches[-1]
    pytest.skip("uhd_lidar_coverage_audit.json not found (set UHD_AUDIT_JSON)")


def _load_audit() -> dict[str, Any]:
    return json.loads(_locate_audit_json().read_text(encoding="utf-8"))


def _parent_state_slugs_for_boxes(boxes: list[list[float]]) -> list[str]:
    """Return state/regional base pack slugs in ``REGIONS`` intersecting *boxes*."""
    skip_exact = {
        "us-ca-yosemite",
        "us-nc-pisgah",
        "us-co-front-range",
        "us-wa-olympic",
        "us-ut-wasatch",
        "us-ut-zion",
        "us-ut-bryce",
        "us-ut-moab",
        "us-wy-tetons",
    }
    parents: list[str] = []
    for slug, spec in sorted(REGIONS.items()):
        if slug.startswith(("us-conus-", "ca-")) or slug in skip_exact:
            continue
        rw, rs, re_, rn = spec.bbox
        if any(not (b[2] <= rw or b[0] >= re_ or b[3] <= rs or b[1] >= rn) for b in boxes):
            parents.append(slug)
    return parents


def _hash_bytes(data: bytes) -> dict[str, str]:
    out = {"sha256": hashlib.sha256(data).hexdigest()}
    if _blake3_mod is not None:
        out["blake3"] = _blake3_mod.blake3(data).hexdigest()
    else:
        out["blake3"] = out["sha256"]
    return out


def _validate_uhd_1m_only_sources(urls: list[str], *, target_zooms: tuple[int, ...]) -> None:
    """Reject any non-1m DEM fallback source for UHD z16-z17 builds."""
    if any(z >= 16 for z in target_zooms):
        if not urls:
            raise ValueError("UHD z16-z17 requires at least one verified USGS 3DEP 1m source")
        for url in urls:
            low = url.lower()
            for token in _FORBIDDEN_NON_1M_TOKENS:
                if token in low:
                    raise ValueError(
                        f"Forbidden non-1m fallback source for UHD z16-z17 ({token!r}): {url}"
                    )
            is_1m = ("elevation/1m/" in low) or ("usgs_1m_" in low) or ("_1m_" in low)
            if not is_1m:
                raise ValueError(f"Source does not match USGS 3DEP 1m convention: {url}")


def _encode_terrain_webp(rgb: np.ndarray, *, method: int, quality: int) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(rgb, mode="RGB").save(
        buf, format="WEBP", lossless=True, method=method, quality=quality
    )
    return buf.getvalue()


def _synthetic_mountain_dem(size: int = TILE_SIZE) -> np.ndarray:
    """Generate a realistic 0.1m-quantized mountain DEM with ridges, gullies, and talus."""
    rng = np.random.default_rng(20261223)
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float64)
    elev = (
        1800.0
        + 420.0 * np.sin(xx / 29.0) * np.cos(yy / 33.0)
        + 185.0 * np.sin((xx + yy) / 17.0)
        + 65.0 * np.cos((xx - 1.4 * yy) / 9.5)
        + 18.0 * np.sin(xx / 3.7) * np.sin(yy / 4.1)
        + rng.normal(0.0, 2.4, size=(size, size))
    )
    # Snap strictly to Mapbox Terrain-RGB 0.1m step grid
    return np.round(elev * 10.0) / 10.0


def _validate_uhd_catalog_entry(
    entry: dict[str, Any], *, manifest_schema: str | None = None
) -> list[str]:
    errors: list[str] = []
    effective_schema = entry.get("schema") if "schema" in entry else manifest_schema
    if effective_schema != "nosignal.catalog.v1":
        errors.append(f"bad schema: {effective_schema!r}")
    for key in ("id", "filename", "category", "layer_type", "idx_url", "blake3", "sha256", "idx_sha256"):
        if not isinstance(entry.get(key), str) or not entry[key].strip():
            errors.append(f"missing/empty {key}")
    fname = str(entry.get("filename", ""))
    if not _SLUG_RE.match(fname):
        errors.append(f"invalid UHD filename: {fname!r}")
    if entry.get("category") != "terrain-uhd":
        errors.append(f"unexpected category: {entry.get('category')!r}")
    if entry.get("layer_type") != "terrain-uhd":
        errors.append(f"unexpected layer_type: {entry.get('layer_type')!r}")
    for hkey in ("blake3", "sha256", "idx_sha256"):
        val = str(entry.get(hkey, ""))
        if not _HEX64_RE.match(val):
            errors.append(f"invalid 64-hex {hkey}: {val!r}")
    if not isinstance(entry.get("size_bytes"), int) or entry["size_bytes"] <= 0:
        errors.append("size_bytes must be positive int")
    zmin = entry.get("min_zoom")
    zmax = entry.get("max_zoom")
    if zmin != 16 or zmax not in (16, 17):
        errors.append(f"invalid zoom range: {zmin}..{zmax}")
    overlays = entry.get("overlays_base_packs")
    if not isinstance(overlays, list) or not overlays:
        errors.append("overlays_base_packs must be non-empty list")
    else:
        unknown = [s for s in overlays if s not in REGIONS]
        if unknown:
            errors.append(f"unknown parent state slugs: {unknown}")
    return errors


@dataclass(frozen=True)
class _ArchiveLayer:
    name: str
    bbox: tuple[float, float, float, float]
    min_zoom: int
    max_zoom: int
    tiles: dict[tuple[int, int, int], bytes]


def _bbox_contains_tile(bbox: tuple[float, float, float, float], z: int, x: int, y: int) -> bool:
    tb = mercantile.bounds(x, y, z)
    w, s, e, n = bbox
    return not (tb.east <= w or tb.west >= e or tb.north <= s or tb.south >= n)


def _resolve_multi_zim_tile(
    layers: list[_ArchiveLayer], z: int, x: int, y: int
) -> tuple[str, int, bytes] | None:
    """Resolve ``z17 -> z16 -> z15 base -> z13`` across UHD overlays and base packs."""
    # Prefer UHD overlays first (descending zoom), then base state packs (descending zoom).
    uhd_layers = [lyr for lyr in layers if lyr.min_zoom >= 16]
    base_layers = [lyr for lyr in layers if lyr.min_zoom < 16]
    for group in (uhd_layers, base_layers):
        for pz in range(z, -1, -1):
            dz = z - pz
            px, py = x >> dz, y >> dz
            for lyr in group:
                if pz < lyr.min_zoom or pz > lyr.max_zoom:
                    continue
                if not _bbox_contains_tile(lyr.bbox, pz, px, py):
                    continue
                payload = lyr.tiles.get((pz, px, py))
                if payload is not None:
                    return (lyr.name, pz, payload)
    return None


def _build_chunk_payload(chunk_id: int) -> dict[str, bytes]:
    """Deterministically generate synthetic tile bytes for chunk *chunk_id*."""
    out: dict[str, bytes] = {}
    for i in range(4):
        key = f"tiles/terrain-lidar/16/{chunk_id}/{i}.webp"
        raw = f"uhd-chunk-{chunk_id}-tile-{i}-v1".encode("utf-8") + bytes(
            [(chunk_id * 31 + i * 17 + k) & 0xFF for k in range(64)]
        )
        out[key] = raw
    return out


# ---------------------------------------------------------------------------
# Gate 0 — Registry, Coverage Totals, AK Deferral & 1m-Only Source Guard
# ---------------------------------------------------------------------------


def test_gate0_audit_registry_27_staged_and_ak_deferred() -> None:
    audit = _load_audit()
    sites = audit["sites"]
    assert len(sites) == 28

    staged = [s for s in sites if float(s["cov_km2"]) > 0.0]
    deferred = [s for s in sites if float(s["cov_km2"]) == 0.0]
    assert len(staged) == 27
    assert [s["id"] for s in deferred] == ["ak_chugach_juneau"]

    ak = deferred[0]
    assert ak["cov_km2"] == 0.0
    assert ak["cov_pct"] == 0.0
    assert ak["tnm_total_tiffs"] == 0
    assert ak["n_projects"] == 0
    assert ak["lpc_tiles"] == 8330
    assert ak["cov_source"] == "tnm_verified_0_staged_1m_dem_8330_lpc"

    seen_slugs: set[str] = set()
    z16_only_count = 0
    z1617_count = 0
    for s in staged:
        pack_filename = f"nosignal_terrain_uhd_{s['id']}.zim"
        assert _SLUG_RE.match(pack_filename), f"Invalid slug: {pack_filename}"
        assert pack_filename not in seen_slugs, f"Duplicate slug: {pack_filename}"
        seen_slugs.add(pack_filename)

        assert s["boxes"], f"{s['id']} has no bboxes"
        for w, south, e, north in s["boxes"]:
            assert -180.0 <= w < e <= 180.0, f"Invalid lon bounds for {s['id']}"
            assert -90.0 <= south < north <= 90.0, f"Invalid lat bounds for {s['id']}"

        assert s["tier"] in ("z16", "z16+z17")
        if s["tier"] == "z16":
            z16_only_count += 1
        else:
            z1617_count += 1
        assert s["cov_km2"] > 0.0 and 0.0 < s["cov_pct"] <= 100.0
        assert s["z16_tiles"] > 0 and s["z17_tiles"] > 0
        assert s["rec_gb_m6"] > 0.0 and s["rec_gb_m6"] <= s["rec_gb_m1"]
        assert s["idx_errs"] == [] and s["tnm_errs"] == []

        parents = _parent_state_slugs_for_boxes(s["boxes"])
        assert parents, f"No parent base state packs found for {s['id']}"
        assert all(p in REGIONS for p in parents)

    assert z16_only_count == 12
    assert z1617_count == 15

    # Totals consistency (original_10 + additional_18 == all_28 == staged sums)
    assert audit["original_10"]["count"] == 10
    assert audit["additional_18"]["count"] == 18
    assert audit["all_28"]["count"] == 28
    assert round(sum(s["cov_km2"] for s in staged), 1) == audit["all_28"]["cov_km2"]
    assert round(sum(s["eff_km2"] for s in staged), 1) == audit["all_28"]["eff_km2"]
    assert sum(s["z16_tiles"] for s in staged) == audit["all_28"]["z16_tiles"]
    assert sum(s["z17_tiles"] for s in staged) == audit["all_28"]["z17_tiles"]
    assert round(audit["original_10"]["rec_gb_m6"] + audit["additional_18"]["rec_gb_m6"], 2) == audit["all_28"]["rec_gb_m6"]
    assert round(audit["original_10"]["z1617_gb_m6"] + audit["additional_18"]["z1617_gb_m6"], 2) == audit["all_28"]["z1617_gb_m6"]
    assert len(audit["hi_islands"]) == 5


def test_gate0_strict_1m_only_source_guard() -> None:
    valid_1m = [
        "https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1m/Projects/CA_YosemiteNP_2019_D19/TIFF/USGS_1M_11_x27y418_CA_YosemiteNP_2019_D19.tif"
    ]
    _validate_uhd_1m_only_sources(valid_1m, target_zooms=(16, 17))

    for bad_url in (
        "https://copernicus-dem-30m.s3.amazonaws.com/Copernicus_DSM_COG_10_N37_00_W120_00_DEM/Copernicus_DSM_COG_10_N37_00_W120_00_DEM.tif",
        "https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/13/TIFF/current/n38w120/USGS_13_n38w120.tif",
        "https://example.org/USGS_NED_1/3 arc-second_n38w120.tif",
        "https://example.org/dem_cop30_fallback.tif",
    ):
        with pytest.raises(ValueError):
            _validate_uhd_1m_only_sources([*valid_1m, bad_url], target_zooms=(16,))

    with pytest.raises(ValueError):
        _validate_uhd_1m_only_sources([], target_zooms=(16, 17))


# ---------------------------------------------------------------------------
# Gate 1 — Lossless WebP m6/q100, Slope Filter & .zim/.zim.idx Integrity
# ---------------------------------------------------------------------------


def test_gate1_terrain_rgb_webp_m6_q100_lossless_roundtrip_and_size() -> None:
    elev = _synthetic_mountain_dem(TILE_SIZE)
    # Inject extreme valid land elevations: Death Valley (-86.3 m) & summit (4421.1 m)
    elev[0, 0] = -86.3
    elev[0, 1] = 0.0
    elev[0, 2] = 4421.1
    elev[0, 3] = 8848.9

    rgb = encode_terrain_rgb(elev)
    bytes_m6 = _encode_terrain_webp(rgb, method=6, quality=100)
    bytes_m1 = _encode_terrain_webp(rgb, method=1, quality=50)

    reloaded_rgb = np.asarray(Image.open(io.BytesIO(bytes_m6)).convert("RGB"), dtype=np.uint8)
    assert np.array_equal(rgb, reloaded_rgb), "WebP m6/q100 altered Terrain-RGB pixels"

    decoded_orig = decode_terrain_rgb(rgb)
    decoded = decode_terrain_rgb(reloaded_rgb)
    # Exact 0.0 m lossless WebP roundtrip (RGB channels and decoded elevations identical)
    assert float(np.max(np.abs(decoded - decoded_orig))) == 0.0
    # IEEE-754 float64 delta vs raw 0.1m input grid is strictly < 1e-9 m (0.0 m rounded)
    max_abs_err = float(np.max(np.abs(decoded - elev)))
    assert max_abs_err < 1e-9, f"Expected ~0.0 m roundtrip error, got {max_abs_err} m"
    assert len(bytes_m6) <= len(bytes_m1), (
        f"Expected WebP m6/q100 ({len(bytes_m6)} B) <= m1/q50 ({len(bytes_m1)} B)"
    )


def test_gate1_selective_slope_filter_8deg_omits_flat_retains_steep() -> None:
    lat_deg = 37.75
    z = 16
    m_per_px = 156543.03392 * np.cos(np.radians(lat_deg)) / (2**z)

    # Flat valley meadow (~1.5 deg slope < 8.0 deg threshold -> OMIT)
    yy, xx = np.mgrid[0:BUF, 0:BUF].astype(np.float32)
    flat_slope_rad = np.radians(1.5)
    flat_buf = 1200.0 + xx * m_per_px * np.tan(flat_slope_rad)
    assert compute_buf_max_slope_deg(flat_buf, z, lat_deg) < 8.0

    # Steep granite wall (~38 deg slope >= 8.0 deg threshold -> RETAIN)
    steep_slope_rad = np.radians(38.0)
    steep_buf = 1200.0 + yy * m_per_px * np.tan(steep_slope_rad)
    assert compute_buf_max_slope_deg(steep_buf, z, lat_deg) >= 8.0


def test_gate1_zim_container_and_idx_offset_parity(tmp_path: Path) -> None:
    elev = _synthetic_mountain_dem(TILE_SIZE)
    webp_bytes = _encode_terrain_webp(encode_terrain_rgb(elev), method=6, quality=100)
    zim_path = tmp_path / "nosignal_terrain_uhd_ca_yosemite.zim"
    tile_rel = "tiles/terrain-lidar/16/11002/25344.webp"

    with Creator(str(zim_path)).config_indexing(False, "eng").config_compression(Compression.none) as creator:
        creator.set_mainpath("index.html")
        creator.add_item(
            _BytesItem(
                "index.html",
                "UHD",
                "text/html",
                b"<!doctype html><html><body>UHD</body></html>",
                compress=True,
            )
        )
        creator.add_item(
            _BytesItem(
                "map-config.json",
                "Config",
                "application/json",
                json.dumps({"region": "ca_yosemite", "title": "Yosemite UHD", "bounds": [-119.9, 37.5, -119.2, 38.18]}).encode(),
                compress=True,
            )
        )
        creator.add_item(_BytesItem(tile_rel, tile_rel, "image/webp", webp_bytes, compress=False))
        for k, v in (
            ("Name", "nosignal_terrain_uhd_ca_yosemite"),
            ("Title", "Yosemite UHD 1m"),
            ("Description", "Synthetic UHD test pack"),
            ("Creator", "NoSignalMaps"),
            ("Publisher", "NoSignalMaps"),
            ("Language", "eng"),
        ):
            creator.add_metadata(k, v)

    assert not list(tmp_path.glob("*.pmtiles"))
    arc = Archive(str(zim_path))
    assert arc.check() is True

    idx = build_zim_spatial_index(zim_path)
    assert idx["schema"] == "terrazim.zim-idx.v1"
    assert idx["zim_filename"] == zim_path.name
    assert idx["size_bytes"] == zim_path.stat().st_size
    assert idx["tile_count"] == 1
    raw_from_idx = read_tile_by_zim_index(zim_path, idx, "terrain-lidar", 16, 11002, 25344)
    assert raw_from_idx == webp_bytes


class _BytesItem(Item):
    """Minimal libzim Creator item wrapper."""

    def __init__(self, path: str, title: str, mimetype: str, content: bytes, *, compress: bool) -> None:
        super().__init__()
        self._path = path
        self._title = title
        self._mimetype = mimetype
        self._content = content
        self._compress = compress

    def get_path(self) -> str:
        return self._path

    def get_title(self) -> str:
        return self._title

    def get_mimetype(self) -> str:
        return self._mimetype

    def get_contentprovider(self) -> StringProvider:
        return StringProvider(self._content)

    def get_hints(self) -> dict[Hint, bool]:
        return {Hint.COMPRESS: self._compress}


# ---------------------------------------------------------------------------
# Gate 2 — Chunk Checkpointing, BLAKE3/SHA-256 & Preemption Recovery
# ---------------------------------------------------------------------------


def _run_chunked_job(
    ckpt_dir: Path,
    chunk_ids: list[int],
    *,
    fail_on_chunk: int | None = None,
) -> tuple[dict[str, bytes], list[int], list[int]]:
    """Execute/resume chunked build with atomic ``.tmp`` writes and hash manifests."""
    ckpt_dir.mkdir(parents=True, exist_ok=True)
    skipped: list[int] = []
    computed: list[int] = []
    merged: dict[str, bytes] = {}

    for cid in chunk_ids:
        data_path = ckpt_dir / f"chunk_{cid:04d}.json"
        manifest_path = ckpt_dir / f"chunk_{cid:04d}.manifest.json"
        tmp_path = ckpt_dir / f"chunk_{cid:04d}.json.tmp"

        # Clean orphaned .tmp left by prior SIGTERM preemption.
        if tmp_path.exists():
            tmp_path.unlink()

        if data_path.is_file() and manifest_path.is_file():
            raw = data_path.read_bytes()
            man = json.loads(manifest_path.read_text(encoding="utf-8"))
            digests = _hash_bytes(raw)
            if man.get("blake3") == digests["blake3"] and man.get("sha256") == digests["sha256"]:
                skipped.append(cid)
                decoded = json.loads(raw.decode("utf-8"))
                for k, v in decoded.items():
                    merged[k] = bytes.fromhex(v)
                continue

        if fail_on_chunk == cid:
            tmp_path.write_bytes(b"{corrupt-partial-sigterm")
            raise RuntimeError(f"Simulated SIGTERM preemption during chunk {cid}")

        computed.append(cid)
        chunk_tiles = _build_chunk_payload(cid)
        raw = json.dumps({k: v.hex() for k, v in sorted(chunk_tiles.items())}, sort_keys=True).encode("utf-8")
        digests = _hash_bytes(raw)
        tmp_path.write_bytes(raw)
        os.replace(tmp_path, data_path)
        man_tmp = manifest_path.with_suffix(".manifest.json.tmp")
        man_tmp.write_text(
            json.dumps(
                {
                    "chunk_id": cid,
                    "size_bytes": len(raw),
                    "tile_count": len(chunk_tiles),
                    "blake3": digests["blake3"],
                    "sha256": digests["sha256"],
                },
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        os.replace(man_tmp, manifest_path)
        merged.update(chunk_tiles)

    return dict(sorted(merged.items())), skipped, computed


def test_gate2_chunk_checkpoint_preemption_resume_and_determinism(tmp_path: Path) -> None:
    chunk_ids = [0, 1, 2, 3]
    clean_tiles, clean_skipped, clean_computed = _run_chunked_job(tmp_path / "clean", chunk_ids)
    assert clean_skipped == []
    assert clean_computed == [0, 1, 2, 3]

    # Run with simulated SIGTERM preemption on chunk 2 (leaves corrupt .tmp).
    ckpt = tmp_path / "preempted"
    with pytest.raises(RuntimeError, match="Simulated SIGTERM preemption"):
        _run_chunked_job(ckpt, chunk_ids, fail_on_chunk=2)
    assert (ckpt / "chunk_0002.json.tmp").exists()

    # Additionally corrupt chunk 1's payload on disk to verify hash check catches bit-rot.
    c1 = ckpt / "chunk_0001.json"
    c1.write_bytes(c1.read_bytes()[:-4] + b"XXXX")

    # Resume: must skip verified chunks [0, 3? No, 3 not written yet -> skip 0 only] and recompute [1, 2, 3].
    resumed_tiles, skipped, computed = _run_chunked_job(ckpt, chunk_ids)
    assert skipped == [0]
    assert computed == [1, 2, 3]
    assert not (ckpt / "chunk_0002.json.tmp").exists()

    # Bit-identical merged tile set & per-tile BLAKE3 digests vs clean run.
    assert set(resumed_tiles.keys()) == set(clean_tiles.keys())
    clean_digests = {k: _hash_bytes(v)["blake3"] for k, v in clean_tiles.items()}
    resumed_digests = {k: _hash_bytes(v)["blake3"] for k, v in resumed_tiles.items()}
    assert resumed_digests == clean_digests


# ---------------------------------------------------------------------------
# Gate 4 — nosignal.catalog.v1 Schema & Multi-ZIM Priority/Fallback
# ---------------------------------------------------------------------------


def test_gate4_catalog_v1_uhd_schema_validation() -> None:
    valid_hash = "a" * 64
    good_entry = {
        "id": "terrain-uhd-ca-yosemite-2026-12",
        "filename": "nosignal_terrain_uhd_ca_yosemite.zim",
        "category": "terrain-uhd",
        "layer_type": "terrain-uhd",
        "overlays_base_packs": ["us-ca", "us-nv"],
        "min_zoom": 16,
        "max_zoom": 17,
        "size_bytes": 1_152_125_337,
        "blake3": valid_hash,
        "sha256": "b" * 64,
        "idx_url": "https://bootstrap.nosignalmaps.com/packs/maps/terrain-uhd/2026-12/nosignal_terrain_uhd_ca_yosemite.zim.idx",
        "idx_sha256": "c" * 64,
    }
    # Schema valid at manifest root (no per-entry schema required) and when repeated per-entry.
    assert _validate_uhd_catalog_entry(good_entry, manifest_schema="nosignal.catalog.v1") == []
    assert _validate_uhd_catalog_entry({**good_entry, "schema": "nosignal.catalog.v1"}) == []

    bad_cases = [
        ({**good_entry, "schema": "legacy.v0"}, "schema"),
        ({**good_entry, "category": "terrain"}, "category"),
        ({**good_entry, "layer_type": "terrain_uhd_overlay"}, "layer_type"),
        ({**good_entry, "filename": "yosemite_uhd.zim"}, "filename"),
        ({**good_entry, "blake3": "not-a-hash"}, "blake3"),
        ({**good_entry, "overlays_base_packs": ["us-mars"]}, "unknown parent"),
        ({**good_entry, "min_zoom": 14}, "zoom"),
        ({**good_entry, "max_zoom": 18}, "zoom"),
        ({**good_entry, "idx_url": ""}, "idx_url"),
    ]
    for mutated, expected_substr in bad_cases:
        errs = _validate_uhd_catalog_entry(mutated, manifest_schema="nosignal.catalog.v1")
        assert errs and any(expected_substr in e for e in errs), f"Expected {expected_substr} error, got {errs}"


def test_gate4_multi_zim_priority_and_fallback_resolution() -> None:
    uhd_bbox = (-119.9, 37.5, -119.2, 38.18)
    ca_bbox = (-124.48, 32.53, -114.13, 42.01)

    t17 = next(mercantile.tiles(-119.60, 37.73, -119.59, 37.74, [17]))
    t16 = mercantile.parent(t17)
    t15 = mercantile.parent(t16)
    t13 = mercantile.parent(t15, zoom=13)

    uhd_full = _ArchiveLayer(
        name="nosignal_terrain_uhd_ca_yosemite.zim",
        bbox=uhd_bbox,
        min_zoom=16,
        max_zoom=17,
        tiles={
            (17, t17.x, t17.y): b"uhd-z17",
            (16, t16.x, t16.y): b"uhd-z16",
        },
    )
    uhd_z16_only = _ArchiveLayer(
        name="nosignal_terrain_uhd_ca_yosemite.zim",
        bbox=uhd_bbox,
        min_zoom=16,
        max_zoom=16,
        tiles={(16, t16.x, t16.y): b"uhd-z16"},
    )
    base_state = _ArchiveLayer(
        name="nosignal_terrain_us_ca.zim",
        bbox=ca_bbox,
        min_zoom=8,
        max_zoom=15,
        tiles={
            (15, t15.x, t15.y): b"base-z15",
            (13, t13.x, t13.y): b"base-z13",
        },
    )
    base_z13_only = _ArchiveLayer(
        name="nosignal_terrain_us_ca.zim",
        bbox=ca_bbox,
        min_zoom=8,
        max_zoom=13,
        tiles={(13, t13.x, t13.y): b"base-z13"},
    )

    # 1. z17 -> hits UHD z17
    assert _resolve_multi_zim_tile([uhd_full, base_state], 17, t17.x, t17.y) == (
        uhd_full.name, 17, b"uhd-z17"
    )
    # 2. z17 on z16-only pack -> falls back to UHD z16
    assert _resolve_multi_zim_tile([uhd_z16_only, base_state], 17, t17.x, t17.y) == (
        uhd_z16_only.name, 16, b"uhd-z16"
    )
    # 3. z17 with base only -> falls back to base z15
    assert _resolve_multi_zim_tile([base_state], 17, t17.x, t17.y) == (
        base_state.name, 15, b"base-z15"
    )
    # 4. z17 when base lacks z14-z15 -> falls back to base z13
    assert _resolve_multi_zim_tile([base_z13_only], 17, t17.x, t17.y) == (
        base_z13_only.name, 13, b"base-z13"
    )


# ---------------------------------------------------------------------------
# Script Contracts & Hygiene Self-Check
# ---------------------------------------------------------------------------


def test_gate0_gate4_fleet_and_sync_script_contracts(tmp_path: Path) -> None:
    for script in (FLEET_SCRIPT, SYNC_SCRIPT):
        assert script.is_file(), f"Missing script: {script}"
        assert os.access(script, os.X_OK), f"Script not executable: {script}"
        chk = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True, check=False)
        assert chk.returncode == 0, f"bash -n failed for {script}: {chk.stderr}"

    fleet_src = FLEET_SCRIPT.read_text(encoding="utf-8")
    for token in (
        "--confirm-billable",
        "--dry-run",
        "--selective-lidar-slope-deg",
        "--checkpoint-dir /out/checkpoints",
        "--no-pmtiles",
        "on_preempt",
        "sync_checkpoints",
        "self_delete",
        "REGION_VCPU_LIMIT",
    ):
        assert token in fleet_src, f"Missing hook {token!r} in gcp_fleet_build.sh"

    sync_src = SYNC_SCRIPT.read_text(encoding="utf-8")
    for token in (
        "--staging-dir",
        "--downloads-dir",
        "--r2-prefix",
        "--r2-shard",
        "--push-r2",
        "packs/maps/${LAYER}/${VERSION_TAG}",
        "RCLONE_CONFIG_R2_ACCESS_KEY_ID",
        "RCLONE_CONFIG_R2_SECRET_ACCESS_KEY",
        "publish_one_file \"${idx_path}\"",
        "publish_one_file \"${zim_path}\"",
    ):
        assert token in sync_src, f"Missing hook {token!r} in sync_drive_to_nas_and_r2.sh"

    # Dry-run guardrail check on sync script with terrain-uhd R2 prefix (no rclone call)
    res = subprocess.run(
        [
            str(SYNC_SCRIPT),
            "--dry-run",
            "--push-r2",
            "--staging-dir",
            str(tmp_path / "staging"),
            "--downloads-dir",
            str(tmp_path / "downloads"),
            "--r2-prefix",
            "packs/maps/terrain-uhd/2026-12",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"sync_drive_to_nas_and_r2.sh dry-run failed: {res.stderr}"


def test_gate1_assemble_uhd_pack_map_config_and_webp_method_contract(tmp_path: Path) -> None:
    """Verify real assemble_uhd_pack emits viewer-compatible map-config.json & method=6 default."""
    import tarfile
    import blake3
    from terrazim.uhd_lidar import DEFAULT_WEBP_METHOD, assemble_uhd_pack, get_uhd_pack

    assert DEFAULT_WEBP_METHOD == 6, f"Expected DEFAULT_WEBP_METHOD == 6, got {DEFAULT_WEBP_METHOD}"

    for pack_id, expected_zooms in (("ca_yosemite", (16, 17)), ("pnw_cascades_olympics", (16,))):
        spec = get_uhd_pack(pack_id)
        chunks_dir = tmp_path / pack_id / "chunks"
        out_dir = tmp_path / pack_id / "out"
        chunks_dir.mkdir(parents=True)
        out_dir.mkdir(parents=True)

        # Synthesize a valid lossless Terrain-RGB tile for each zoom in the first box
        b0 = spec.boxes[0]
        cx = (b0[0] + b0[2]) * 0.5
        cy = (b0[1] + b0[3]) * 0.5
        tile_root = tmp_path / pack_id / "stage"
        elev_grid = np.full((TILE_SIZE, TILE_SIZE), 2150.5, dtype=np.float32)
        rgb = encode_terrain_rgb(elev_grid)
        buf = io.BytesIO()
        Image.fromarray(rgb, mode="RGB").save(buf, format="WEBP", lossless=True, quality=100, method=6)
        tile_webp = buf.getvalue()

        tar_path = chunks_dir / "b00_c0000.tar"
        written_rels: list[str] = []
        for z in expected_zooms:
            t = mercantile.tile(cx, cy, z)
            rel = f"tiles/terrain-lidar/{z}/{t.x}/{t.y}.webp"
            p = tile_root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(tile_webp)
            written_rels.append(rel)

        with tarfile.open(tar_path, "w") as tf:
            for rel in sorted(written_rels):
                tf.add(tile_root / rel, arcname=rel)

        raw_tar = tar_path.read_bytes()
        b3 = blake3.blake3(raw_tar).hexdigest()
        s256 = hashlib.sha256(raw_tar).hexdigest()
        (chunks_dir / "b00_c0000.blake3").write_text(f"{b3}  b00_c0000.tar\n", encoding="utf-8")
        (chunks_dir / "b00_c0000.sha256").write_text(f"{s256}  b00_c0000.tar\n", encoding="utf-8")
        (chunks_dir / "b00_c0000.manifest.json").write_text(
            json.dumps(
                {
                    "schema": "nosignal.uhd-chunk-manifest.v1",
                    "pack_id": f"nosignal_terrain_uhd_{spec.id}",
                    "slug": spec.id,
                    "chunk_id": "b00_c0000",
                    "zooms": list(expected_zooms),
                    "artifact": {
                        "tar_filename": "b00_c0000.tar",
                        "tar_bytes": len(raw_tar),
                        "blake3": b3,
                        "sha256": s256,
                    },
                }
            ),
            encoding="utf-8",
        )

        pack_manifest = assemble_uhd_pack(
            pack_id,
            chunks_dir=chunks_dir,
            out_dir=out_dir,
            workers=1,
            expected_chunks=1,
        )
        zim_path = out_dir / spec.zim_name
        idx_path = out_dir / spec.idx_name
        assert zim_path.is_file() and idx_path.is_file()
        assert pack_manifest["tile_count"] == len(written_rels)

        arch = Archive(str(zim_path))
        assert arch.check()
        cfg = json.loads(bytes(arch.get_entry_by_path("map-config.json").get_item().content).decode("utf-8"))
        assert cfg["schema"] == "terrazim.map-config.v1"
        assert cfg["dataOnly"] is True
        assert cfg["layerKind"] == "terrazim"
        assert cfg["layerType"] == "terrain-uhd"
        assert cfg["bounds"] == list(spec.envelope_bbox)
        assert cfg["uhdBounds"] == list(spec.envelope_bbox)
        assert len(cfg["uhdBounds"]) == 4 and all(isinstance(v, (int, float)) for v in cfg["uhdBounds"])
        assert cfg["boxes"] == [list(b) for b in spec.boxes]
        assert cfg["lidarMinZoom"] == min(expected_zooms)
        assert cfg["lidarMaxZoom"] == max(expected_zooms)
        assert cfg["uhdLidarMaxZoom"] == max(expected_zooms)
        assert cfg["terrainMaxZoom"] == 15
        assert cfg["sources"] == {"terrainLidar": "tiles/terrain-lidar/{z}/{x}/{y}.webp"}
        assert cfg["overlaysBasePacks"] == list(spec.parent_states)

        idx = json.loads(idx_path.read_text(encoding="utf-8"))
        assert idx["schema"] == "terrazim.zim-idx.v1"
        assert idx["zim_filename"] == spec.zim_name
        assert idx["tile_count"] == len(written_rels)


def test_gate0_uhd_fleet_script_requires_gcp_project_env() -> None:
    uhd_fleet = REPO_ROOT / "scripts" / "gcp_uhd_fleet_build.sh"
    assert uhd_fleet.is_file()
    chk = subprocess.run(["bash", "-n", str(uhd_fleet)], capture_output=True, text=True, check=False)
    assert chk.returncode == 0, f"bash -n failed: {chk.stderr}"

    help_res = subprocess.run(["bash", str(uhd_fleet), "--help"], capture_output=True, text=True, check=False)
    assert help_res.returncode == 0, f"--help failed: {help_res.stderr}"

    clean_env = {k: v for k, v in os.environ.items() if k not in ("GCP_PROJECT", "GCP_PROJECT_ID")}
    no_proj = subprocess.run(
        ["bash", str(uhd_fleet), "--dry-run"],
        env=clean_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert no_proj.returncode != 0
    assert "GCP_PROJECT" in no_proj.stderr


def test_hygiene_no_secrets_or_forbidden_tokens() -> None:
    from tests.test_public_repo_hygiene import FORBIDDEN_PATTERNS

    secret_patterns = (
        ("aws_access_key", re.compile("AKIA" + "[0-9A-Z]{16}")),
        ("pem_private_key", re.compile("-----BEGIN " + "[A-Z ]*PRIVATE KEY-----")),
    )
    all_patterns = (*FORBIDDEN_PATTERNS, *secret_patterns)
    targets = (
        Path(__file__),
        SPEC_DOC,
        REPO_ROOT / "docs" / "UHD_LIDAR_CLOUD_PLAN.md",
        REPO_ROOT / "scripts" / "gcp_uhd_fleet_build.sh",
        REPO_ROOT / "terrazim" / "uhd_lidar.py",
    )
    for target in targets:
        if not target.exists():
            continue
        text = target.read_text(encoding="utf-8")
        for line_no, line in enumerate(text.splitlines(), 1):
            for rule_name, pat in all_patterns:
                assert not pat.search(line), f"{target.name}:{line_no} [{rule_name}] matched forbidden pattern"
