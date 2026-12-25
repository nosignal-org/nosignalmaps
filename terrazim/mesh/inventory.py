"""Archive/tile inventory, BLAKE3 cache, node identity, Iroh ticket, and storage telemetry."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import threading
from typing import Any

from libzim.reader import Archive

from terrazim.mesh.blake3 import (
    CHUNK_SIZE_BYTES,
    hash_file_blake3_and_sha256,
    verify_file_blake3,
)
from terrazim.mesh.policy import atomic_write_json

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_IDX_HEADER_READ_BYTES = 8192
_IDX_FALLBACK_MAX_BYTES = 2 * 1024 * 1024
_TIERS_BOUNDARY_RE = re.compile(r',\s*"tiers"\s*:')


def _read_idx_header_metadata(idx_path: Path, idx_bytes: int | None = None) -> dict[str, Any]:
    """Read top-level metadata from a ``.zim.idx`` JSON file without loading huge ``tiers`` maps."""
    try:
        file_size = int(idx_bytes) if idx_bytes is not None else int(idx_path.stat().st_size)
        with idx_path.open("rb") as fh:
            head = fh.read(_IDX_HEADER_READ_BYTES).decode("utf-8", errors="replace")
    except OSError:
        return {}

    m = _TIERS_BOUNDARY_RE.search(head)
    if m is not None:
        try:
            meta = json.loads(head[: m.start()] + "}")
            if isinstance(meta, dict):
                return meta
        except Exception:
            pass

    if file_size <= _IDX_FALLBACK_MAX_BYTES:
        try:
            meta = json.loads(idx_path.read_text(encoding="utf-8"))
            if isinstance(meta, dict):
                return meta
        except Exception:
            pass
    return {}


def load_or_create_node_key(state_dir: Path, lock: threading.RLock) -> dict[str, str]:
    """Load or deterministically generate ``node_key.json`` using Python stdlib only."""
    key_path = Path(state_dir) / "node_key.json"
    with lock:
        if key_path.is_file():
            try:
                data = json.loads(key_path.read_text(encoding="utf-8"))
                nid = str(data.get("node_id") or "").strip().lower()
                if _HEX64_RE.match(nid):
                    return {
                        "node_id": nid,
                        "short_id": str(data.get("short_id") or nid[:12]),
                        "created_at": str(data.get("created_at") or datetime.now(timezone.utc).isoformat()),
                    }
            except Exception:
                pass

        seed = os.urandom(32)
        node_id = hashlib.sha256(b"openmapzim-node-ed25519-v1:" + seed).hexdigest()
        payload = {
            "node_id": node_id,
            "short_id": node_id[:12],
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        atomic_write_json(key_path, payload)
        return payload


def build_iroh_ticket(short_id: str, advertised_addr: str, blake3_root: str) -> str:
    """Build a compact QR-compatible Iroh ticket URI (< 120 bytes)."""
    addr = advertised_addr.strip() or "127.0.0.1:8093"
    return f"iroh://{short_id}@{addr}/{blake3_root}"


def is_private_track_path(path_or_name: Path | str) -> bool:
    """Return True if *path_or_name* belongs to private personal tracks (excluded from public mesh/catalog)."""
    if isinstance(path_or_name, Path):
        parts_low = [p.lower() for p in path_or_name.parts]
        name_low = path_or_name.name.lower()
    else:
        raw = str(path_or_name).replace("\\", "/")
        parts_low = [p.lower() for p in raw.split("/") if p]
        name_low = parts_low[-1] if parts_low else raw.lower()
    if any(p == "private-tracks" for p in parts_low):
        return True
    if name_low.startswith("personal_tracks"):
        return True
    return False


def _infer_project(filename: str) -> str:
    low = Path(filename).name.lower()
    if (
        low.startswith("nosignal_viewer")
        or low.startswith("nosignal_ui_")
        or low.startswith("openmapzim_viewer")
        or low.startswith("openmapzim_ui_ham")
    ):
        return "viewer"
    if low.startswith("nosignal_landcover_") or low.startswith("terrazim_landcover_"):
        return "landcover"
    if low.startswith("rf_clutter_"):
        return "rf_clutter"
    if (
        low.startswith("ham_live_")
        or low.startswith("ham_callsigns_")
        or low.startswith("ham_static_")
        or low.startswith("rf_cell_deadzones_")
        or low.startswith("nosignal_ham_")
    ):
        return "ham"
    if (
        low.startswith("nosignal_basemap")
        or low.startswith("openmapzim_world_base")
        or low.startswith("openmapzim_basemap")
        or "basemap" in low
    ):
        return "basemap"
    if low.startswith("nosignal_trails") or low.startswith("terrazim_trails"):
        return "trails"
    if low.startswith("nosignal_imagery") or low.startswith("terrazim_imagery"):
        return "imagery"
    if low.startswith("nosignal_lands") or low.startswith("terrazim_public_lands"):
        return "boundaries"
    if low.startswith("nosignal_marine") or low.startswith("marinezim"):
        return "marinezim"
    if (
        low.startswith("nosignal_routing")
        or low.startswith("routing_")
        or "_routing_" in low
    ):
        return "routing"
    if (
        low.startswith("nosignal_addresses")
        or low.startswith("addresses_")
        or low.startswith("overture_addresses")
        or "_addresses_" in low
    ):
        return "addresses"
    if (
        low.startswith("nosignal_streets")
        or "_streets_" in low
        or low.startswith("streetzim")
        or low.startswith("osm-")
    ):
        return "streetzim"
    if low.startswith("field-manual-vault") or "manual" in low:
        return "manuals"
    if (
        low.startswith("wikipedia")
        or low.startswith("wikimed")
        or low.startswith("ifixit")
        or low.startswith("zimgit")
        or low.startswith("gutenberg")
        or low.startswith("stackoverflow")
        or low.startswith("nomad")
    ):
        return "knowledge"
    return "terrazim"


def _read_zim_metadata(zpath: Path) -> tuple[str | None, str | None, list[float] | None, bool]:
    try:
        archive = Archive(str(zpath))
    except Exception:
        return None, None, None, False

    region: str | None = None
    title: str | None = None
    bounds: list[float] | None = None
    data_only = False
    for key, target in (("Name", "region"), ("Title", "title")):
        try:
            raw = archive.get_metadata(key)
            val = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
            if val.strip():
                if target == "region":
                    region = val.strip()
                else:
                    title = val.strip()
        except Exception:
            pass
    try:
        if archive.has_entry_by_path("map-config.json"):
            mc_raw = bytes(archive.get_entry_by_path("map-config.json").get_item().content)
            mc = json.loads(mc_raw.decode("utf-8"))
            if isinstance(mc, dict):
                if isinstance(mc.get("region"), str) and mc["region"].strip():
                    region = mc["region"].strip()
                if isinstance(mc.get("title"), str) and mc["title"].strip():
                    title = mc["title"].strip()
                if isinstance(mc.get("bounds"), list) and len(mc["bounds"]) == 4:
                    bounds = [float(x) for x in mc["bounds"]]
                if isinstance(mc.get("dataOnly"), bool):
                    data_only = mc["dataOnly"]
    except Exception:
        pass
    return region, title, bounds, data_only


def _dir_size_and_count(
    root: Path,
    *,
    exclude_dirs: tuple[Path, ...] = (),
) -> tuple[int, int]:
    if not root.exists() or not root.is_dir():
        return 0, 0
    resolved_excludes = tuple(p.resolve() for p in exclude_dirs if p is not None)
    total_bytes = 0
    item_count = 0
    stack: list[Path] = [root]
    while stack:
        cur = stack.pop()
        try:
            cur_resolved = cur.resolve()
        except OSError:
            continue
        if any(cur_resolved == ex or ex in cur_resolved.parents for ex in resolved_excludes):
            continue
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            st = entry.stat(follow_symlinks=False)
                            total_bytes += int(st.st_size)
                            item_count += 1
                    except OSError:
                        continue
        except OSError:
            continue
    return total_bytes, item_count


class ArchiveInventory:
    """Non-blocking BLAKE3 archive scanner and storage calculator."""

    def __init__(
        self,
        *,
        downloads_dir: Path | None,
        extra_scan_dirs: list[Path] | None = None,
        regions_root: Path | None,
        cache_dir: Path | None,
        state_dir: Path,
        lock: threading.RLock,
        advertise_addr: str = "127.0.0.1:8093",
    ) -> None:
        self.downloads_dir = Path(downloads_dir) if downloads_dir is not None else None
        self.extra_scan_dirs: list[Path] = [Path(p) for p in (extra_scan_dirs or [])]
        self.regions_root = Path(regions_root) if regions_root is not None else None
        self.cache_dir = Path(cache_dir) if cache_dir is not None else None
        self.state_dir = Path(state_dir)
        self.lock = lock
        self._scan_lock = threading.Lock()
        self.advertise_addr = advertise_addr
        self.cache_path = self.state_dir / "blake3_cache.json"

        self._cache: dict[str, dict[str, Any]] = {}
        self._by_root: dict[str, tuple[Path, dict[str, Any]]] = {}
        self._last_archive_count = 0

        self._load_cache()

    def _load_cache(self) -> None:
        with self.lock:
            if self.cache_path.is_file():
                try:
                    raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        self._cache = {
                            str(k): dict(v) for k, v in raw.items() if isinstance(v, dict)
                        }
                except Exception:
                    self._cache = {}

    def _resolve_downloads_dir(self) -> Path | None:
        if self.downloads_dir is not None:
            return self.downloads_dir
        if self.regions_root is not None:
            cand = self.regions_root / "downloads"
            if cand.is_dir():
                return cand
        return None

    def cached_archive_count(self) -> int:
        with self.lock:
            return self._last_archive_count

    def scan_inventory(self, *, refresh: bool = False, short_id: str = "") -> dict[str, Any]:
        """Scan ``downloads_dir`` for ``.zim`` and ``.zim.idx`` files.

        All file I/O and BLAKE3 chunk hashing runs **outside** ``self.lock``,
        serialized by ``self._scan_lock`` so concurrent cold requests share the cache.
        """
        with self._scan_lock:
            return self._scan_inventory_serialized(refresh=refresh, short_id=short_id)

    def set_scan_dirs(self, downloads_dir: Path | None, extra_scan_dirs: list[Path]) -> None:
        with self.lock:
            self.downloads_dir = Path(downloads_dir) if downloads_dir is not None else None
            self.extra_scan_dirs = [Path(p) for p in extra_scan_dirs]

    def _scan_inventory_serialized(self, *, refresh: bool = False, short_id: str = "") -> dict[str, Any]:
        with self.lock:
            cache_snapshot: dict[str, dict[str, Any]] = {} if refresh else dict(self._cache)
            extra_dirs = list(self.extra_scan_dirs)

        ddir = self._resolve_downloads_dir()
        scan_candidates: list[tuple[Path, bool]] = []
        if ddir is not None and ddir.is_dir():
            for p in sorted(ddir.glob("*.zim")):
                if p.is_file() and not is_private_track_path(p):
                    scan_candidates.append((p, True))
        seen_names: set[str] = {p.name for p, _ in scan_candidates}
        for ex_dir in extra_dirs:
            if ex_dir.is_dir():
                for p in sorted(ex_dir.glob("*.zim")):
                    if p.is_file() and not is_private_track_path(p) and p.name not in seen_names:
                        seen_names.add(p.name)
                        scan_candidates.append((p, False))

        archives: list[dict[str, Any]] = []
        new_cache: dict[str, dict[str, Any]] = {}
        new_by_root: dict[str, tuple[Path, dict[str, Any]]] = {}

        for zpath, is_primary in scan_candidates:
            try:
                st = zpath.stat()
            except OSError:
                continue
            size_bytes = int(st.st_size)
            mtime_ns = int(st.st_mtime_ns)
            cached = cache_snapshot.get(zpath.name)

            cache_hit = (
                not refresh
                and cached is not None
                and int(cached.get("size_bytes", -1)) == size_bytes
                and int(cached.get("mtime_ns", -1)) == mtime_ns
                and _HEX64_RE.match(str(cached.get("blake3_root") or ""))
            )
            if cache_hit:
                assert cached is not None
                b3_root = str(cached["blake3_root"])
                sha256_hex = str(cached.get("sha256") or "")
                chunk_count = int(cached.get("chunk_count") or 0)
            else:
                hashed = hash_file_blake3_and_sha256(zpath, chunk_size=CHUNK_SIZE_BYTES)
                b3_root = str(hashed["blake3_root"])
                sha256_hex = str(hashed["sha256"])
                chunk_count = int(hashed["chunk_count"])

            idx_path = Path(f"{zpath}.idx")
            idx_present = idx_path.is_file()
            idx_bytes: int | None = None
            idx_mtime_ns: int | None = None
            if idx_present:
                try:
                    idx_st = idx_path.stat()
                    idx_bytes = int(idx_st.st_size)
                    idx_mtime_ns = int(idx_st.st_mtime_ns)
                except OSError:
                    idx_present = False

            idx_cache_hit = (
                cache_hit
                and cached is not None
                and cached.get("idx_present") == idx_present
                and cached.get("idx_bytes") == idx_bytes
                and cached.get("idx_mtime_ns") == idx_mtime_ns
                and "region" in cached
                and "title" in cached
            )

            idx_tile_count: int | None = None
            idx_region: str | None = None
            idx_title: str | None = None
            idx_bounds: list[float] | None = None
            idx_data_only: bool | None = None

            if idx_cache_hit:
                assert cached is not None
                raw_tc = cached.get("idx_tile_count")
                idx_tile_count = int(raw_tc) if raw_tc is not None else None
                raw_reg = cached.get("region")
                idx_region = str(raw_reg) if isinstance(raw_reg, str) and raw_reg else None
                raw_title = cached.get("title")
                idx_title = str(raw_title) if isinstance(raw_title, str) and raw_title else None
                raw_bounds = cached.get("bounds")
                if isinstance(raw_bounds, list) and len(raw_bounds) == 4:
                    idx_bounds = [float(x) for x in raw_bounds]
                data_only = bool(cached.get("data_only", False))
            else:
                if idx_present:
                    idx_meta = _read_idx_header_metadata(idx_path, idx_bytes=idx_bytes)
                    if idx_meta:
                        if idx_meta.get("tile_count") is not None:
                            try:
                                idx_tile_count = int(idx_meta["tile_count"])
                            except (TypeError, ValueError):
                                pass
                        if isinstance(idx_meta.get("region"), str) and idx_meta["region"].strip():
                            idx_region = idx_meta["region"].strip()
                        if isinstance(idx_meta.get("title"), str) and idx_meta["title"].strip():
                            idx_title = idx_meta["title"].strip()
                        if isinstance(idx_meta.get("bounds"), list) and len(idx_meta["bounds"]) == 4:
                            try:
                                idx_bounds = [float(x) for x in idx_meta["bounds"]]
                            except (TypeError, ValueError):
                                pass
                        if isinstance(idx_meta.get("data_only"), bool):
                            idx_data_only = idx_meta["data_only"]

                cached_data_only = cached.get("data_only") if (cache_hit and cached is not None) else None
                need_zim_meta = (
                    idx_region is None
                    or idx_title is None
                    or idx_bounds is None
                    or (idx_data_only is None and not isinstance(cached_data_only, bool))
                )
                z_data_only = False
                if need_zim_meta:
                    z_region, z_title, z_bounds, z_data_only = _read_zim_metadata(zpath)
                    idx_region = idx_region or z_region
                    idx_title = idx_title or z_title
                    idx_bounds = idx_bounds or z_bounds

                if idx_data_only is not None:
                    data_only = idx_data_only
                elif isinstance(cached_data_only, bool):
                    data_only = cached_data_only
                else:
                    data_only = z_data_only

            region = idx_region or zpath.stem
            title = idx_title or zpath.stem

            cache_entry: dict[str, Any] = {
                "size_bytes": size_bytes,
                "mtime_ns": mtime_ns,
                "blake3_root": b3_root,
                "sha256": sha256_hex,
                "chunk_size_bytes": CHUNK_SIZE_BYTES,
                "chunk_count": chunk_count,
                "idx_present": idx_present,
                "idx_bytes": idx_bytes,
                "idx_mtime_ns": idx_mtime_ns,
                "idx_tile_count": idx_tile_count,
                "region": region,
                "title": title,
                "bounds": idx_bounds,
                "data_only": bool(data_only),
            }
            new_cache[zpath.name] = cache_entry

            if not cache_hit:
                with self.lock:
                    self._cache[zpath.name] = cache_entry
                    atomic_write_json(self.cache_path, self._cache)

            entry: dict[str, Any] = {
                "filename": zpath.name,
                "project": _infer_project(zpath.name),
                "data_only": bool(data_only),
                "region": region,
                "title": title,
                "size_bytes": size_bytes,
                "blake3_root": b3_root,
                "sha256": sha256_hex,
                "chunk_size_bytes": CHUNK_SIZE_BYTES,
                "chunk_count": chunk_count,
                "verified_chunks": chunk_count,
                "idx_present": idx_present,
                "idx_filename": idx_path.name if idx_present else None,
                "idx_bytes": idx_bytes,
                "idx_tile_count": idx_tile_count,
                "bounds": idx_bounds,
                "pinned": True,
                "path_role": "primary_downloads" if is_primary else "mounted_share",
                "source_dir": str(zpath.parent),
                "deletable": bool(is_primary and os.access(zpath.parent, os.W_OK)),
                "iroh_ticket": build_iroh_ticket(short_id, self.advertise_addr, b3_root),
                "download_url": f"/downloads/{zpath.name}",
            }
            archives.append(entry)
            new_by_root[b3_root] = (zpath, entry)

        with self.lock:
            cache_changed = refresh or new_cache != self._cache
            self._cache = new_cache
            self._by_root = new_by_root
            self._last_archive_count = len(archives)
            if cache_changed:
                atomic_write_json(self.cache_path, new_cache)

        return {
            "schema": "openmapzim.inventory.v1",
            "archive_count": len(archives),
            "verified_count": len(archives),
            "archives": archives,
        }

    def resolve_blob(self, blake3_root: str, *, short_id: str = "") -> tuple[Path, dict[str, Any]] | None:
        root = blake3_root.strip().lower()
        if not _HEX64_RE.match(root):
            return None
        with self.lock:
            found = self._by_root.get(root)
        if found is not None and found[0].is_file():
            return found
        self.scan_inventory(refresh=False, short_id=short_id)
        with self.lock:
            found = self._by_root.get(root)
        if found is not None and found[0].is_file():
            return found
        return None

    def verify_blob(self, blake3_root: str, *, short_id: str = "") -> tuple[int, dict[str, Any]]:
        """Re-read the archive in 1 KiB chunks outside the state lock and verify its BLAKE3 root."""
        resolved = self.resolve_blob(blake3_root, short_id=short_id)
        if resolved is None:
            return 404, {
                "error": f"Unknown BLAKE3 blob root: {blake3_root}",
                "code": "BLOB_NOT_FOUND",
            }
        zpath, _entry = resolved
        if not zpath.is_file():
            return 404, {
                "error": f"Archive file missing on disk: {zpath.name}",
                "code": "BLOB_NOT_FOUND",
            }

        result = verify_file_blake3(zpath, blake3_root, chunk_size=CHUNK_SIZE_BYTES)
        if not result["verified"]:
            return 409, {
                "blake3_root": result["blake3_root"],
                "computed_blake3_root": result["computed_blake3_root"],
                "filename": zpath.name,
                "verified": False,
                "chunk_size_bytes": CHUNK_SIZE_BYTES,
                "chunk_count": result["chunk_count"],
                "verified_chunks": 0,
                "size_bytes": result["size_bytes"],
                "error": "Archive on disk failed BLAKE3 1 KiB chunk verification.",
                "code": "BLAKE3_MISMATCH",
            }
        return 200, {
            "blake3_root": result["blake3_root"],
            "filename": zpath.name,
            "verified": True,
            "chunk_size_bytes": CHUNK_SIZE_BYTES,
            "chunk_count": result["chunk_count"],
            "verified_chunks": result["verified_chunks"],
            "size_bytes": result["size_bytes"],
        }

    def get_storage_payload(self, *, short_id: str = "") -> dict[str, Any]:
        """Compute storage consumption across downloads, regions/tiles, slicer cache, and state."""
        ddir = self._resolve_downloads_dir()
        downloads_bytes, downloads_count = (
            _dir_size_and_count(ddir) if ddir is not None else (0, 0)
        )

        exclude_from_regions: list[Path] = []
        if ddir is not None:
            exclude_from_regions.append(ddir)
        if self.cache_dir is not None:
            exclude_from_regions.append(self.cache_dir)
        exclude_from_regions.append(self.state_dir)

        regions_tiles_bytes, regions_tiles_count = (
            _dir_size_and_count(self.regions_root, exclude_dirs=tuple(exclude_from_regions))
            if self.regions_root is not None
            else (0, 0)
        )

        slicer_cache_bytes = 0
        slicer_cache_count = 0
        if self.cache_dir is not None and self.cache_dir.is_dir():
            for p in self.cache_dir.glob("*.zip"):
                if p.is_file():
                    try:
                        slicer_cache_bytes += int(p.stat().st_size)
                        slicer_cache_count += 1
                    except OSError:
                        pass

        mesh_state_bytes, mesh_state_count = _dir_size_and_count(self.state_dir)

        pinned_archives_bytes = 0
        if ddir is not None and ddir.is_dir():
            for p in ddir.glob("*.zim"):
                if p.is_file() and not is_private_track_path(p):
                    try:
                        pinned_archives_bytes += int(p.stat().st_size)
                    except OSError:
                        pass

        total_consumed_bytes = (
            downloads_bytes + regions_tiles_bytes + slicer_cache_bytes + mesh_state_bytes
        )

        disk_target = next(
            (p for p in (ddir, self.regions_root, self.cache_dir, self.state_dir) if p is not None and p.exists()),
            self.state_dir,
        )
        du = shutil.disk_usage(disk_target)

        return {
            "downloads_bytes": int(downloads_bytes),
            "regions_tiles_bytes": int(regions_tiles_bytes),
            "slicer_cache_bytes": int(slicer_cache_bytes),
            "slicer_cache_count": int(slicer_cache_count),
            "mesh_state_bytes": int(mesh_state_bytes),
            "pinned_archives_bytes": int(pinned_archives_bytes),
            "total_consumed_bytes": int(total_consumed_bytes),
            "downloads_dir": str(ddir) if ddir is not None else None,
            "disk_total_bytes": int(du.total),
            "disk_used_bytes": int(du.used),
            "disk_free_bytes": int(du.free),
            "breakdown": [
                {
                    "category": "downloads",
                    "label": "ZIM & .zim.idx Archives",
                    "bytes": int(downloads_bytes),
                    "item_count": int(downloads_count),
                },
                {
                    "category": "regions_tiles",
                    "label": "Terrain & Region Tiles",
                    "bytes": int(regions_tiles_bytes),
                    "item_count": int(regions_tiles_count),
                },
                {
                    "category": "slicer_cache",
                    "label": "Mission Slicer Cache",
                    "bytes": int(slicer_cache_bytes),
                    "item_count": int(slicer_cache_count),
                },
                {
                    "category": "mesh_state",
                    "label": "Mesh Node State & Cache",
                    "bytes": int(mesh_state_bytes),
                    "item_count": int(mesh_state_count),
                },
            ],
        }
