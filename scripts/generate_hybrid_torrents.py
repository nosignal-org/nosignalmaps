#!/usr/bin/env python3
"""Deterministic BitTorrent v1/v2 hybrid (BEP 3 + BEP 52 + BEP 19) descriptor CLI.

Generates and cryptographically verifies hybrid ``.torrent`` files for immutable
NoSignalMaps / TerraZIM ``.zim`` archives (single-file or multi-file bundles such
as ``.zim`` + ``.zim.idx``) using pure Python stdlib (zero external C++ deps).

Examples:
  # Single .zim with Archive.org BEP 19 WebSeed + BLAKE3 cross-reference
  python3 scripts/generate_hybrid_torrents.py \\
      dist/washington_topo.zim \\
      --output-dir dist/torrents \\
      --webseed https://archive.org/download/nosignal-wa/washington_topo.zim \\
      --include-blake3 \\
      --manifest-out dist/torrents/manifest.json

  # Batch-export every .zim in a directory with derived WebSeed URLs
  python3 scripts/generate_hybrid_torrents.py \\
      dist/packs \\
      --glob "*.zim" \\
      --output-dir dist/torrents \\
      --webseed-base https://archive.org/download/nosignal-packs/ \\
      --manifest-out dist/torrents/manifest.json

  # Bundle .zim + .zim.idx into a single BEP 47-aligned multi-file hybrid torrent
  python3 scripts/generate_hybrid_torrents.py \\
      dist/wa.zim dist/wa.zim.idx \\
      --bundle --name washington_bundle \\
      --output dist/torrents/washington_bundle.torrent \\
      --webseed https://mirror.example.org/packs/

  # Verify a .torrent (v1 SHA-1 pieces + v2 SHA-256 Merkle root + piece layers)
  python3 scripts/generate_hybrid_torrents.py \\
      --verify dist/torrents/washington_topo.torrent \\
      --target dist/washington_topo.zim
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Sequence
from urllib.parse import quote

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _load_torrent_export_module() -> Any:
    try:
        from terrazim.mesh import torrent_export as mod

        return mod
    except ModuleNotFoundError:
        # Allow zero-dependency stdlib execution on hosts without optional C++ deps
        # (e.g., libzim imported eagerly by terrazim.mesh.__init__).
        import importlib.util

        mod_name = "_terrazim_standalone_torrent_export"
        cached = sys.modules.get(mod_name)
        if cached is not None:
            return cached
        module_path = REPO_ROOT / "terrazim" / "mesh" / "torrent_export.py"
        spec = importlib.util.spec_from_file_location(mod_name, module_path)
        if spec is None or spec.loader is None:
            raise
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
        return mod


_te = _load_torrent_export_module()
DEFAULT_CREATED_BY = _te.DEFAULT_CREATED_BY
TorrentExportError = _te.TorrentExportError
create_multi_file_hybrid_torrent = _te.create_multi_file_hybrid_torrent
create_single_file_hybrid_torrent = _te.create_single_file_hybrid_torrent
validate_piece_length = _te.validate_piece_length
verify_hybrid_torrent = _te.verify_hybrid_torrent

_SIZE_RE = re.compile(r"^\s*(\d+)\s*([kKmMgG])?(?:[iI]?[bB])?\s*$")


def parse_piece_length(raw: str) -> int:
    """Parse a byte size or suffix string (e.g. ``256K``, ``1M``, ``4MiB``) into bytes."""
    match = _SIZE_RE.match(raw)
    if not match:
        raise argparse.ArgumentTypeError(
            f"Invalid piece length {raw!r}; use bytes or K/M/G suffix (e.g. 256K, 1M, 16M)"
        )
    value = int(match.group(1))
    unit = (match.group(2) or "").lower()
    multiplier = {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3}[unit]
    total = value * multiplier
    try:
        return validate_piece_length(total)
    except TorrentExportError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _atomic_write_json(path: Path, payload: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def _derive_webseed_urls(
    filename: str,
    *,
    static_webseeds: Sequence[str],
    webseed_bases: Sequence[str],
) -> list[str]:
    urls: list[str] = list(static_webseeds)
    encoded_name = quote(filename, safe="")
    for base in webseed_bases:
        cleaned = base.strip()
        if not cleaned:
            continue
        urls.append(f"{cleaned.rstrip('/')}/{encoded_name}")
    return urls


def _collect_batch_files(directory: Path, *, pattern: str, recursive: bool) -> list[Path]:
    iterator = directory.rglob(pattern) if recursive else directory.glob(pattern)
    files = sorted(p for p in iterator if p.is_file())
    return files


def _run_verify(args: argparse.Namespace) -> int:
    verify_path = Path(args.verify)
    if not verify_path.exists():
        print(f"ERROR: Torrent path not found: {verify_path}", file=sys.stderr)
        return 2

    if verify_path.is_file():
        torrent_files = [verify_path]
    elif verify_path.is_dir():
        torrent_files = sorted(p for p in verify_path.glob("*.torrent") if p.is_file())
        if not torrent_files:
            print(f"ERROR: No .torrent files found in {verify_path}", file=sys.stderr)
            return 2
    else:
        print(f"ERROR: Unsupported verify path: {verify_path}", file=sys.stderr)
        return 2

    target_root = Path(args.target) if args.target else verify_path.parent
    results: list[dict[str, Any]] = []
    all_valid = True

    for tpath in torrent_files:
        res = verify_hybrid_torrent(
            tpath,
            target_root,
            verify_blake3=bool(args.verify_blake3),
        )
        entry = {"torrent_file": str(tpath), "target": str(target_root), **res.to_dict()}
        results.append(entry)
        if not res.valid:
            all_valid = False

    payload: dict[str, Any] = {
        "schema": "nosignalmesh.hybrid-torrent-verify.v1",
        "all_valid": all_valid,
        "checked_count": len(results),
        "results": results,
    }
    if args.manifest_out:
        _atomic_write_json(Path(args.manifest_out), payload)

    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        for entry in results:
            status = "PASS" if entry["valid"] else "FAIL"
            print(
                f"[{status}] {entry['torrent_file']} "
                f"(mode={entry['mode']} v1={entry['info_hash_v1'][:12]}... "
                f"v2={entry['info_hash_v2'][:12]}... "
                f"v1_pieces={entry['v1_pieces_checked']} "
                f"v2_files={entry['v2_files_checked']} "
                f"layers={entry['piece_layers_checked']})"
            )
            for err in entry["errors"]:
                print(f"  - {err}", file=sys.stderr)

    return 0 if all_valid else 1


def _run_generate(args: argparse.Namespace) -> int:
    if not args.inputs:
        print("ERROR: Provide at least one input file or directory (or use --verify).", file=sys.stderr)
        return 2

    input_paths = [Path(p) for p in args.inputs]
    for p in input_paths:
        if not p.exists():
            print(f"ERROR: Input path does not exist: {p}", file=sys.stderr)
            return 2

    created_by = None if args.no_created_by else args.created_by
    manifest_entries: list[dict[str, Any]] = []

    if args.bundle:
        if len(input_paths) == 1 and input_paths[0].is_dir():
            bundle_input: Path | list[Path] = input_paths[0]
            default_name = input_paths[0].name
            source_desc = str(input_paths[0])
        else:
            for p in input_paths:
                if not p.is_file():
                    print(
                        f"ERROR: --bundle with multiple inputs requires regular files (got {p})",
                        file=sys.stderr,
                    )
                    return 2
            bundle_input = input_paths
            default_name = args.name or input_paths[0].stem
            source_desc = ",".join(str(p) for p in input_paths)

        bundle_name = args.name or default_name
        webseeds = list(args.webseed) + [b.rstrip("/") + "/" for b in args.webseed_base if b.strip()]
        desc = create_multi_file_hybrid_torrent(
            bundle_input,
            name=bundle_name,
            piece_length=args.piece_length,
            webseeds=webseeds,
            trackers=args.tracker,
            comment=args.comment,
            created_by=created_by,
            creation_date=args.creation_date,
            private=bool(args.private),
            include_blake3=bool(args.include_blake3),
        )
        out_path = _resolve_output_path(
            explicit_output=args.output,
            output_dir=args.output_dir,
            default_dir=input_paths[0].parent,
            default_filename=f"{desc.name}.torrent",
        )
        desc.write(out_path)
        manifest_entries.append(
            desc.to_manifest_entry(torrent_file=str(out_path), source_path=source_desc)
        )
    else:
        # Single file or batch directory export
        files_to_export: list[Path] = []
        for p in input_paths:
            if p.is_file():
                files_to_export.append(p)
            elif p.is_dir():
                matched = _collect_batch_files(p, pattern=args.glob, recursive=bool(args.recursive))
                if not matched:
                    print(
                        f"ERROR: No files matching {args.glob!r} in directory {p}",
                        file=sys.stderr,
                    )
                    return 2
                files_to_export.extend(matched)

        if args.output and len(files_to_export) != 1:
            print(
                "ERROR: --output can only be used with a single exported torrent; use --output-dir for batch mode",
                file=sys.stderr,
            )
            return 2

        if args.blake3_root and len(files_to_export) != 1:
            print(
                "ERROR: --blake3-root can only be used with a single input file",
                file=sys.stderr,
            )
            return 2

        for fpath in files_to_export:
            file_webseeds = _derive_webseed_urls(
                fpath.name,
                static_webseeds=args.webseed,
                webseed_bases=args.webseed_base,
            )
            desc = create_single_file_hybrid_torrent(
                fpath,
                name=args.name if len(files_to_export) == 1 else None,
                piece_length=args.piece_length,
                webseeds=file_webseeds,
                trackers=args.tracker,
                comment=args.comment,
                created_by=created_by,
                creation_date=args.creation_date,
                private=bool(args.private),
                blake3_root=args.blake3_root,
                include_blake3=bool(args.include_blake3),
            )
            out_path = _resolve_output_path(
                explicit_output=args.output,
                output_dir=args.output_dir,
                default_dir=fpath.parent,
                default_filename=f"{fpath.name}.torrent",
            )
            desc.write(out_path)
            manifest_entries.append(
                desc.to_manifest_entry(torrent_file=str(out_path), source_path=str(fpath))
            )

    manifest_payload: dict[str, Any] = {
        "schema": "nosignalmesh.hybrid-torrent-manifest.v1",
        "count": len(manifest_entries),
        "torrents": manifest_entries,
    }
    if args.manifest_out:
        _atomic_write_json(Path(args.manifest_out), manifest_payload)

    if args.json:
        print(json.dumps(manifest_payload, indent=2, sort_keys=True))
    else:
        for entry in manifest_entries:
            print(
                f"[OK] {entry['torrent_file']} | mode={entry['mode']} | "
                f"size={entry['total_size_bytes']}B | piece={entry['piece_length']}B | "
                f"btih={entry['info_hash_v1']} | btmh=1220{entry['info_hash_v2']}"
            )
            print(f"     magnet: {entry['magnet_uri']}")

    return 0


def _resolve_output_path(
    *,
    explicit_output: str | None,
    output_dir: str | None,
    default_dir: Path,
    default_filename: str,
) -> Path:
    if explicit_output:
        return Path(explicit_output)
    base_dir = Path(output_dir) if output_dir else default_dir
    return base_dir / default_filename


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Generate or cryptographically verify deterministic BEP 3 + BEP 52 "
            "hybrid .torrent descriptors with BEP 19 WebSeeds for immutable .zim packs."
        )
    )
    parser.add_argument(
        "inputs",
        nargs="*",
        help="Input file(s) or directory for single/batch/bundle torrent generation.",
    )
    parser.add_argument(
        "--verify",
        metavar="TORRENT_OR_DIR",
        help="Verify an existing .torrent file (or directory of .torrent files) against disk.",
    )
    parser.add_argument(
        "--target",
        metavar="PATH",
        help="Target file or directory on disk for --verify mode (defaults to .torrent parent dir).",
    )
    parser.add_argument(
        "--verify-blake3",
        action="store_true",
        help="In --verify mode, also verify top-level nosignalmesh BLAKE3 roots if present.",
    )
    parser.add_argument(
        "--bundle",
        action="store_true",
        help="Bundle input directory or multiple files (e.g. .zim + .zim.idx) into one multi-file hybrid torrent with BEP 47 padding.",
    )
    parser.add_argument(
        "--name",
        help="Override torrent display/root name (single-file or --bundle mode).",
    )
    parser.add_argument(
        "--glob",
        default="*.zim",
        help="Filename glob pattern when scanning a directory in batch mode (default: '*.zim').",
    )
    parser.add_argument(
        "--recursive",
        action="store_true",
        help="Scan directories recursively in batch mode.",
    )
    parser.add_argument(
        "--piece-length",
        type=parse_piece_length,
        default=None,
        help="Override piece length (power of 2 >= 16K, e.g. 256K, 1M, 4M, 16M). Auto-selected if omitted.",
    )
    parser.add_argument(
        "--webseed",
        action="append",
        default=[],
        help="BEP 19 HTTP/HTTPS WebSeed URL (repeatable).",
    )
    parser.add_argument(
        "--webseed-base",
        action="append",
        default=[],
        help="Base HTTP/HTTPS URL for batch mode; appends '<filename>' per generated single-file torrent (repeatable).",
    )
    parser.add_argument(
        "--tracker",
        action="append",
        default=[],
        help="Optional tracker announce URL (http/https/udp/ws/wss, repeatable).",
    )
    parser.add_argument(
        "--comment",
        default=None,
        help="Optional human-readable comment string stored in the .torrent.",
    )
    parser.add_argument(
        "--created-by",
        default=DEFAULT_CREATED_BY,
        help=f"Optional 'created by' metadata string (default: {DEFAULT_CREATED_BY!r}).",
    )
    parser.add_argument(
        "--no-created-by",
        action="store_true",
        help="Omit 'created by' from the generated .torrent.",
    )
    parser.add_argument(
        "--creation-date",
        type=int,
        default=None,
        help="Optional Unix timestamp for 'creation date' (omitted by default for deterministic output).",
    )
    parser.add_argument(
        "--private",
        action="store_true",
        help="Set info.private = 1 (disables DHT/PEX for private swarms).",
    )
    parser.add_argument(
        "--blake3-root",
        default=None,
        help="Explicit 64-char hex NoSignalMesh BLAKE3 root to attach in top-level nosignalmesh metadata.",
    )
    parser.add_argument(
        "--include-blake3",
        action="store_true",
        help="Compute BLAKE3 root(s) and attach under top-level nosignalmesh metadata (outside info dict).",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Explicit output .torrent file path (single-file or --bundle mode).",
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help="Output directory for generated .torrent file(s).",
    )
    parser.add_argument(
        "--manifest-out",
        default=None,
        help="Write a deterministic JSON manifest (or verification report) to this path.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print JSON manifest or verification report to stdout.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.verify:
            return _run_verify(args)
        return _run_generate(args)
    except TorrentExportError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
