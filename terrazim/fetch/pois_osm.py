"""ODbL-isolated OpenStreetMap backcountry & emergency POI extractor (Geofabrik PBF + osmium)."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
from typing import Any

from shapely.geometry import shape

from terrazim.fetch.pois_common import in_bbox, normalize_poi_record, valid_wgs84

OSM_POI_TAGS_FILTER: tuple[str, ...] = (
    "nwr/amenity=drinking_water,fuel,hospital,clinic,pharmacy,shelter,toilets,ranger_station,fire_station,police",
    "nwr/natural=spring,peak,saddle,cave_entrance",
    "nwr/tourism=camp_site,caravan_site,wilderness_hut,alpine_hut,picnic_site,viewpoint,information",
    "nwr/highway=trailhead",
    "nwr/emergency=*",
    "nwr/ford=yes",
    "nwr/mountain_pass=yes",
    "nwr/leisure=slipway,marina",
)


def _classify_osm_poi(props: dict[str, Any]) -> tuple[str, str] | None:
    amenity = str(props.get("amenity") or "").strip().lower()
    natural = str(props.get("natural") or "").strip().lower()
    tourism = str(props.get("tourism") or "").strip().lower()
    emergency = str(props.get("emergency") or "").strip().lower()
    highway = str(props.get("highway") or "").strip().lower()
    leisure = str(props.get("leisure") or "").strip().lower()

    if amenity in ("drinking_water", "water_point") or natural == "spring":
        return "water", natural or amenity
    if tourism in ("camp_site", "caravan_site"):
        return "campground", tourism
    if tourism in ("wilderness_hut", "alpine_hut") or amenity == "shelter":
        return "shelter", tourism or amenity
    if highway == "trailhead" or tourism == "information":
        return "trailhead", highway or tourism
    if amenity in ("hospital", "clinic", "fire_station", "police") or emergency:
        return "emergency", emergency or amenity
    if amenity == "fuel":
        return "fuel", "fuel"
    if natural in ("peak", "saddle") or str(props.get("mountain_pass") or "").lower() == "yes":
        return "peak", natural or "mountain_pass"
    if str(props.get("ford") or "").lower() == "yes":
        return "hazard", "ford"
    if leisure in ("slipway", "marina"):
        return "marine", leisure
    if amenity in ("toilets", "ranger_station", "pharmacy"):
        return "services", amenity
    if tourism in ("viewpoint", "picnic_site"):
        return "recreation", tourism
    return None


def extract_osm_pois_from_geojsonseq(
    geojsonseq_text: str,
    *,
    bbox: tuple[float, float, float, float] | None = None,
) -> list[dict[str, Any]]:
    """Parse `osmium export --output-format=geojsonseq` lines into ODbL `nosignal.pois.v1` records."""
    records: list[dict[str, Any]] = []
    for idx, raw_line in enumerate(geojsonseq_text.splitlines()):
        line = raw_line.lstrip("\x1e").strip()
        if not line:
            continue
        feat = json.loads(line)
        geom = feat.get("geometry")
        if not geom:
            continue
        props = feat.get("properties") or {}
        classified = _classify_osm_poi(props)
        if classified is None:
            continue
        cat, sub = classified

        if geom.get("type") == "Point":
            c = geom.get("coordinates") or []
            if len(c) < 2:
                continue
            coords = valid_wgs84(c[1], c[0])
        else:
            try:
                pt = shape(geom).representative_point()
                coords = valid_wgs84(pt.y, pt.x)
            except Exception:
                continue
        if coords is None or not in_bbox(coords[0], coords[1], bbox):
            continue

        fid = str(feat.get("id") or props.get("@id") or idx)
        name = str(props.get("name") or props.get("ref") or sub.replace("_", " ").title()).strip()
        elev = props.get("ele")
        elev_m: float | None = None
        if elev is not None:
            try:
                elev_m = float(str(elev).split()[0])
            except ValueError:
                elev_m = None
        records.append(
            normalize_poi_record(
                poi_id=f"osm:{fid}",
                name=name,
                category=cat,
                subcategory=sub,
                lat=coords[0],
                lon=coords[1],
                elev_m=elev_m,
                source_dataset="osm_pois",
                license_class="odbl_1_0",
                tags={
                    "drinking_water": props.get("drinking_water"),
                    "access": props.get("access"),
                    "seasonal": props.get("seasonal"),
                    "fee": props.get("fee"),
                    "operator": props.get("operator"),
                },
            )
        )
    return records


def extract_osm_pois_from_pbf(
    pbf_path: Path,
    work_dir: Path,
    *,
    bbox: tuple[float, float, float, float] | None = None,
) -> list[dict[str, Any]]:
    """Run `osmium tags-filter` + `osmium export` on a Geofabrik PBF to extract backcountry POIs."""
    osmium_bin = shutil.which("osmium")
    if not osmium_bin:
        raise FileNotFoundError("`osmium` binary is required on PATH to extract OSM POIs from PBF")

    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    src_pbf = Path(pbf_path)
    if bbox is not None:
        w, s, e, n = bbox
        clipped = work_dir / "pois_bbox.osm.pbf"
        subprocess.run(
            [osmium_bin, "extract", "--bbox", f"{w},{s},{e},{n}", "--overwrite", "-o", str(clipped), str(src_pbf)],
            check=True,
        )
        src_pbf = clipped

    filtered = work_dir / "pois_filtered.osm.pbf"
    subprocess.run(
        [osmium_bin, "tags-filter", "--overwrite", "-o", str(filtered), str(src_pbf), *OSM_POI_TAGS_FILTER],
        check=True,
    )
    seq_path = work_dir / "pois.geojsonl"
    subprocess.run(
        [osmium_bin, "export", "--output-format=geojsonseq", "--overwrite", "-o", str(seq_path), str(filtered)],
        check=True,
    )
    return extract_osm_pois_from_geojsonseq(seq_path.read_text(encoding="utf-8"), bbox=bbox)
