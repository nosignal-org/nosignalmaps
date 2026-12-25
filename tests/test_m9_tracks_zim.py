"""Tests for M9: GPX/KML/GeoJSON normalization and read-only personal_tracks.zim."""

from __future__ import annotations

import json
from pathlib import Path

from click.testing import CliRunner
from libzim.reader import Archive

from terrazim.cli import main as cli_main
from terrazim.mesh.blake3 import blake3_file
from terrazim.zim.pack import ZimMetadata, pack_zim_archive
from terrazim.zim.tracks_pack import build_tracks_zim, normalize_tracks_file
from terrazim.zim.viewer_pack import MAX_DATA_ONLY_STUB_BYTES

_SAMPLE_GPX = """<?xml version="1.0" encoding="UTF-8"?>
<gpx version="1.1" creator="TerraZIM Test" xmlns="http://www.topografix.com/GPX/1/1">
  <wpt lat="37.2690" lon="-112.9480">
    <ele>1760.0</ele>
    <name>Scout Lookout</name>
  </wpt>
  <trk>
    <name>West Rim Traverse</name>
    <trkseg>
      <trkpt lat="37.2600" lon="-112.9500"><ele>1400.0</ele></trkpt>
      <trkpt lat="37.2650" lon="-112.9490"><ele>1600.0</ele></trkpt>
      <trkpt lat="37.2690" lon="-112.9480"><ele>1760.0</ele></trkpt>
    </trkseg>
  </trk>
  <rte>
    <name>Return Spur</name>
    <rtept lat="37.2690" lon="-112.9480"><ele>1760.0</ele></rtept>
    <rtept lat="37.2600" lon="-112.9500"><ele>1400.0</ele></rtept>
  </rte>
</gpx>
"""

_SAMPLE_KML = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document>
    <name>Bryce Loop</name>
    <Placemark>
      <name>Navajo Rim</name>
      <LineString>
        <coordinates>-112.1670,37.6200,2310.0 -112.1650,37.6220,2350.0</coordinates>
      </LineString>
    </Placemark>
    <Placemark>
      <name>Camp Alpha</name>
      <Point>
        <coordinates>-112.1680,37.6190,2305.0</coordinates>
      </Point>
    </Placemark>
  </Document>
</kml>
"""


def _iter_paths(arc: Archive) -> list[str]:
    return [arc.get_entry_by_id(i).path for i in range(arc.all_entry_count)]


def test_normalize_and_pack_tracks_gpx_kml_geojson(tmp_path: Path) -> None:
    # Create an immutable base map ZIM to prove its BLAKE3 root never changes
    base_zim = tmp_path / "terrazim_us-ut-zion.zim"
    pack_zim_archive(
        base_zim,
        ZimMetadata(name="terrazim_zion", title="Zion Seed"),
        data_only=True,
        workers=1,
    )
    seed_root_before, _ = blake3_file(base_zim)

    # 1. GPX -> personal_tracks.zim (full HTML)
    gpx_file = tmp_path / "west_rim.gpx"
    gpx_file.write_text(_SAMPLE_GPX, encoding="utf-8")
    fc_gpx = normalize_tracks_file(gpx_file)
    assert fc_gpx["metadata"]["track_count"] == 2  # trk + rte
    assert fc_gpx["metadata"]["waypoint_count"] == 1
    assert fc_gpx["metadata"]["total_distance_m"] > 1000.0
    assert fc_gpx["metadata"]["total_ascent_m"] == 360.0

    tracks_zim = tmp_path / "personal_tracks.zim"
    res = build_tracks_zim(gpx_file, tracks_zim, title="Zion Personal Tracks", data_only=False, workers=1)
    assert res["schema"] == "terrazim.tracks-config.v1"
    assert res["pmtiles_bundled"] == 0
    assert res["track_count"] == 2
    assert res["waypoint_count"] == 1

    arc = Archive(str(tracks_zim))
    assert arc.main_entry.get_item().path == "index.html"
    assert arc.article_count == 1  # FRONT_ARTICLE strictly HTML-only
    paths = _iter_paths(arc)
    assert not any(p.endswith(".pmtiles") for p in paths)
    assert "data/personal_tracks.geojson" in paths
    assert "map-config.json" in paths

    index_html = bytes(arc.get_entry_by_path("index.html").get_item().content).decode("utf-8")
    assert "https://" not in index_html and "http://" not in index_html
    assert "../openmapzim_viewer/index.html" in index_html

    cfg = json.loads(bytes(arc.get_entry_by_path("map-config.json").get_item().content))
    assert cfg["schema"] == "terrazim.tracks-config.v1"
    assert cfg["project"] == "tracks"
    assert cfg["sources"]["tracks"] == "data/personal_tracks.geojson"

    # 2. KML -> personal_tracks.zim (--data-only)
    kml_file = tmp_path / "bryce.kml"
    kml_file.write_text(_SAMPLE_KML, encoding="utf-8")
    kml_zim = tmp_path / "bryce_tracks_data_only.zim"
    res_kml = build_tracks_zim(kml_file, kml_zim, data_only=True, workers=1)
    assert res_kml["data_only"] is True
    assert res_kml["track_count"] == 1
    assert res_kml["waypoint_count"] == 1

    arc_kml = Archive(str(kml_zim))
    assert arc_kml.article_count == 1
    stub = bytes(arc_kml.get_entry_by_path("index.html").get_item().content)
    assert len(stub) < MAX_DATA_ONLY_STUB_BYTES
    assert b"../openmapzim_viewer/index.html" in stub
    kml_cfg = json.loads(bytes(arc_kml.get_entry_by_path("map-config.json").get_item().content))
    assert kml_cfg["dataOnly"] is True

    # 3. GeoJSON -> CLI pack-tracks
    gj_file = tmp_path / "notes.geojson"
    gj_file.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "geometry": {"type": "LineString", "coordinates": [[-119.63, 37.73], [-119.62, 37.74]]},
                        "properties": {"name": "Valley Walk"},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    cli_zim = tmp_path / "cli_personal_tracks.zim"
    runner = CliRunner()
    r_cli = runner.invoke(
        cli_main,
        ["pack-tracks", str(gj_file), "-o", str(cli_zim), "--title", "CLI Tracks", "--data-only"],
    )
    assert r_cli.exit_code == 0, r_cli.output
    out_meta = json.loads(r_cli.output)
    assert out_meta["schema"] == "terrazim.tracks-config.v1"
    assert out_meta["track_count"] == 1
    assert cli_zim.is_file()

    # Immutable seed guarantee: base ZIM BLAKE3 root byte-identical
    seed_root_after, _ = blake3_file(base_zim)
    assert seed_root_before == seed_root_after
