#!/usr/bin/env python3
"""Multi-core `SZCI v3` spatial routing compiler for per-state & CONUS highway ZIM packs.

Compiles cached Geofabrik `*-latest.osm.pbf` extracts in parallel across all CPU cores using
C++ `libosmium` (`pyosmium`) into:
  - Per-state `nosignal_routing_us_<abbr>_YYYY-MM.zim` (`drive`, `walk`, `bike` + prefix-sharded
    streets & intersections, `ODbL 1.0`, global `cellScale=10` `0.1° x 0.1°` cells)
  - CONUS arterial backbone `nosignal_routing_us_highways_YYYY-MM.zim` (`motorway`, `trunk`,
    `primary`, and links merged seamlessly across all 51 US state PBFs by OSM ID)

Examples:
  # UT + NV + CA + AZ pilot + CONUS arterial highway backbone (using cached PBFs on the build host)
  python3 scripts/build_routing_state.py \\
    --state utah --state nevada --state california --state arizona \\
    --pbf-dir /mnt/runner-work/streetzim/work \\
    --output-dir /mnt/runner-work/streetzim/routing-dist \\
    --workers 16

  # All 51 US states + DC + CONUS arterial backbone
  python3 scripts/build_routing_state.py --all-us --highways-conus \\
    --pbf-dir /mnt/runner-work/streetzim/work \\
    --output-dir /mnt/runner-work/streetzim/routing-dist \\
    --workers 16

  # Verify cross-border routing across built ZIM packs
  python3 scripts/build_routing_state.py --verify-corridor tahoe \\
    --verify-zims dist/nosignal_routing_us_ca_2026-12.zim dist/nosignal_routing_us_nv_2026-12.zim
"""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import time
from typing import Any, Sequence

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from build_streetzim_state import US_STATES, UsStateSpec, resolve_state_spec  # noqa: E402
from terrazim.zim.routing_szci import (  # noqa: E402
    MultiArchiveSzciRouter,
    RawOsmWay,
    RawTurnRestriction,
    compile_szci_v3_artifacts,
    extract_osm_pbf_graph,
    pack_szci_artifacts_to_zim,
)

# Built-in real-world cross-border verification corridors
VERIFICATION_CORRIDORS: dict[str, tuple[str, float, float, float, float]] = {
    # Tahoe CA (Truckee/Tahoe City) <-> NV (Incline Village/Stateline/Reno)
    "tahoe": ("Tahoe CA <-> NV (South Lake Tahoe -> Stateline/Carson City)", 38.9399, -119.9772, 39.1638, -119.7674),
    # Salt Lake City (UT) -> Las Vegas (NV) via I-15 through Virgin River Gorge (AZ)
    "slc-vegas": ("Salt Lake City, UT -> Las Vegas, NV (I-15 via AZ)", 40.7608, -111.8910, 36.1699, -115.1398),
}


def default_routing_filename(abbr: str, version_tag: str) -> str:
    return f"nosignal_routing_us_{abbr.lower()}_{version_tag.strip()}.zim"


def build_single_state_routing(
    state: UsStateSpec,
    *,
    pbf_dir: Path,
    output_dir: Path,
    version_tag: str,
    skip_existing: bool = False,
) -> dict[str, Any]:
    t0 = time.monotonic()
    pbf_path = Path(pbf_dir) / f"{state.slug}-latest.osm.pbf"
    out_zim = Path(output_dir) / default_routing_filename(state.abbr, version_tag)
    if skip_existing and out_zim.is_file() and out_zim.stat().st_size > 0:
        return {
            "state": state.slug,
            "abbr": state.abbr,
            "zim_path": str(out_zim),
            "zim_size_bytes": out_zim.stat().st_size,
            "skipped": True,
        }

    # Expand clipping bounds slightly (0.15 deg) so Geofabrik border overlap stays intact for stitching
    w, s, e, n = state.bounds
    padded_bounds = (
        max(-179.95, w - 0.15),
        max(-85.0, s - 0.15),
        min(179.95, e + 0.15),
        min(85.0, n + 0.15),
    )
    nodes_e7, ways, turns = extract_osm_pbf_graph(
        pbf_path,
        arterial_only=False,
        bounds=padded_bounds,
    )
    artifacts = compile_szci_v3_artifacts(
        nodes_e7,
        ways,
        turn_restrictions=turns,
        bounds_fallback=state.bounds,
    )
    summary = pack_szci_artifacts_to_zim(
        artifacts,
        out_zim,
        zim_name=f"nosignal_routing_us_{state.abbr}",
        title=f"OSM Offline Routing — {state.title}",
        region=f"us_{state.abbr}",
        bounds=state.bounds,
        version_tag=version_tag,
        arterial_only=False,
    )
    summary["state"] = state.slug
    summary["abbr"] = state.abbr
    summary["elapsed_s"] = round(time.monotonic() - t0, 2)
    return summary


def _extract_state_arterial_worker(args: tuple[str, str, tuple[float, float, float, float]]) -> tuple[
    str,
    dict[int, tuple[int, int]],
    list[RawOsmWay],
    list[RawTurnRestriction],
]:
    slug, pbf_str, bounds = args
    w, s, e, n = bounds
    padded = (max(-179.95, w - 0.25), max(-85.0, s - 0.25), min(179.95, e + 0.25), min(85.0, n + 0.25))
    nodes_e7, ways, turns = extract_osm_pbf_graph(Path(pbf_str), arterial_only=True, bounds=padded)
    return slug, nodes_e7, ways, turns


def build_conus_highways_backbone(
    states: Sequence[UsStateSpec],
    *,
    pbf_dir: Path,
    output_dir: Path,
    version_tag: str,
    workers: int = 8,
) -> dict[str, Any]:
    """Extract arterial highways across all supplied state PBFs in parallel and merge into CONUS backbone."""
    t0 = time.monotonic()
    pbf_dir = Path(pbf_dir)
    jobs: list[tuple[str, str, tuple[float, float, float, float]]] = []
    for st in states:
        p = pbf_dir / f"{st.slug}-latest.osm.pbf"
        if p.is_file():
            jobs.append((st.slug, str(p), st.bounds))
    if not jobs:
        raise FileNotFoundError(f"No *-latest.osm.pbf files found in {pbf_dir}")

    merged_nodes: dict[int, tuple[int, int]] = {}
    seen_way_ids: set[int] = set()
    merged_ways: list[RawOsmWay] = []
    merged_turns: list[RawTurnRestriction] = []

    eff_workers = max(1, min(workers, len(jobs)))
    if eff_workers == 1:
        for job in jobs:
            _, nodes_e7, ways, turns = _extract_state_arterial_worker(job)
            merged_nodes.update(nodes_e7)
            for w in ways:
                if w.way_id not in seen_way_ids:
                    seen_way_ids.add(w.way_id)
                    merged_ways.append(w)
            merged_turns.extend(turns)
    else:
        with ProcessPoolExecutor(max_workers=eff_workers) as pool:
            futs = [pool.submit(_extract_state_arterial_worker, j) for j in jobs]
            for fut in as_completed(futs):
                _, nodes_e7, ways, turns = fut.result()
                merged_nodes.update(nodes_e7)
                for w in ways:
                    if w.way_id not in seen_way_ids:
                        seen_way_ids.add(w.way_id)
                        merged_ways.append(w)
                merged_turns.extend(turns)

    artifacts = compile_szci_v3_artifacts(
        merged_nodes,
        merged_ways,
        turn_restrictions=merged_turns,
        bounds_fallback=(-125.0, 24.4, -66.9, 49.4),
    )
    out_zim = Path(output_dir) / default_routing_filename("highways", version_tag)
    summary = pack_szci_artifacts_to_zim(
        artifacts,
        out_zim,
        zim_name="nosignal_routing_us_highways",
        title="US Arterial Highway Routing Backbone",
        region="us_highways",
        bounds=artifacts.bounds,
        version_tag=version_tag,
        arterial_only=True,
    )
    summary["states_merged"] = len(jobs)
    summary["elapsed_s"] = round(time.monotonic() - t0, 2)
    return summary


def _state_worker_entry(
    args: tuple[UsStateSpec, str, str, str, bool],
) -> dict[str, Any]:
    st, pbf_dir_s, out_dir_s, vtag, skip_existing = args
    return build_single_state_routing(
        st,
        pbf_dir=Path(pbf_dir_s),
        output_dir=Path(out_dir_s),
        version_tag=vtag,
        skip_existing=skip_existing,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build multi-state SZCI v3 offline routing ZIMs + CONUS arterial highway backbone."
    )
    parser.add_argument(
        "--state",
        action="append",
        dest="states",
        help="US state slug or 2-letter abbr (repeatable, e.g. --state utah --state nevada).",
    )
    parser.add_argument(
        "--all-us",
        action="store_true",
        help="Compile routing ZIMs for all 50 US states + DC in parallel.",
    )
    parser.add_argument(
        "--highways-conus",
        action="store_true",
        help="Compile nosignal_routing_us_highways_YYYY-MM.zim across all cached state PBFs.",
    )
    parser.add_argument(
        "--pbf-dir",
        type=Path,
        default=Path("./work/streetzim"),
        help="Directory containing cached Geofabrik <state>-latest.osm.pbf files.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("./dist/routing"),
        help="Output directory for nosignal_routing_us_*.zim archives.",
    )
    parser.add_argument(
        "--version-tag",
        default=datetime.now(timezone.utc).strftime("%Y-%m"),
        help="Version tag embedded in filename & map-config.json (default: current UTC YYYY-MM).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=max(1, min(16, os.cpu_count() or 4)),
        help="Parallel worker processes (default: min(16, cpu_count)).",
    )
    parser.add_argument(
        "--skip-existing",
        action="store_true",
        help="Skip states whose output .zim already exists.",
    )
    parser.add_argument(
        "--verify-corridor",
        choices=sorted(VERIFICATION_CORRIDORS.keys()),
        default=None,
        help="Run live cross-border routing verification on --verify-zims.",
    )
    parser.add_argument(
        "--verify-zims",
        nargs="+",
        type=Path,
        default=None,
        help="One or more nosignal_routing_*.zim files to test with --verify-corridor.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print planned outputs as JSON without compiling.",
    )

    args = parser.parse_args(argv)

    if args.verify_corridor:
        if not args.verify_zims:
            parser.error("--verify-corridor requires --verify-zims <zim1> [zim2 ...]")
        label, slat, slon, dlat, dlon = VERIFICATION_CORRIDORS[args.verify_corridor]
        t0 = time.monotonic()
        router = MultiArchiveSzciRouter(args.verify_zims)
        res = router.route(slat, slon, dlat, dlon, travel="drive")
        if res is None:
            print(json.dumps({"corridor": args.verify_corridor, "ok": False, "error": "No route found"}))
            return 2
        print(
            json.dumps(
                {
                    "corridor": args.verify_corridor,
                    "label": label,
                    "ok": True,
                    "distance_km": round(res.distance_m / 1000.0, 2),
                    "duration_min": round(res.duration_s / 60.0, 1),
                    "coord_count": len(res.coords),
                    "road_sample": res.roads[:12],
                    "archives_used": res.archives_used,
                    "shared_border_cells": router.shared_border_cells,
                    "pops": res.pops,
                    "elapsed_s": round(time.monotonic() - t0, 3),
                },
                indent=2,
            )
        )
        return 0

    selected: list[UsStateSpec] = []
    if args.all_us:
        selected = list(US_STATES)
    elif args.states:
        selected = [resolve_state_spec(s) for s in args.states]

    if not selected and not args.highways_conus:
        parser.error("Specify --state, --all-us, --highways-conus, or --verify-corridor.")

    if args.dry_run:
        plan: dict[str, Any] = {
            "dry_run": True,
            "workers": args.workers,
            "pbf_dir": str(args.pbf_dir),
            "output_dir": str(args.output_dir),
            "states": [
                {
                    "state": st.slug,
                    "abbr": st.abbr,
                    "pbf": str(args.pbf_dir / f"{st.slug}-latest.osm.pbf"),
                    "output_zim": str(args.output_dir / default_routing_filename(st.abbr, args.version_tag)),
                }
                for st in selected
            ],
        }
        if args.highways_conus:
            plan["highways_conus_zim"] = str(
                args.output_dir / default_routing_filename("highways", args.version_tag)
            )
        print(json.dumps(plan, indent=2))
        return 0

    args.output_dir.mkdir(parents=True, exist_ok=True)
    results: dict[str, Any] = {"states": [], "highways_conus": None}

    if selected:
        # Sort by PBF size descending (LPT scheduling) so largest states start first
        def _pbf_size(st: UsStateSpec) -> int:
            p = args.pbf_dir / f"{st.slug}-latest.osm.pbf"
            return p.stat().st_size if p.is_file() else 0

        ordered = sorted(selected, key=_pbf_size, reverse=True)
        eff_workers = max(1, min(args.workers, len(ordered)))
        if eff_workers == 1:
            for st in ordered:
                res = build_single_state_routing(
                    st,
                    pbf_dir=args.pbf_dir,
                    output_dir=args.output_dir,
                    version_tag=args.version_tag,
                    skip_existing=args.skip_existing,
                )
                results["states"].append(res)
                print(
                    f"[routing] {st.abbr} done: {res.get('zim_size_bytes', 0) / 1e6:.1f} MB "
                    f"({res.get('num_nodes', 0):,} nodes, {res.get('elapsed_s', 0)}s)",
                    file=sys.stderr,
                    flush=True,
                )
        else:
            with ProcessPoolExecutor(max_workers=eff_workers) as pool:
                futs = {
                    pool.submit(
                        _state_worker_entry,
                        (st, str(args.pbf_dir), str(args.output_dir), args.version_tag, args.skip_existing),
                    ): st
                    for st in ordered
                }
                for fut in as_completed(futs):
                    st = futs[fut]
                    res = fut.result()
                    results["states"].append(res)
                    print(
                        f"[routing] {st.abbr} done: {res.get('zim_size_bytes', 0) / 1e6:.1f} MB "
                        f"({res.get('num_nodes', 0):,} nodes, {res.get('elapsed_s', 0)}s)",
                        file=sys.stderr,
                        flush=True,
                    )

    if args.highways_conus:
        hw_states = selected if (selected and not args.all_us) else list(US_STATES)
        results["highways_conus"] = build_conus_highways_backbone(
            hw_states,
            pbf_dir=args.pbf_dir,
            output_dir=args.output_dir,
            version_tag=args.version_tag,
            workers=args.workers,
        )

    print(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
