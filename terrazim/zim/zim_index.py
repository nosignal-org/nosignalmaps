"""Pure-Python openZIM 6.3 spatial byte-offset sidecar (`.zim.idx`) builder and reader."""

from __future__ import annotations

import hashlib
import json
import math
import re
import struct
from pathlib import Path
from typing import Any

from libzim.reader import Archive

ZIM_MAGIC = 0x44D495A
_TILE_RE = re.compile(r"^tiles/([^/]+)/(\d+)/(\d+)/(\d+)\.(?:webp|avif|png|jpg|jpeg|pbf|mvt)$")
_IMAGERY_TILE_RE = re.compile(r"^tiles/(\d+)/(\d+)/(\d+)\.(?:webp|avif|png|jpg|jpeg)$")
_VECTOR_TILE_RE = re.compile(r"^tiles/(\d+)/(\d+)/(\d+)\.(?:pbf|mvt)$")
_LAND_TILE_RE = re.compile(r"^land-tiles/(\d+)/(\d+)/(\d+)\.pbf$")
_TERRAIN_MARINE_RE = re.compile(r"^terrain/(\d+)/(\d+)/(\d+)\.webp$")
_S102_MARINE_RE = re.compile(r"^terrain-s102/(\d+)/(\d+)/(\d+)\.webp$")


def _tile_xyz_to_bounds(z: int, x: int, y: int) -> tuple[float, float, float, float]:
    """Convert slippy map tile `(z, x, y)` to geographic `[west, south, east, north]`."""
    n = float(1 << z)
    west = (x / n) * 360.0 - 180.0
    east = ((x + 1) / n) * 360.0 - 180.0
    north = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * y / n))))
    south = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * (y + 1) / n))))
    return (west, south, east, north)


def _read_cstr(f: Any) -> str:
    chunks: list[bytes] = []
    while True:
        buf = f.read(256)
        if not buf:
            break
        nul = buf.find(b"\x00")
        if nul >= 0:
            chunks.append(buf[:nul])
            break
        chunks.append(buf)
    return b"".join(chunks).decode("utf-8", errors="replace")


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            blk = f.read(4 * 1024 * 1024)
            if not blk:
                break
            h.update(blk)
    return h.hexdigest()


def build_zim_spatial_index(
    zim_path: Path,
    output_idx_path: Path | None = None,
) -> dict[str, Any]:
    """Build a compact `.zim.idx` JSON sidecar mapping tile `(z/x/y)` -> `[offset, length]`.

    Parses openZIM 6.3 directory entries, follows TileAliaser redirect entries to their
    canonical content blobs, and records exact file byte ranges into uncompressed clusters
    (`Compression.none`) for zero-duplication HTTP `Range` / Iroh byte extraction.
    """
    zim_path = Path(zim_path)
    if not zim_path.is_file():
        raise FileNotFoundError(f"ZIM file not found: {zim_path}")

    resolved_idx_path = (
        Path(output_idx_path) if output_idx_path is not None else Path(f"{zim_path}.idx")
    )

    map_config: dict[str, Any] = {}
    meta: dict[str, str] = {}
    archive = Archive(str(zim_path))
    for k in ("Name", "Title", "Region", "Description"):
        try:
            raw = archive.get_metadata(k)
            meta[k] = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
        except Exception:
            pass
    if archive.has_entry_by_path("map-config.json"):
        mc_bytes = bytes(archive.get_entry_by_path("map-config.json").get_item().content)
        map_config = json.loads(mc_bytes.decode("utf-8"))

    content_entries: dict[int, tuple[str, int, int]] = {}
    redirect_entries: dict[int, tuple[str, int]] = {}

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

        for idx, ptr in enumerate(url_ptrs):
            f.seek(ptr)
            head = f.read(4)
            if len(head) < 4:
                continue
            mime, _plen, ns = struct.unpack("<HBB", head)
            if mime == 0xFFFF:
                _rev, target_idx = struct.unpack("<II", f.read(8))
                url = _read_cstr(f)
                if ns == ord("C"):
                    redirect_entries[idx] = (url, target_idx)
            elif mime in (0xFFFE, 0xFFFD):
                continue
            else:
                _rev, cnum, bnum = struct.unpack("<III", f.read(12))
                url = _read_cstr(f)
                if ns == ord("C"):
                    content_entries[idx] = (url, cnum, bnum)

        cluster_cache: dict[int, tuple[int, bool, list[int]]] = {}
        compressed_clusters: set[int] = set()
        compressed_cluster_codes: set[int] = set()

        def _get_blob_range(cnum: int, bnum: int) -> tuple[int, int] | None:
            if cnum < 0 or cnum >= cluster_count:
                return None
            cached = cluster_cache.get(cnum)
            if cached is None:
                cpos = cluster_ptrs[cnum]
                f.seek(cpos)
                info = f.read(1)[0]
                comp = info & 0x0F
                if comp not in (0, 1):
                    # Compressed cluster (LZMA=4 / Zstd=5); cannot serve directly via raw Range slice
                    compressed_clusters.add(cnum)
                    compressed_cluster_codes.add(comp)
                    cluster_cache[cnum] = (comp, False, [])
                    return None
                ext = bool(info & 0x10)
                esz = 8 if ext else 4
                first_off = struct.unpack("<Q" if ext else "<I", f.read(esz))[0]
                # Blob offset table starts immediately after clusterInfo byte; count = first_off // esz
                n_offsets = first_off // esz
                if n_offsets < 2:
                    cluster_cache[cnum] = (comp, ext, [])
                    return None
                remaining = n_offsets - 1
                rest_offsets = struct.unpack(
                    ("<" if True else "") + f"{remaining}{'Q' if ext else 'I'}",
                    f.read(remaining * esz),
                )
                offsets = [first_off, *rest_offsets]
                cached = (comp, ext, offsets)
                cluster_cache[cnum] = cached
            comp, _ext, offsets = cached
            if comp not in (0, 1) or bnum < 0 or bnum + 1 >= len(offsets):
                return None
            cpos = cluster_ptrs[cnum]
            off = cpos + 1 + offsets[bnum]
            length = offsets[bnum + 1] - offsets[bnum]
            if length <= 0:
                return None
            return (off, length)

        def _resolve_target(idx: int) -> tuple[str, int, int] | None:
            seen: set[int] = set()
            cur = idx
            while cur in redirect_entries:
                if cur in seen:
                    return None
                seen.add(cur)
                _, cur = redirect_entries[cur]
            return content_entries.get(cur)

        low_zim = zim_path.name.lower()
        cfg_project_lc = str(map_config.get("project") or "").strip().lower()
        layer_type_lc = str(map_config.get("layerType") or map_config.get("layer_type") or "").strip().lower()
        layer_kind_raw = str(map_config.get("layerKind") or map_config.get("layer_kind") or "").strip()
        layer_kind_lc = layer_kind_raw.lower()
        is_marine_archive = (
            low_zim.startswith("nosignal_marine")
            or low_zim.startswith("marinezim")
            or cfg_project_lc in ("marinezim", "marine")
            or layer_kind_lc.startswith("marine")
            or layer_type_lc.startswith("marine")
        )

        tiers: dict[str, dict[str, list[int]]] = {}
        tile_count = 0
        compressed_tile_count = 0
        bounds_by_zoom: dict[int, list[float]] = {}

        all_indices = list(content_entries.keys()) + list(redirect_entries.keys())
        for idx in all_indices:
            url = content_entries[idx][0] if idx in content_entries else redirect_entries[idx][0]
            m = _TILE_RE.match(url)
            if m:
                tier_name, z_s, x_s, y_s = m.group(1), m.group(2), m.group(3), m.group(4)
                if tier_name == "streetzim":
                    tier_name = "streets"
            else:
                mi = _IMAGERY_TILE_RE.match(url)
                if mi:
                    tier_name, z_s, x_s, y_s = "imagery", mi.group(1), mi.group(2), mi.group(3)
                else:
                    mv = _VECTOR_TILE_RE.match(url)
                    if mv:
                        tier_name = "marine-enc" if is_marine_archive else "streets"
                        z_s, x_s, y_s = mv.group(1), mv.group(2), mv.group(3)
                    else:
                        ml = _LAND_TILE_RE.match(url)
                        if ml:
                            tier_name, z_s, x_s, y_s = "land-tiles", ml.group(1), ml.group(2), ml.group(3)
                        else:
                            mt = _TERRAIN_MARINE_RE.match(url)
                            if mt:
                                tier_name, z_s, x_s, y_s = "terrain", mt.group(1), mt.group(2), mt.group(3)
                            else:
                                ms = _S102_MARINE_RE.match(url)
                                if not ms:
                                    continue
                                tier_name, z_s, x_s, y_s = "terrain-s102", ms.group(1), ms.group(2), ms.group(3)

            resolved = _resolve_target(idx)
            if resolved is None:
                continue
            _, cnum, bnum = resolved
            rng = _get_blob_range(cnum, bnum)
            if rng is None:
                cached_c = cluster_cache.get(cnum)
                if cached_c is not None and cached_c[0] not in (0, 1):
                    compressed_tile_count += 1
                continue
            tiers.setdefault(tier_name, {})[f"{z_s}/{x_s}/{y_s}"] = [rng[0], rng[1]]
            tile_count += 1
            z_i, x_i, y_i = int(z_s), int(x_s), int(y_s)
            tw, ts, te, tn = _tile_xyz_to_bounds(z_i, x_i, y_i)
            cur_b = bounds_by_zoom.get(z_i)
            if cur_b is None:
                bounds_by_zoom[z_i] = [tw, ts, te, tn]
            else:
                if tw < cur_b[0]:
                    cur_b[0] = tw
                if ts < cur_b[1]:
                    cur_b[1] = ts
                if te > cur_b[2]:
                    cur_b[2] = te
                if tn > cur_b[3]:
                    cur_b[3] = tn

    if layer_type_lc in ("terrain-uhd", "terrain_uhd") or "terrain_uhd" in low_zim or "terrain-uhd" in low_zim:
        resolved_layer_kind: str | None = "terrain-uhd"
    elif (
        layer_type_lc in ("marine-s102-uhd", "marine_s102_uhd", "s102-uhd")
        or layer_kind_lc in ("marine-s102-uhd", "marine_s102_uhd", "s102-uhd")
        or "s102_uhd" in low_zim
        or "bathy_uhd" in low_zim
    ):
        resolved_layer_kind = "marine-s102-uhd"
    elif (
        layer_type_lc == "routing"
        or layer_kind_lc == "routing"
        or cfg_project_lc == "routing"
        or low_zim.startswith(("nosignal_routing", "routing_"))
        or "_routing_" in low_zim
    ):
        resolved_layer_kind = "routing"
    elif (
        layer_type_lc == "addresses"
        or layer_kind_lc == "addresses"
        or cfg_project_lc == "addresses"
        or low_zim.startswith(("nosignal_addresses", "addresses_", "overture_addresses"))
        or "_addresses_" in low_zim
    ):
        resolved_layer_kind = "addresses"
    elif (
        layer_type_lc in ("streets", "streetzim")
        or layer_kind_lc in ("streets", "streetzim")
        or cfg_project_lc in ("streetzim", "streets")
        or (not is_marine_archive and "streets" in tiers)
        or low_zim.startswith(("streetzim", "osm-", "nosignal_streets"))
        or bool(map_config.get("tileLanguages") or map_config.get("tile_languages"))
    ):
        resolved_layer_kind = "streets"
    else:
        resolved_layer_kind = layer_kind_raw or None

    resolved_bounds = map_config.get("bounds")
    if (
        not (
            isinstance(resolved_bounds, list)
            and len(resolved_bounds) == 4
            and all(isinstance(v, (int, float)) for v in resolved_bounds)
        )
        and bounds_by_zoom
    ):
        tightest_z = max(bounds_by_zoom.keys())
        resolved_bounds = [round(v, 6) for v in bounds_by_zoom[tightest_z]]

    range_sliceable = tile_count > 0 and compressed_tile_count == 0
    range_slicing_warning: str | None = None
    if compressed_tile_count > 0:
        comp_names = {4: "LZMA", 5: "Zstd"}
        codecs = ", ".join(comp_names.get(c, f"comp={c}") for c in sorted(compressed_cluster_codes))
        range_slicing_warning = (
            f"{compressed_tile_count} tile(s) across {len(compressed_clusters)} compressed cluster(s) "
            f"({codecs}) cannot be HTTP 206 byte-range sliced directly; repack with uncompressed "
            f"clusters (Compression.none) before generating a range-sliceable .zim.idx."
        )

    raw_boxes = (
        map_config.get("uhdCoverageBoxes")
        or map_config.get("uhd_coverage_boxes")
        or map_config.get("coverage_boxes")
        or map_config.get("boxes")
        or map_config.get("uhdBounds")
        or map_config.get("uhd_bounds")
    )
    uhd_boxes: list[list[float]] | None = None
    if isinstance(raw_boxes, list) and raw_boxes:
        if len(raw_boxes) == 4 and all(isinstance(v, (int, float)) for v in raw_boxes):
            uhd_boxes = [[float(v) for v in raw_boxes]]
        else:
            parsed_boxes = [
                [float(v) for v in b]
                for b in raw_boxes
                if isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b)
            ]
            if parsed_boxes:
                uhd_boxes = parsed_boxes

    raw_overlays = map_config.get("overlaysBasePacks") or map_config.get("overlays_base_packs")
    overlays_base: list[str] | None = (
        [str(s) for s in raw_overlays if str(s).strip()]
        if isinstance(raw_overlays, list) and raw_overlays
        else None
    )

    payload: dict[str, Any] = {
        "schema": "terrazim.zim-idx.v1",
        "zim_filename": zim_path.name,
        "zim_version": f"{maj}.{minv}",
        "size_bytes": zim_path.stat().st_size,
        "sha256": _file_sha256(zim_path),
        "region": map_config.get("region") or meta.get("Name") or zim_path.stem,
        "title": map_config.get("title") or meta.get("Title") or zim_path.stem,
        "bounds": resolved_bounds,
        "tile_count": tile_count,
        "compressed_tile_count": compressed_tile_count,
        "range_sliceable": range_sliceable,
        **({"range_slicing_warning": range_slicing_warning} if range_slicing_warning else {}),
        **({"layer_kind": resolved_layer_kind} if resolved_layer_kind else {}),
        **({"data_only": bool(map_config["dataOnly"])} if isinstance(map_config.get("dataOnly"), bool) else {}),
        **({"uhd_coverage_boxes": uhd_boxes} if uhd_boxes else {}),
        **({"overlays_base_packs": overlays_base} if overlays_base else {}),
        "tiers": tiers,
    }

    resolved_idx_path.parent.mkdir(parents=True, exist_ok=True)
    resolved_idx_path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    return payload


def read_tile_by_zim_index(
    zim_path: Path,
    index_data: dict[str, Any],
    tier: str,
    z: int,
    x: int,
    y: int,
) -> bytes | None:
    """Read raw tile bytes directly from *zim_path* using `.zim.idx` byte offsets."""
    tiers_obj = index_data.get("tiers") or {}
    tier_map = tiers_obj.get(tier)
    if not isinstance(tier_map, dict) and tier in ("marine-s102", "marine-s102-uhd"):
        tier_map = tiers_obj.get("terrain-s102")
    elif not isinstance(tier_map, dict) and tier == "marine-bathy":
        tier_map = tiers_obj.get("terrain")
    elif not isinstance(tier_map, dict) and tier == "streetzim":
        tier_map = tiers_obj.get("streets")
    if not isinstance(tier_map, dict):
        return None
    entry = tier_map.get(f"{z}/{x}/{y}")
    if not isinstance(entry, list) or len(entry) != 2:
        return None
    off, length = int(entry[0]), int(entry[1])
    if off < 0 or length <= 0:
        return None
    with Path(zim_path).open("rb") as f:
        f.seek(off)
        return f.read(length)
