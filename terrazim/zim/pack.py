"""openZIM 6.3 packager for TerraZIM `.zim` archives using python-libzim."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
import io
import mimetypes
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup
from libzim.writer import Compression, Creator, FileProvider, Hint, Item, StringProvider
from PIL import Image, ImageDraw

from terrazim.config import PILOT_REGION, PILOT_TITLE
from terrazim.zim.streetzim_merge import build_map_config
from terrazim.zim.tile_alias import TileAliaser

logger = logging.getLogger(__name__)

MAX_TITLE_LEN = 30
MAX_DESC_LEN = 80
MAX_LONG_DESC_LEN = 4000
LARGE_BINARY_NO_COMPRESS_BYTES = 200 * 1024 * 1024  # 200 MiB

_NO_COMPRESS_EXTS: frozenset[str] = frozenset({
    ".webp",
    ".png",
    ".jpg",
    ".jpeg",
    ".woff2",
    ".gz",
    ".pmtiles",
})

_MIME_OVERRIDES: dict[str, str] = {
    ".html": "text/html",
    ".htm": "text/html",
    ".js": "application/javascript",
    ".mjs": "application/javascript",
    ".css": "text/css",
    ".json": "application/json",
    ".geojson": "application/geo+json",
    ".pbf": "application/x-protobuf",
    ".pmtiles": "application/vnd.pmtiles",
    ".webp": "image/webp",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
    ".txt": "text/plain",
}


def generate_illustration_48x48() -> bytes:
    """Render a crisp 48x48 RGBA PNG topographic contour emblem for openZIM."""
    size = 48
    img = Image.new("RGBA", (size, size), (15, 23, 42, 255))
    draw = ImageDraw.Draw(img)
    # Mountain silhouette & topographic contour rings
    draw.polygon([(4, 42), (18, 12), (28, 28), (35, 16), (44, 42)], fill=(52, 211, 153, 255))
    draw.polygon([(14, 42), (26, 20), (38, 42)], fill=(16, 185, 129, 255))
    draw.ellipse((6, 6, 42, 42), outline=(110, 231, 183, 255), width=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


@dataclass(frozen=True)
class ZimMetadata:
    name: str = f"terrazim_{PILOT_REGION.replace('-', '_')}"
    title: str = PILOT_TITLE[:MAX_TITLE_LEN]
    description: str = "Offline 1m LiDAR & multi-tier terrain relief ZIM for Yosemite Valley"
    long_description: str = (
        "Offline multi-resolution Terrain-RGB elevation archive combining Copernicus 30m, "
        "USGS 10m, and USGS 1m bare-earth LiDAR with client-side WebGL hillshade, slope, "
        "line-of-sight profiling, and offline ATAK MBTiles export."
    )
    creator: str = "TerraZIM"
    publisher: str = "TerraZIM"
    language: str = "eng"
    date: str = field(default_factory=lambda: datetime.now(timezone.utc).strftime("%Y-%m-%d"))
    tags: str = "terrain;lidar;elevation;dem;3dep;offline;maps;atak;terrazim"
    source: str = (
        "Copernicus DEM GLO-30 (© DLR e.V. 2010–2014 and © Airbus Defence and Space GmbH 2014–2018 "
        "provided under COPERNICUS by the EU and ESA; all rights reserved), "
        "USGS 3DEP 10m & 1m Bare-Earth LiDAR (Public Domain)"
    )
    illustration_48x48: bytes = field(default_factory=generate_illustration_48x48)

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        if not self.title or len(self.title) > MAX_TITLE_LEN:
            raise ValueError(f"openZIM Title must be 1..{MAX_TITLE_LEN} chars, got {len(self.title)}")
        if not self.description or len(self.description) > MAX_DESC_LEN:
            raise ValueError(
                f"openZIM Description must be 1..{MAX_DESC_LEN} chars, got {len(self.description)}"
            )
        if len(self.long_description) > MAX_LONG_DESC_LEN:
            raise ValueError(f"openZIM LongDescription exceeds {MAX_LONG_DESC_LEN} chars")
        if not self.language or len(self.language) != 3:
            raise ValueError(f"openZIM Language must be 3-letter ISO 639-3 code, got {self.language!r}")
        if not self.illustration_48x48.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("openZIM Illustration_48x48@1 must be valid PNG bytes")

    def as_dict(self) -> dict[str, str]:
        return {
            "Name": self.name,
            "Title": self.title,
            "Description": self.description,
            "LongDescription": self.long_description,
            "Creator": self.creator,
            "Publisher": self.publisher,
            "Language": self.language,
            "Date": self.date,
            "Tags": self.tags,
            "Source": self.source,
        }


def should_compress_entry(path_or_ext: str | Path, size_bytes: int) -> bool:
    """Return True if entry should use Zstd cluster compression, False for Compression.none.

    Enforces:
      - `Compression.none` for `.webp`, `.png`, `.jpg`, `.jpeg`, `.woff2`, `.gz`, `.pmtiles`
      - `Compression.none` for ANY binary entry `>= 200 * 1024 * 1024` bytes (200 MiB)
      - `Compression.zstd` for HTML, JS, CSS, JSON, GeoJSON, PBF, SVG, TXT under 200 MiB
    """
    raw = str(path_or_ext).strip()
    if raw.startswith(".") and "/" not in raw and "\\" not in raw:
        ext = raw.lower()
    else:
        ext = Path(raw).suffix.lower()
    if ext in _NO_COMPRESS_EXTS:
        return False
    if size_bytes >= LARGE_BINARY_NO_COMPRESS_BYTES:
        return False
    return True


def _guess_mimetype(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in _MIME_OVERRIDES:
        return _MIME_OVERRIDES[ext]
    guessed, _ = mimetypes.guess_type(str(path))
    return guessed or "application/octet-stream"


def _extract_html_title(path: Path, fallback: str) -> str:
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
        soup = BeautifulSoup(raw[:8192], "lxml")
        if soup.title and soup.title.string:
            t = " ".join(soup.title.string.split())
            if t:
                return t
    except Exception:
        pass
    return fallback


class _TerraZimItem(Item):
    def __init__(
        self,
        zim_path: str,
        mimetype: str,
        title: str,
        *,
        src_path: Path | None = None,
        raw_bytes: bytes | None = None,
        hints: dict[Hint, int],
    ) -> None:
        super().__init__()
        self._path = zim_path.lstrip("/")
        self._mimetype = mimetype
        self._title = title
        self._src_path = src_path
        self._raw_bytes = raw_bytes
        self._hints = hints

    def get_path(self) -> str:
        return self._path

    def get_title(self) -> str:
        return self._title

    def get_mimetype(self) -> str:
        return self._mimetype

    def get_contentprovider(self) -> Any:
        if self._raw_bytes is not None:
            return StringProvider(self._raw_bytes)
        if self._src_path is not None:
            return FileProvider(str(self._src_path))
        return StringProvider(b"")

    def get_hints(self) -> dict[Hint, int]:
        return self._hints


def _iter_files(root: Path) -> list[Path]:
    if not root.exists():
        return []
    return sorted(p for p in root.rglob("*") if p.is_file())


def pack_zim_archive(
    output_zim: Path,
    metadata: ZimMetadata | None = None,
    *,
    viewer_staging_dir: Path | None = None,
    terrain_base_dir: Path | None = None,
    terrain_lidar_dir: Path | None = None,
    terrain_compare_dir: Path | None = None,
    vector_tiles_dir: Path | None = None,
    data_dir: Path | None = None,
    pmtiles_path: Path | None = None,
    map_config: dict[str, Any] | None = None,
    bundle_trails_path: Path | None = None,
    data_only: bool = False,
    workers: int = 4,
    cluster_size: int = 2 * 1024 * 1024,
) -> dict[str, Any]:
    """Pack staged viewer (or data-only stub), `map-config.json`, POIs, and tiles into `.zim`.

    Invariants enforced:
      - `MAIN_PAGE = "index.html"`
      - `FRONT_ARTICLE = True` ONLY for `.html` / `.htm`
      - `Compression.none` for `.webp/.png/.jpg/.woff2` AND any entry `>= 200 MiB`
      - `Compression.zstd` for HTML/JS/CSS/JSON/GeoJSON/PBF below `200 MiB`
      - `TileAliaser` content-hash dedup via `creator.add_redirection`
    """
    output_zim = Path(output_zim)
    output_zim.parent.mkdir(parents=True, exist_ok=True)
    if output_zim.exists():
        output_zim.unlink()

    v_dir: Path | None = Path(viewer_staging_dir) if viewer_staging_dir is not None else None
    if not data_only:
        if v_dir is None or not (v_dir / "index.html").exists():
            raise FileNotFoundError(f"Missing index.html in viewer_staging_dir: {v_dir}")

    trails_src: Path | None = None
    if bundle_trails_path is not None:
        trails_src = Path(bundle_trails_path)
        if not trails_src.is_file():
            raise FileNotFoundError(f"Missing bundle_trails_path: {trails_src}")

    meta = metadata or ZimMetadata()
    meta.validate()

    # Build authoritative map-config.json payload
    if map_config is not None:
        cfg_payload: dict[str, Any] = json.loads(json.dumps(map_config))
    elif v_dir is not None and (v_dir / "map-config.json").is_file():
        cfg_payload = json.loads((v_dir / "map-config.json").read_text(encoding="utf-8"))
    else:
        cfg_payload = build_map_config(
            has_lidar=terrain_lidar_dir is not None and Path(terrain_lidar_dir).exists(),
            has_compare_30m=terrain_compare_dir is not None and Path(terrain_compare_dir).exists(),
            has_bundled_vector=vector_tiles_dir is not None and Path(vector_tiles_dir).exists(),
            pmtiles_rel=(
                pmtiles_path.name
                if (not data_only and pmtiles_path and Path(pmtiles_path).exists())
                else None
            ),
        )

    if data_only:
        cfg_payload["dataOnly"] = True
        cfg_payload["project"] = cfg_payload.get("project") or "terrazim"
        sources_map = dict(cfg_payload.get("sources") or {})
        sources_map.pop("pmtiles", None)
        cfg_payload["sources"] = sources_map

    if trails_src is not None:
        sources_map = dict(cfg_payload.get("sources") or {})
        sources_map["trails"] = "data/trails_roads.geojson"
        cfg_payload["sources"] = sources_map

    aliaser = TileAliaser()
    seen_paths: set[str] = set()
    pending_redirects: list[tuple[str, str]] = []
    stats = {
        "html_front_articles": 0,
        "viewer_assets": 0,
        "data_files": 0,
        "terrain_base_tiles": 0,
        "terrain_lidar_tiles": 0,
        "terrain_compare_tiles": 0,
        "vector_tiles": 0,
        "pmtiles_bundled": 0,
        "uncompressed_entries": 0,
        "zstd_entries": 0,
    }

    with (
        Creator(output_zim)
        .config_compression(Compression.zstd)
        .config_clustersize(cluster_size)
        .config_nbworkers(max(1, int(workers)))
        .config_indexing(True, meta.language) as creator
    ):
        creator.set_mainpath("index.html")
        for m_key, m_val in meta.as_dict().items():
            creator.add_metadata(m_key, m_val)
        creator.add_illustration(meta.illustration_48x48, 48, 48)

        def _add_file_item(src_path: Path, zim_rel: str, *, category: str) -> None:
            zim_rel = zim_rel.lstrip("/")
            if zim_rel in seen_paths:
                return
            seen_paths.add(zim_rel)

            ext = src_path.suffix.lower()
            is_html = ext in (".html", ".htm")
            mimetype = _guess_mimetype(src_path)
            title = _extract_html_title(src_path, src_path.stem) if is_html else ""
            compress_flag = 1 if should_compress_entry(src_path, src_path.stat().st_size) else 0
            hints: dict[Hint, int] = {
                Hint.FRONT_ARTICLE: 1 if is_html else 0,
                Hint.COMPRESS: compress_flag,
            }
            if is_html:
                stats["html_front_articles"] += 1
            if compress_flag:
                stats["zstd_entries"] += 1
            else:
                stats["uncompressed_entries"] += 1

            creator.add_item(
                _TerraZimItem(
                    zim_rel,
                    mimetype,
                    title,
                    src_path=src_path,
                    hints=hints,
                )
            )
            if category in stats:
                stats[category] += 1

        # 1. Viewer UI (or lightweight < 4096 B data-only stub) + `map-config.json`
        if data_only:
            from terrazim.zim.viewer_pack import build_data_only_stub_html

            stub_html = build_data_only_stub_html(
                project=str(cfg_payload.get("project") or "terrazim"),
                title=str(cfg_payload.get("title") or meta.title),
                region=str(cfg_payload.get("region") or meta.name),
                bounds=cfg_payload.get("bounds"),
            )
            stub_bytes = stub_html.encode("utf-8")
            seen_paths.add("index.html")
            stats["html_front_articles"] += 1
            stats["zstd_entries"] += 1
            stats["viewer_assets"] += 1
            creator.add_item(
                _TerraZimItem(
                    "index.html",
                    "text/html",
                    str(cfg_payload.get("title") or meta.title),
                    raw_bytes=stub_bytes,
                    hints={Hint.FRONT_ARTICLE: 1, Hint.COMPRESS: 1},
                )
            )
        elif v_dir is not None:
            for fpath in _iter_files(v_dir):
                rel = fpath.relative_to(v_dir).as_posix()
                if rel == "map-config.json":
                    continue  # Written below from authoritative cfg_payload
                if fpath.suffix.lower() == ".pmtiles":
                    continue  # Never pull stray .pmtiles from viewer staging
                _add_file_item(fpath, rel, category="viewer_assets")

        raw_cfg = json.dumps(cfg_payload, indent=2).encode("utf-8")
        seen_paths.add("map-config.json")
        stats["zstd_entries"] += 1
        stats["viewer_assets"] += 1
        creator.add_item(
            _TerraZimItem(
                "map-config.json",
                "application/json",
                "",
                raw_bytes=raw_cfg,
                hints={Hint.FRONT_ARTICLE: 0, Hint.COMPRESS: 1},
            )
        )

        # 2. Optional bundled trails GeoJSON (Kiwix mobile self-contained fallback)
        if trails_src is not None:
            _add_file_item(trails_src, "data/trails_roads.geojson", category="data_files")

        # 3. Data files (`data/backcountry_pois.geojson`, etc.)
        if data_dir is not None and Path(data_dir).exists():
            droot = Path(data_dir)
            for fpath in _iter_files(droot):
                if fpath.suffix.lower() in (".tif", ".tiff", ".pmtiles"):
                    continue  # Never pack raw source GeoTIFFs or redundant PMTiles inside ZIM
                rel = f"data/{fpath.relative_to(droot).as_posix()}"
                _add_file_item(fpath, rel, category="data_files")

        # 4. Optional bundled PMTiles v3 file (omitted when data_only=True)
        if not data_only and pmtiles_path is not None and Path(pmtiles_path).exists():
            p_path = Path(pmtiles_path)
            _add_file_item(p_path, p_path.name, category="pmtiles_bundled")

        # 4. Tile trees with TileAliaser deduplication
        def _pack_tile_dir(
            tile_dir: Path | None,
            zim_prefix: str,
            *,
            kind: str,
            ext: str,
            stat_key: str,
        ) -> None:
            if tile_dir is None or not Path(tile_dir).exists():
                return
            troot = Path(tile_dir)
            mimetype = "application/x-protobuf" if kind == "vector" else "image/webp"
            for fpath in sorted(troot.rglob(f"*.{ext}")):
                if not fpath.is_file():
                    continue
                rel_sub = fpath.relative_to(troot).as_posix()
                zim_path = f"{zim_prefix}/{rel_sub}".lstrip("/")
                if zim_path in seen_paths:
                    continue
                seen_paths.add(zim_path)

                raw = fpath.read_bytes()
                is_alias, canonical_path = aliaser.register(zim_path, raw, kind=kind)
                if is_alias:
                    pending_redirects.append((zim_path, canonical_path))
                else:
                    compress_flag = 1 if should_compress_entry(f".{ext}", len(raw)) else 0
                    if compress_flag:
                        stats["zstd_entries"] += 1
                    else:
                        stats["uncompressed_entries"] += 1
                    creator.add_item(
                        _TerraZimItem(
                            zim_path,
                            mimetype,
                            "",
                            raw_bytes=raw,
                            hints={
                                Hint.FRONT_ARTICLE: 0,
                                Hint.COMPRESS: compress_flag,
                            },
                        )
                    )
                stats[stat_key] += 1

        _pack_tile_dir(
            terrain_base_dir,
            "tiles/terrain-base",
            kind="raster",
            ext="webp",
            stat_key="terrain_base_tiles",
        )
        _pack_tile_dir(
            terrain_lidar_dir,
            "tiles/terrain-lidar",
            kind="raster",
            ext="webp",
            stat_key="terrain_lidar_tiles",
        )
        _pack_tile_dir(
            terrain_compare_dir,
            "tiles/terrain-30m-compare",
            kind="raster",
            ext="webp",
            stat_key="terrain_compare_tiles",
        )
        _pack_tile_dir(
            vector_tiles_dir,
            "land-tiles",
            kind="vector",
            ext="pbf",
            stat_key="vector_tiles",
        )

        # Add redirects after all canonical items exist
        for alias_path, target_path in pending_redirects:
            creator.add_redirection(alias_path, "", target_path, {Hint.FRONT_ARTICLE: 0})

    return {
        "zim_path": str(output_zim),
        "size_bytes": output_zim.stat().st_size,
        "counts": stats,
        "tile_alias": aliaser.stats(),
    }
