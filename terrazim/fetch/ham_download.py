"""Automated resumable HTTP feed downloader for HamZIM with ETag/Last-Modified caching.

Zero dead DHS HIFLD Open portal URLs: EmComm facilities migrate to USGS NSD, FAA NASR,
and EIA/OSM power infrastructure (with optional frozen `hifld_archive` fallback).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import requests

from terrazim.fetch.ham_feeds import validate_ham_source

HAM_FEED_URLS: dict[str, str] = {
    "fcc_uls": "https://data.fcc.gov/download/pub/uls/complete/l_amat.zip",
    "ised_ca": "https://apc-cap.ic.gc.ca/datafiles/amateur_delim.zip",
    "pota": "https://pota.app/all_parks_ext.csv",
    "sota": "https://storage.sota.org.uk/summitslist.csv",
    "celestrak_tle": "https://celestrak.org/NORAD/elements/gp.php?GROUP=amateur&FORMAT=tle",
    "satnogs": "https://db.satnogs.org/api/transmitters/?format=json",
    "hearham": "https://hearham.com/api/repeaters/v1",
    "allstar": "https://allstarlink.org/allstar_node_list.txt",
    "ad1c_cty": "https://www.country-files.com/cty/cty.dat",
    "faa_nasr_apra": "https://external-api.faa.gov/apra/nfdc/nasr/chart?edition=current",
    "ourairports": "https://davidmegginson.github.io/ourairports-data/airports.csv",
    "usgs_nsd_template": "https://prd-tnm.s3.amazonaws.com/StagedProducts/Struct/GPKG/STRUCT_{state}_State_GPKG.zip",
}


def download_cached_feed(
    url: str,
    cache_dir: Path,
    filename: str,
    *,
    session: Any | None = None,
    timeout: int = 60,
    force: bool = False,
) -> dict[str, Any]:
    """Download *url* into `cache_dir/filename` using HTTP ETag / Last-Modified conditional GET."""
    cdir = Path(cache_dir)
    cdir.mkdir(parents=True, exist_ok=True)
    dest = cdir / filename
    meta_path = cdir / f"{filename}.meta.json"
    part = cdir / f"{filename}.part"

    meta: dict[str, Any] = {}
    if meta_path.is_file() and not force:
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            meta = {}

    headers: dict[str, str] = {"User-Agent": "NoSignalMaps-Forge/1.0"}
    if dest.is_file() and not force:
        if meta.get("etag"):
            headers["If-None-Match"] = str(meta["etag"])
        if meta.get("last_modified"):
            headers["If-Modified-Since"] = str(meta["last_modified"])

    http = session or requests.Session()
    with http.get(url, headers=headers, stream=True, timeout=timeout) as resp:
        code = getattr(resp, "status_code", 200)
        if code == 304 and dest.is_file():
            return {"status": "not_modified", "path": str(dest), "bytes": dest.stat().st_size, "url": url}
        resp.raise_for_status()
        with part.open("wb") as fh:
            for chunk in resp.iter_content(chunk_size=65536):
                if chunk:
                    fh.write(chunk)
        part.replace(dest)
        resp_headers = getattr(resp, "headers", {}) or {}
        new_meta = {
            "url": url,
            "etag": resp_headers.get("ETag") or resp_headers.get("etag"),
            "last_modified": resp_headers.get("Last-Modified") or resp_headers.get("last-modified"),
            "bytes": dest.stat().st_size,
        }
        meta_path.write_text(json.dumps(new_meta, indent=2), encoding="utf-8")
        return {"status": "downloaded", "path": str(dest), "bytes": dest.stat().st_size, "url": url}


def fetch_ham_feed(
    source_id: str,
    cache_dir: Path,
    *,
    session: Any | None = None,
    url_override: str | None = None,
    force: bool = False,
    allow_noncommercial_or_tos: bool = False,
) -> dict[str, Any]:
    """Validate open-data allowlist and fetch a cached HamZIM upstream feed.

    Program/ToS feeds (`pota`, `sota`, `hearham`, `ad1c_cty`) require
    `allow_noncommercial_or_tos=True` (`--allow-noncommercial-or-tos`) so
    automated redistribution pipelines stay strictly open-licensed by default.
    """
    norm = validate_ham_source(
        source_id,
        allow_noncommercial_or_tos=allow_noncommercial_or_tos,
    )
    url = url_override or HAM_FEED_URLS.get(norm)
    if not url:
        raise KeyError(f"No automated bulk URL configured for HamZIM source '{norm}'")
    ext = Path(url.split("?", 1)[0]).suffix or ".dat"
    res = download_cached_feed(url, cache_dir, f"{norm}{ext}", session=session, force=force)
    res["source_id"] = norm
    return res
