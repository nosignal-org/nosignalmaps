"""openZIM 6.3 packager for optional `--data-only` public lands & boundaries `.zim` archives."""

from __future__ import annotations

import hashlib
import json
import math
import struct
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from libzim.reader import Archive
from libzim.writer import Compression, Creator, Hint, Item, StringProvider
from shapely.geometry import shape

from terrazim.config import DIST_DIR
from terrazim.fetch.boundaries import (
    BOUNDARIES_DISCLAIMER,
    BOUNDARIES_SCHEMA,
    reject_commercial_aggregator,
)
from terrazim.zim.pack import MAX_DESC_LEN, MAX_TITLE_LEN, generate_illustration_48x48
from terrazim.zim.viewer_pack import build_data_only_stub_html
from terrazim.zim.zim_index import ZIM_MAGIC, _read_cstr

BOUNDARIES_CONFIG_SCHEMA = "nosignal.boundaries-config.v1"


class _UncompressedBytesItem(Item):
    """openZIM item stored uncompressed for zero-copy `.zim.idx` byte-range slicing."""

    def __init__(self, path: str, title: str, mimetype: str, data: bytes, *, compress: bool = False) -> None:
        super().__init__()
        self._path = path
        self._title = title
        self._mimetype = mimetype
        self._data = data
        self._compress = compress

    def get_path(self) -> str:
        return self._path

    def get_title(self) -> str:
        return self._title

    def get_mimetype(self) -> str:
        return self._mimetype

    def get_contentprovider(self) -> StringProvider:
        return StringProvider(self._data)

    def get_hints(self) -> dict[Hint, int]:
        return {
            Hint.FRONT_ARTICLE: 1 if self._path == "index.html" else 0,
            Hint.COMPRESS: 1 if self._compress else 0,
        }


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            blk = f.read(4 * 1024 * 1024)
            if not blk:
                break
            h.update(blk)
    return h.hexdigest()


def build_boundaries_spatial_cells(
    fc: dict[str, Any],
    *,
    cell_deg: float = 0.25,
) -> dict[str, Any]:
    """Build a compact coarse spatial grid index for client-side polygon pre-filtering."""
    step = max(0.05, float(cell_deg))
    cells: dict[str, dict[str, Any]] = {}

    for feat in fc.get("features") or []:
        geom = feat.get("geometry")
        props = feat.get("properties") or {}
        pid = str(props.get("parcel_id") or feat.get("id") or "")
        if not geom or not pid:
            continue
        try:
            minx, miny, maxx, maxy = shape(geom).bounds
        except Exception:
            continue
        gx0 = int(math.floor(minx / step))
        gy0 = int(math.floor(miny / step))
        gx1 = int(math.floor(maxx / step))
        gy1 = int(math.floor(maxy / step))
        for gx in range(gx0, gx1 + 1):
            for gy in range(gy0, gy1 + 1):
                cid = f"{gx}:{gy}"
                bucket = cells.get(cid)
                if bucket is None:
                    bucket = {
                        "bounds": [
                            round(gx * step, 4),
                            round(gy * step, 4),
                            round((gx + 1) * step, 4),
                            round((gy + 1) * step, 4),
                        ],
                        "count": 0,
                        "parcel_ids": [],
                    }
                    cells[cid] = bucket
                bucket["count"] += 1
                if pid not in bucket["parcel_ids"]:
                    bucket["parcel_ids"].append(pid)

    return {
        "schema": "nosignal.boundaries-grid.v1",
        "cell_deg": step,
        "cell_count": len(cells),
        "cells": dict(sorted(cells.items())),
    }


def _extract_uncompressed_entry_ranges(
    zim_path: Path,
    target_paths: frozenset[str],
) -> tuple[str, dict[str, list[int]]]:
    """Locate exact `[offset, length]` ranges of uncompressed content entries in an openZIM 6.3 file."""
    ranges: dict[str, list[int]] = {}
    with zim_path.open("rb") as f:
        hdr = f.read(80)
        if len(hdr) < 80:
            raise ValueError(f"Truncated ZIM header in {zim_path}")
        magic, maj, minv = struct.unpack("<IHH", hdr[:8])
        if magic != ZIM_MAGIC:
            raise ValueError(f"Invalid ZIM magic {hex(magic)} in {zim_path}")
        entry_count, cluster_count, url_ptr_pos, _title_ptr_pos, cluster_ptr_pos = struct.unpack(
            "<IIQQQ", hdr[24:56]
        )
        f.seek(url_ptr_pos)
        url_ptrs = struct.unpack(f"<{entry_count}Q", f.read(entry_count * 8))
        f.seek(cluster_ptr_pos)
        cluster_ptrs = struct.unpack(f"<{cluster_count}Q", f.read(cluster_count * 8))

        content_targets: dict[str, tuple[int, int]] = {}
        for ptr in url_ptrs:
            f.seek(ptr)
            head = f.read(4)
            if len(head) < 4:
                continue
            mime, _plen, ns = struct.unpack("<HBB", head)
            if mime in (0xFFFF, 0xFFFE, 0xFFFD):
                continue
            _rev, cnum, bnum = struct.unpack("<III", f.read(12))
            url = _read_cstr(f)
            if ns == ord("C") and url in target_paths:
                content_targets[url] = (cnum, bnum)

        for url, (cnum, bnum) in content_targets.items():
            if cnum < 0 or cnum >= cluster_count:
                continue
            cpos = cluster_ptrs[cnum]
            f.seek(cpos)
            info = f.read(1)[0]
            comp = info & 0x0F
            if comp not in (0, 1):
                continue
            ext = bool(info & 0x10)
            esz = 8 if ext else 4
            first_off = struct.unpack("<Q" if ext else "<I", f.read(esz))[0]
            n_offsets = first_off // esz
            if n_offsets < 2 or bnum < 0 or bnum + 1 >= n_offsets:
                continue
            rest = struct.unpack(f"<{n_offsets - 1}{'Q' if ext else 'I'}", f.read((n_offsets - 1) * esz))
            offsets = [first_off, *rest]
            off = cpos + 1 + offsets[bnum]
            length = offsets[bnum + 1] - offsets[bnum]
            if length > 0:
                ranges[url] = [off, length]

    return f"{maj}.{minv}", ranges


def build_boundaries_zim_index(
    zim_path: Path,
    output_idx_path: Path | None = None,
) -> dict[str, Any]:
    """Emit a compact `<archive>.zim.idx` sidecar for a boundaries `.zim` archive."""
    zim_path = Path(zim_path)
    if not zim_path.is_file():
        raise FileNotFoundError(f"ZIM file not found: {zim_path}")
    idx_path = Path(output_idx_path) if output_idx_path is not None else Path(f"{zim_path}.idx")

    archive = Archive(str(zim_path))
    map_config: dict[str, Any] = {}
    if archive.has_entry_by_path("map-config.json"):
        raw = bytes(archive.get_entry_by_path("map-config.json").get_item().content)
        map_config = json.loads(raw.decode("utf-8"))

    zim_version, entry_ranges = _extract_uncompressed_entry_ranges(
        zim_path,
        frozenset({"data/boundaries.geojson", "data/boundaries_index.json", "map-config.json"}),
    )

    counts = map_config.get("counts") or {}
    payload: dict[str, Any] = {
        "schema": "terrazim.zim-idx.v1",
        "layer_kind": "boundaries",
        "zim_filename": zim_path.name,
        "zim_version": zim_version,
        "size_bytes": zim_path.stat().st_size,
        "sha256": _file_sha256(zim_path),
        "region": map_config.get("region") or zim_path.stem,
        "title": map_config.get("title") or zim_path.stem,
        "bounds": map_config.get("bounds"),
        "not_legal_survey": bool(map_config.get("notLegalSurvey", True)),
        "pii_stripped": bool(map_config.get("piiStripped", True)),
        "feature_count": int(counts.get("features", 0)),
        "tile_count": 0,
        "tiers": {},
        "entries": dict(sorted(entry_ranges.items())),
    }
    idx_path.parent.mkdir(parents=True, exist_ok=True)
    idx_path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    return payload


def read_boundary_entry_by_zim_index(
    zim_path: Path,
    index_data: dict[str, Any],
    entry_path: str = "data/boundaries.geojson",
) -> bytes | None:
    """Slice raw entry bytes directly from *zim_path* using `.zim.idx` byte offsets."""
    rng = (index_data.get("entries") or {}).get(entry_path)
    if not isinstance(rng, list) or len(rng) != 2:
        return None
    off, length = int(rng[0]), int(rng[1])
    if off < 0 or length <= 0:
        return None
    with Path(zim_path).open("rb") as f:
        f.seek(off)
        return f.read(length)


def build_boundaries_map_config(
    region: str,
    title: str,
    normalized_fc: dict[str, Any],
    *,
    data_only: bool = True,
) -> dict[str, Any]:
    """Construct `map-config.json` for a `nosignal_lands_<region>.zim` archive."""
    meta = normalized_fc.get("metadata") if isinstance(normalized_fc.get("metadata"), dict) else {}
    bounds = meta.get("bounds")
    center: list[float] | None = None
    if isinstance(bounds, list) and len(bounds) == 4:
        center = [round((bounds[0] + bounds[2]) * 0.5, 6), round((bounds[1] + bounds[3]) * 0.5, 6)]

    return {
        "schema": BOUNDARIES_CONFIG_SCHEMA,
        "layerKind": "boundaries",
        "region": region,
        "title": title,
        "dataOnly": bool(data_only),
        "bounds": bounds,
        "center": center,
        "notLegalSurvey": True,
        "piiStripped": bool(meta.get("pii_stripped", True)),
        "disclaimer": BOUNDARIES_DISCLAIMER,
        "licenseClasses": list(meta.get("license_classes") or []),
        "sourceIds": list(meta.get("source_ids") or []),
        "sourceTiers": sorted((meta.get("counts_by_source_tier") or {}).keys()),
        "ownershipClasses": sorted((meta.get("counts_by_ownership_class") or {}).keys()),
        "counts": {
            "features": int(meta.get("feature_count", len(normalized_fc.get("features") or []))),
            "by_ownership_class": dict(meta.get("counts_by_ownership_class") or {}),
            "by_public_access": dict(meta.get("counts_by_public_access") or {}),
            "by_source_tier": dict(meta.get("counts_by_source_tier") or {}),
            "stripped_pii_fields": int(meta.get("stripped_pii_field_count", 0)),
        },
        "sources": {
            "boundaries": "data/boundaries.geojson",
            "boundariesIndex": "data/boundaries_index.json",
        },
    }


def build_boundaries_zim(
    region: str,
    normalized_fc: dict[str, Any],
    *,
    zim_path: Path | None = None,
    dist_dir: Path | None = None,
    title: str | None = None,
    data_only: bool = True,
    write_idx: bool = True,
    cell_deg: float = 0.25,
) -> dict[str, Any]:
    """Pack a normalized `nosignal.boundaries.v1` collection into a `--data-only` `.zim` (+ `.zim.idx`).

    Explicitly produces zero `.pmtiles` files and enforces commercial aggregator rejection.
    """
    meta = normalized_fc.get("metadata") if isinstance(normalized_fc.get("metadata"), dict) else {}
    reject_commercial_aggregator(meta.get("source_ids"), meta.get("provider"), meta.get("vendor"))
    if meta.get("schema") != BOUNDARIES_SCHEMA:
        raise ValueError(
            f"Expected normalized boundaries schema '{BOUNDARIES_SCHEMA}', got {meta.get('schema')!r}"
        )

    slug = region.strip().lower().replace("_", "-")
    slug_under = slug.replace("-", "_")
    out_zim = Path(zim_path) if zim_path is not None else (DIST_DIR / f"nosignal_lands_{slug_under}.zim")
    out_zim.parent.mkdir(parents=True, exist_ok=True)

    full_title = (title or f"Public Lands: {slug}").strip()
    zim_title = full_title[:MAX_TITLE_LEN]
    zim_desc = f"Offline public lands & open parcels for {slug} (not a legal survey)"[:MAX_DESC_LEN]

    map_config = build_boundaries_map_config(slug, full_title, normalized_fc, data_only=data_only)
    grid_index = build_boundaries_spatial_cells(normalized_fc, cell_deg=cell_deg)

    if dist_dir is not None:
        stage_dir = Path(dist_dir)
        (stage_dir / "data").mkdir(parents=True, exist_ok=True)
        (stage_dir / "map-config.json").write_text(
            json.dumps(map_config, separators=(",", ":")), encoding="utf-8"
        )
        (stage_dir / "data" / "boundaries.geojson").write_text(
            json.dumps(normalized_fc, separators=(",", ":")), encoding="utf-8"
        )
        (stage_dir / "data" / "boundaries_index.json").write_text(
            json.dumps(grid_index, separators=(",", ":")), encoding="utf-8"
        )

    stub_html = build_data_only_stub_html(
        project="boundaries",
        title=full_title,
        region=slug,
        bounds=meta.get("bounds"),
        extra_summary=f"{meta.get('feature_count', 0)} boundary features · PII stripped · Not a legal survey.",
    )
    stub_bytes = stub_html.encode("utf-8")
    mc_bytes = json.dumps(map_config, separators=(",", ":")).encode("utf-8")
    geo_bytes = json.dumps(normalized_fc, separators=(",", ":")).encode("utf-8")
    grid_bytes = json.dumps(grid_index, separators=(",", ":")).encode("utf-8")

    # Disable compression at creator level so GeoJSON/index entries support raw Range slicing via .zim.idx
    creator = Creator(str(out_zim))
    creator.config_nbworkers(2)
    creator.config_compression(Compression.none)
    with creator:
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", f"nosignal_lands_{slug_under}")
        creator.add_metadata("Title", zim_title)
        creator.add_metadata("Description", zim_desc)
        creator.add_metadata(
            "LongDescription",
            f"{full_title}. Contains normalized Tier 1-3 public lands, open-data parcels (PII stripped), "
            f"and administrative/special-use/maritime boundaries. {BOUNDARIES_DISCLAIMER}",
        )
        creator.add_metadata("Creator", "NoSignalMaps")
        creator.add_metadata("Publisher", "NoSignalMaps")
        creator.add_metadata("Language", "eng")
        creator.add_metadata("Date", datetime.now(timezone.utc).strftime("%Y-%m-%d"))
        creator.add_metadata("Tags", "boundaries;public-lands;parcels;offline;maps;nosignalmaps")
        creator.add_metadata("Source", ", ".join(meta.get("source_ids") or ["open-data"]))
        creator.add_illustration(generate_illustration_48x48(), 48, 48)

        creator.add_item(_UncompressedBytesItem("index.html", full_title, "text/html", stub_bytes, compress=False))
        creator.add_item(_UncompressedBytesItem("map-config.json", "Map Config", "application/json", mc_bytes, compress=False))
        creator.add_item(
            _UncompressedBytesItem(
                "data/boundaries.geojson", "Boundaries GeoJSON", "application/geo+json", geo_bytes, compress=False
            )
        )
        creator.add_item(
            _UncompressedBytesItem(
                "data/boundaries_index.json",
                "Boundaries Spatial Index",
                "application/json",
                grid_bytes,
                compress=False,
            )
        )

    idx_payload: dict[str, Any] | None = None
    idx_path: Path | None = None
    if write_idx:
        idx_path = Path(f"{out_zim}.idx")
        idx_payload = build_boundaries_zim_index(out_zim, idx_path)

    return {
        "zim_path": str(out_zim),
        "zim_bytes": out_zim.stat().st_size,
        "idx_path": str(idx_path) if idx_path else None,
        "idx_bytes": idx_path.stat().st_size if idx_path and idx_path.exists() else 0,
        "layer_kind": "boundaries",
        "data_only": bool(data_only),
        "not_legal_survey": True,
        "pii_stripped": bool(meta.get("pii_stripped", True)),
        "feature_count": int(meta.get("feature_count", 0)),
        "cell_count": int(grid_index["cell_count"]),
        "counts_by_ownership_class": dict(meta.get("counts_by_ownership_class") or {}),
        "source_ids": list(meta.get("source_ids") or []),
        "pmtiles_emitted": False,
        "idx_entries": sorted((idx_payload or {}).get("entries", {}).keys()),
    }
