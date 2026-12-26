"""Exhaustive validation tests for pure-Python BEP 3 + BEP 52 + BEP 19 hybrid torrent export."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys
from urllib.parse import parse_qs, urlparse

import pytest

from terrazim.mesh.blake3 import blake3_file
from terrazim.mesh.torrent_export import (
    BLOCK_SIZE,
    ZERO_HASH,
    BencodeError,
    TorrentExportError,
    bdecode,
    bencode,
    build_hybrid_magnet_uri,
    choose_piece_length,
    compute_file_merkle_tree,
    create_multi_file_hybrid_torrent,
    create_single_file_hybrid_torrent,
    merkle_pad_hash,
    merkle_root_from_hashes,
    merkle_root_from_piece_layer,
    next_power_of_two,
    validate_piece_length,
    verify_hybrid_torrent,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
CLI_SCRIPT = REPO_ROOT / "scripts" / "generate_hybrid_torrents.py"


# ---------------------------------------------------------------------------
# Independent naive BEP 52 full-tree reference oracle (no streaming shortcuts)
# ---------------------------------------------------------------------------


def _naive_bep52_oracle(data: bytes, piece_length: int) -> tuple[bytes | None, bytes | None]:
    """Build the entire BEP 52 binary Merkle tree in memory from 16 KiB leaf blocks.

    Used strictly as an independent mathematical cross-check against the
    single-pass streaming implementation in ``torrent_export``.
    """
    if not data:
        return None, None

    leaves = [
        hashlib.sha256(data[i : i + BLOCK_SIZE]).digest()
        for i in range(0, len(data), BLOCK_SIZE)
    ]
    num_leaves = len(leaves)
    target_leaves = next_power_of_two(num_leaves)
    padded_leaves = leaves + [ZERO_HASH] * (target_leaves - num_leaves)

    blocks_per_piece = piece_length // BLOCK_SIZE
    piece_layer_height = blocks_per_piece.bit_length() - 1
    expected_piece_count = (len(data) + piece_length - 1) // piece_length

    layer = padded_leaves
    piece_layer: bytes | None = None
    height = 0

    while True:
        if len(data) > piece_length and height == piece_layer_height:
            piece_layer = b"".join(layer[:expected_piece_count])
        if len(layer) == 1:
            break
        layer = [
            hashlib.sha256(layer[i] + layer[i + 1]).digest()
            for i in range(0, len(layer), 2)
        ]
        height += 1

    return layer[0], piece_layer


def _deterministic_bytes(length: int, seed: int = 17) -> bytes:
    """Fast deterministic pseudo-random-like byte generator (non-repeating across 16 KiB blocks)."""
    if length == 0:
        return b""
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hashlib.sha256(f"{seed}:{counter}".encode("ascii")).digest()
        # Expand 32B -> 1024B deterministically for speed while staying non-trivial
        out.extend(block)
        counter += 1
    return bytes(out[:length])


# ---------------------------------------------------------------------------
# 1. Canonical Bencode Encoder / Decoder Tests
# ---------------------------------------------------------------------------


class TestCanonicalBencode:
    def test_primitives_and_nested_roundtrip(self) -> None:
        raw_binary = bytes(range(256))
        payload = {
            b"z_int": 0,
            b"neg": -9876543210,
            b"pos": 42,
            b"empty_bytes": b"",
            b"binary": raw_binary,
            b"list": [1, b"two", [b"three", {b"nested": 3}]],
            b"empty_dict": {},
            b"empty_list": [],
        }
        encoded = bencode(payload)
        decoded = bdecode(encoded, strict=True)
        assert decoded == payload
        # Re-encoding decoded data is byte-for-byte canonical
        assert bencode(decoded) == encoded

    def test_dict_keys_sorted_lexicographically_as_raw_bytes(self) -> None:
        # Insert deliberately out of order, mixing str and bytes keys including >0x7f
        encoded = bencode({
            "zebra": 1,
            b"\xff": 2,
            "Apple": 3,
            b"apple": 4,
            b"\x00": 5,
            b"": 6,
        })
        # Canonical raw unsigned byte order: b"" < b"\x00" < b"Apple" < b"apple" < b"zebra" < b"\xff"
        expected = b"d0:i6e1:\x00i5e5:Applei3e5:applei4e5:zebrai1e1:\xffi2ee"
        assert encoded == expected
        decoded = bdecode(encoded, strict=True)
        assert list(decoded.keys()) == [b"", b"\x00", b"Apple", b"apple", b"zebra", b"\xff"]

    def test_encoder_rejects_bool_and_duplicate_utf8_keys(self) -> None:
        with pytest.raises(TypeError):
            bencode(True)
        with pytest.raises(TypeError):
            bencode({b"flag": False})
        with pytest.raises(BencodeError, match="Duplicate"):
            bencode({"dup": 1, b"dup": 2})
        with pytest.raises(TypeError):
            bencode({123: b"bad_key"})  # type: ignore[dict-item]

    @pytest.mark.parametrize(
        "bad_payload",
        [
            b"",
            b"i-0e",
            b"i00e",
            b"i01e",
            b"i-01e",
            b"ie",
            b"i-e",
            b"i12",
            b"01:a",
            b"00:",
            b"5:abc",
            b"l1:a",
            b"d1:ai1e",
            b"d1:bi1e1:ai2ee",  # unsorted keys
            b"d1:ai1e1:ai2ee",  # duplicate keys
            b"di1ei2ee",  # integer key
            b"i1ei2e",  # trailing bytes
            b"x",
        ],
    )
    def test_strict_decoder_rejects_malformed_and_non_canonical(self, bad_payload: bytes) -> None:
        with pytest.raises(BencodeError):
            bdecode(bad_payload, strict=True)


# ---------------------------------------------------------------------------
# 2. Piece Length Selection & Validation Tests
# ---------------------------------------------------------------------------


class TestPieceLength:
    def test_auto_piece_length_tiers(self) -> None:
        kib = 1024
        mib = 1024 * 1024
        gib = 1024 * mib
        assert choose_piece_length(0) == 256 * kib
        assert choose_piece_length(10 * mib) == 256 * kib
        assert choose_piece_length(256 * mib) == 256 * kib
        assert choose_piece_length(512 * mib) == 512 * kib
        assert choose_piece_length(1 * gib) == 512 * kib
        assert choose_piece_length(2 * gib) == 1 * mib
        assert choose_piece_length(4 * gib) == 2 * mib
        assert choose_piece_length(10 * gib) == 4 * mib
        assert choose_piece_length(32 * gib) == 8 * mib
        assert choose_piece_length(62 * gib) == 16 * mib

    @pytest.mark.parametrize("bad_len", [-16384, 0, 8192, 16383, 24576, 100_000, True])
    def test_validate_piece_length_rejects_invalid(self, bad_len: int) -> None:
        with pytest.raises(TorrentExportError):
            validate_piece_length(bad_len)

    @pytest.mark.parametrize("good_len", [16384, 32768, 65536, 262144, 1048576, 16777216])
    def test_validate_piece_length_accepts_powers_of_two(self, good_len: int) -> None:
        assert validate_piece_length(good_len) == good_len


# ---------------------------------------------------------------------------
# 3. Exact BEP 52 Merkle Tree Edge-Size & Reference Vector Tests
# ---------------------------------------------------------------------------


class TestBep52MerkleTree:
    def test_empty_file_zero_bytes(self) -> None:
        res = compute_file_merkle_tree(b"", piece_length=16384)
        assert res.length == 0
        assert res.leaf_count == 0
        assert res.piece_count == 0
        assert res.pieces_root is None
        assert res.piece_layer is None

    def test_one_byte_and_sub_16kib_no_padding(self) -> None:
        for data in (b"\x42", b"hello nosignalmesh", _deterministic_bytes(16383, seed=1)):
            res = compute_file_merkle_tree(data, piece_length=65536)
            expected_root = hashlib.sha256(data).digest()
            assert res.length == len(data)
            assert res.leaf_count == 1
            assert res.piece_count == 1
            assert res.pieces_root == expected_root
            assert res.piece_layer is None

    def test_exact_16kib_single_leaf(self) -> None:
        data = _deterministic_bytes(16384, seed=2)
        expected_root = hashlib.sha256(data).digest()
        for pl in (16384, 32768, 65536):
            res = compute_file_merkle_tree(data, piece_length=pl)
            assert res.leaf_count == 1
            assert res.pieces_root == expected_root
            assert res.piece_layer is None  # length <= piece_length -> no piece layer

    def test_16kib_plus_1_byte_two_leaves(self) -> None:
        data = _deterministic_bytes(16385, seed=3)
        h0 = hashlib.sha256(data[:16384]).digest()
        h1 = hashlib.sha256(data[16384:]).digest()
        expected_root = hashlib.sha256(h0 + h1).digest()

        # Case A: piece_length == 16384 -> multi-piece, piece_layer has [h0, h1]
        res_16k = compute_file_merkle_tree(data, piece_length=16384)
        assert res_16k.leaf_count == 2
        assert res_16k.piece_count == 2
        assert res_16k.pieces_root == expected_root
        assert res_16k.piece_layer == h0 + h1
        assert merkle_root_from_piece_layer(res_16k.piece_layer, 16384) == expected_root

        # Case B: piece_length == 32768 -> single piece, NO piece_layer
        res_32k = compute_file_merkle_tree(data, piece_length=32768)
        assert res_32k.leaf_count == 2
        assert res_32k.piece_count == 1
        assert res_32k.pieces_root == expected_root
        assert res_32k.piece_layer is None

    def test_three_blocks_48kib_manual_zero_hash_right_padding(self) -> None:
        # 3 full 16 KiB blocks -> padded to 4 leaves with 1 raw ZERO_HASH (b"\x00" * 32)
        data = _deterministic_bytes(3 * 16384, seed=4)
        h0 = hashlib.sha256(data[0:16384]).digest()
        h1 = hashlib.sha256(data[16384:32768]).digest()
        h2 = hashlib.sha256(data[32768:49152]).digest()

        left = hashlib.sha256(h0 + h1).digest()
        right = hashlib.sha256(h2 + ZERO_HASH).digest()
        expected_root = hashlib.sha256(left + right).digest()

        # Verify ZERO_HASH != sha256(b"\x00" * 16384)
        assert ZERO_HASH != hashlib.sha256(b"\x00" * 16384).digest()

        # With piece_length = 64 KiB -> single piece (no piece layer)
        res_64k = compute_file_merkle_tree(data, piece_length=65536)
        assert res_64k.pieces_root == expected_root
        assert res_64k.piece_layer is None

        # With piece_length = 32 KiB -> 2 pieces ([left, right])
        res_32k = compute_file_merkle_tree(data, piece_length=32768)
        assert res_32k.pieces_root == expected_root
        assert res_32k.piece_layer == left + right
        assert merkle_root_from_piece_layer(res_32k.piece_layer, 32768) == expected_root

        # With piece_length = 16 KiB -> 3 pieces ([h0, h1, h2], trailing ZERO_HASH omitted!)
        res_16k = compute_file_merkle_tree(data, piece_length=16384)
        assert res_16k.pieces_root == expected_root
        assert res_16k.piece_layer == h0 + h1 + h2
        assert merkle_root_from_piece_layer(res_16k.piece_layer, 16384) == expected_root

    def test_multi_piece_non_power_of_two_with_partial_final_piece(self) -> None:
        # 9 blocks (131073 bytes = 2 * 64 KiB + 1 byte) with piece_length = 64 KiB (4 blocks/piece)
        # Piece 0: h0..h3
        # Piece 1: h4..h7
        # Piece 2: [h8, Z0, Z0, Z0] -> sha256(sha256(h8+Z0) + sha256(Z0+Z0))
        # Pad piece 3 (omitted from piece_layer!): merkle_pad_hash(2) = sha256(sha256(Z0+Z0) + sha256(Z0+Z0))
        data = _deterministic_bytes(2 * 65536 + 1, seed=5)
        h = [hashlib.sha256(data[i : i + 16384]).digest() for i in range(0, len(data), 16384)]
        assert len(h) == 9

        p0 = hashlib.sha256(
            hashlib.sha256(h[0] + h[1]).digest() + hashlib.sha256(h[2] + h[3]).digest()
        ).digest()
        p1 = hashlib.sha256(
            hashlib.sha256(h[4] + h[5]).digest() + hashlib.sha256(h[6] + h[7]).digest()
        ).digest()
        pad1 = hashlib.sha256(ZERO_HASH + ZERO_HASH).digest()
        p2 = hashlib.sha256(hashlib.sha256(h[8] + ZERO_HASH).digest() + pad1).digest()
        pad2 = hashlib.sha256(pad1 + pad1).digest()
        assert merkle_pad_hash(1) == pad1
        assert merkle_pad_hash(2) == pad2

        expected_root = hashlib.sha256(
            hashlib.sha256(p0 + p1).digest() + hashlib.sha256(p2 + pad2).digest()
        ).digest()

        res = compute_file_merkle_tree(data, piece_length=65536)
        assert res.piece_count == 3
        assert res.piece_layer == p0 + p1 + p2
        assert len(res.piece_layer) == 3 * 32
        assert res.pieces_root == expected_root
        assert merkle_root_from_piece_layer(res.piece_layer, 65536) == expected_root

    @pytest.mark.parametrize(
        "file_size",
        [
            0,
            1,
            100,
            16383,
            16384,
            16385,
            32767,
            32768,
            32769,
            49152,
            65535,
            65536,
            65537,
            81920,
            131072,
            131073,
            196609,
            262144,
            262145,
        ],
    )
    @pytest.mark.parametrize("piece_length", [16384, 32768, 65536])
    def test_streaming_matches_naive_oracle_all_edge_sizes(
        self,
        file_size: int,
        piece_length: int,
    ) -> None:
        data = _deterministic_bytes(file_size, seed=100 + file_size)
        expected_root, expected_layer = _naive_bep52_oracle(data, piece_length)
        res = compute_file_merkle_tree(data, piece_length=piece_length)

        assert res.length == file_size
        assert res.pieces_root == expected_root
        assert res.piece_layer == expected_layer
        if expected_layer is not None:
            assert merkle_root_from_piece_layer(expected_layer, piece_length) == expected_root


# ---------------------------------------------------------------------------
# 4. Single-File Hybrid Descriptor, Determinism, Magnet, BEP 19, BLAKE3
# ---------------------------------------------------------------------------


class TestSingleFileHybridTorrent:
    def test_single_file_hybrid_structure_and_determinism(self, tmp_path: Path) -> None:
        zim_path = tmp_path / "washington_topo.zim"
        payload = _deterministic_bytes(200_000, seed=42)
        zim_path.write_bytes(payload)

        webseeds = [
            "https://archive.org/download/nosignal-wa/washington_topo.zim",
            "https://cdn.nosignalmaps.com/packs/washington_topo.zim",
        ]
        trackers = [
            "udp://tracker.opentrackr.org:1337/announce",
            "https://tracker.nosignalmesh.org/announce",
        ]

        desc1 = create_single_file_hybrid_torrent(
            zim_path,
            piece_length=32768,
            webseeds=webseeds,
            trackers=trackers,
            comment="Washington 1m LiDAR offline ZIM",
        )
        desc2 = create_single_file_hybrid_torrent(
            zim_path,
            piece_length=32768,
            webseeds=webseeds,
            trackers=trackers,
            comment="Washington 1m LiDAR offline ZIM",
        )

        # Strictly deterministic bytes
        assert desc1.torrent_bytes == desc2.torrent_bytes
        assert desc1.mode == "single"
        assert desc1.padding_files_count == 0
        assert desc1.padding_bytes == 0

        decoded = bdecode(desc1.torrent_bytes, strict=True)
        info = decoded[b"info"]
        assert info[b"meta version"] == 2
        assert info[b"name"] == b"washington_topo.zim"
        assert info[b"length"] == len(payload)
        assert info[b"piece length"] == 32768
        assert b"files" not in info
        assert b"creation date" not in decoded  # omitted by default for determinism

        # Verify v1/v2 info hashes match bencoded info dict
        info_raw = bencode(info)
        assert desc1.info_hash_v1 == hashlib.sha1(info_raw).digest()
        assert desc1.info_hash_v2 == hashlib.sha256(info_raw).digest()
        assert len(desc1.info_hash_v1_hex) == 40
        assert len(desc1.info_hash_v2_hex) == 64
        assert desc1.info_hash_v2_truncated_hex == desc1.info_hash_v2_hex[:40]

        # Verify BEP 19 url-list and trackers
        assert decoded[b"url-list"] == [u.encode("utf-8") for u in webseeds]
        assert decoded[b"announce"] == trackers[0].encode("utf-8")
        assert decoded[b"announce-list"] == [[t.encode("utf-8")] for t in trackers]

        # Verify v2 file tree and piece layers
        fentry = info[b"file tree"][b"washington_topo.zim"][b""]
        assert fentry[b"length"] == len(payload)
        pieces_root = fentry[b"pieces root"]
        assert pieces_root in decoded[b"piece layers"]
        assert merkle_root_from_piece_layer(decoded[b"piece layers"][pieces_root], 32768) == pieces_root

        # Verify Magnet URI formatting
        assert desc1.magnet_uri.startswith("magnet:?")
        parsed_qs = parse_qs(urlparse(desc1.magnet_uri).query)
        assert f"urn:btih:{desc1.info_hash_v1_hex}" in parsed_qs["xt"]
        assert f"urn:btmh:1220{desc1.info_hash_v2_hex}" in parsed_qs["xt"]
        assert parsed_qs["dn"] == ["washington_topo.zim"]
        assert parsed_qs["xl"] == [str(len(payload))]
        assert parsed_qs["ws"] == webseeds
        assert parsed_qs["tr"] == trackers

        # Verify full verification passes
        torrent_file = desc1.write(tmp_path / "washington_topo.zim.torrent")
        v = verify_hybrid_torrent(torrent_file, zim_path)
        assert v.valid is True
        assert v.errors == []
        assert v.v1_pieces_checked == (len(payload) + 32768 - 1) // 32768
        assert v.v2_files_checked == 1
        assert v.piece_layers_checked == 1

    def test_empty_single_file_hybrid_torrent(self, tmp_path: Path) -> None:
        empty_file = tmp_path / "empty.zim"
        empty_file.write_bytes(b"")

        desc = create_single_file_hybrid_torrent(empty_file, piece_length=16384)
        decoded = bdecode(desc.torrent_bytes, strict=True)
        info = decoded[b"info"]
        assert info[b"length"] == 0
        assert info[b"pieces"] == b""
        assert decoded[b"piece layers"] == {}
        assert info[b"file tree"] == {b"empty.zim": {b"": {b"length": 0}}}
        assert b"pieces root" not in info[b"file tree"][b"empty.zim"][b""]

        res = verify_hybrid_torrent(desc.torrent_bytes, empty_file)
        assert res.valid is True
        assert res.v1_pieces_checked == 0
        assert res.v2_files_checked == 1
        assert res.piece_layers_checked == 0

    def test_nosignalmesh_blake3_metadata_does_not_alter_info_hashes(self, tmp_path: Path) -> None:
        zim_path = tmp_path / "or_pack.zim"
        zim_path.write_bytes(_deterministic_bytes(70_000, seed=7))
        expected_b3, _ = blake3_file(zim_path)

        plain = create_single_file_hybrid_torrent(zim_path, piece_length=32768)
        with_b3 = create_single_file_hybrid_torrent(
            zim_path,
            piece_length=32768,
            include_blake3=True,
            extra_nosignalmesh_meta={"pack_id": "oregon-topo-2026"},
        )

        # Info hashes MUST remain identical because nosignalmesh metadata is top-level
        assert with_b3.info_hash_v1 == plain.info_hash_v1
        assert with_b3.info_hash_v2 == plain.info_hash_v2
        assert with_b3.blake3_root == expected_b3

        decoded = bdecode(with_b3.torrent_bytes, strict=True)
        assert decoded[b"nosignalmesh"][b"blake3_root"] == expected_b3.encode("ascii")
        assert decoded[b"nosignalmesh"][b"pack_id"] == b"oregon-topo-2026"

        res = verify_hybrid_torrent(with_b3.torrent_bytes, zim_path, verify_blake3=True)
        assert res.valid is True

    def test_invalid_webseed_and_tracker_urls_rejected(self, tmp_path: Path) -> None:
        f = tmp_path / "a.zim"
        f.write_bytes(b"abc")
        with pytest.raises(TorrentExportError, match="webseed"):
            create_single_file_hybrid_torrent(f, webseeds=["file:///etc/passwd"])
        with pytest.raises(TorrentExportError, match="webseed"):
            create_single_file_hybrid_torrent(f, webseeds=["ftp://mirror.example.org/a.zim"])
        with pytest.raises(TorrentExportError, match="tracker"):
            create_single_file_hybrid_torrent(f, trackers=["not-a-url"])

    def test_cross_check_bep52_manual_vector_and_optional_libtorrent(self, tmp_path: Path) -> None:
        # 1. Manual BEP 52 vector: 48 KiB (3 blocks) of all-zero bytes.
        # Proves right-padding uses raw 32x0x00 ZERO_HASH (NOT sha256(16 KiB of zeros)).
        zero_block_hash = hashlib.sha256(b"\x00" * BLOCK_SIZE).digest()
        assert zero_block_hash != ZERO_HASH
        left = hashlib.sha256(zero_block_hash + zero_block_hash).digest()
        right = hashlib.sha256(zero_block_hash + ZERO_HASH).digest()
        expected_v2_root = hashlib.sha256(left + right).digest()

        vec_path = tmp_path / "zero_48k.zim"
        vec_path.write_bytes(b"\x00" * (3 * BLOCK_SIZE))
        vec_desc = create_single_file_hybrid_torrent(vec_path, piece_length=32_768)
        vec_meta = bdecode(vec_desc.torrent_bytes, strict=True)
        vec_root = vec_meta[b"info"][b"file tree"][b"zero_48k.zim"][b""][b"pieces root"]
        assert vec_root == expected_v2_root
        assert vec_meta[b"piece layers"][vec_root] == left + right
        assert merkle_root_from_piece_layer(vec_meta[b"piece layers"][vec_root], 32_768) == expected_v2_root

        # 2. Optional libtorrent cross-check when libtorrent is installed
        try:
            import libtorrent as lt  # type: ignore[import-not-found]
        except ImportError:
            lt = None

        if lt is not None:
            zim_path = tmp_path / "cross_check.zim"
            zim_path.write_bytes(_deterministic_bytes(150_000, seed=99))
            desc = create_single_file_hybrid_torrent(zim_path, piece_length=32768)
            tpath = desc.write(tmp_path / "cross_check.zim.torrent")
            ti = lt.torrent_info(str(tpath))
            assert ti.info_hashes().has_v1()
            assert ti.info_hashes().has_v2()
            assert str(ti.info_hashes().v1) == desc.info_hash_v1_hex
            assert str(ti.info_hashes().v2) == desc.info_hash_v2_hex


# ---------------------------------------------------------------------------
# 5. Multi-File Hybrid Mode with BEP 47 Alignment Padding
# ---------------------------------------------------------------------------


class TestMultiFileHybridWithBep47Padding:
    def test_zim_plus_idx_plus_nested_and_empty_alignment(self, tmp_path: Path) -> None:
        bundle_dir = tmp_path / "cascade_bundle"
        (bundle_dir / "meta").mkdir(parents=True)

        # Deliberate mix of sizes vs piece_length = 32768:
        # 1. cascade.zim          : 70000 B (not aligned -> needs pad 32768 - (70000 % 32768) = 28304 B)
        # 2. cascade.zim.idx      : 32768 B (exact piece_length -> NO pad needed!)
        # 3. meta/empty.txt       : 0 B     (empty -> NO pad, NO pieces root)
        # 4. meta/manifest.json   : 1234 B  (last non-empty file -> NO trailing pad!)
        zim_bytes = _deterministic_bytes(70_000, seed=11)
        idx_bytes = _deterministic_bytes(32_768, seed=12)
        manifest_bytes = _deterministic_bytes(1_234, seed=13)

        (bundle_dir / "cascade.zim").write_bytes(zim_bytes)
        (bundle_dir / "cascade.zim.idx").write_bytes(idx_bytes)
        (bundle_dir / "meta" / "empty.txt").write_bytes(b"")
        (bundle_dir / "meta" / "manifest.json").write_bytes(manifest_bytes)

        piece_len = 32_768
        desc = create_multi_file_hybrid_torrent(
            bundle_dir,
            piece_length=piece_len,
            webseeds=["https://mirror.example.org/bundles/"],
            include_blake3=True,
        )

        assert desc.mode == "multi"
        assert desc.name == "cascade_bundle"
        assert desc.total_content_bytes == 70_000 + 32_768 + 0 + 1_234
        expected_pad = piece_len - (70_000 % piece_len)  # 28304
        assert desc.padding_files_count == 1
        assert desc.padding_bytes == expected_pad

        decoded = bdecode(desc.torrent_bytes, strict=True)
        info = decoded[b"info"]
        assert info[b"meta version"] == 2
        assert b"length" not in info
        v1_files = info[b"files"]

        # Exact v1 files order & BEP 47 padding check
        assert v1_files == [
            {b"length": 70_000, b"path": [b"cascade.zim"]},
            {b"attr": b"p", b"length": expected_pad, b"path": [b".pad", str(expected_pad).encode("ascii")]},
            {b"length": 32_768, b"path": [b"cascade.zim.idx"]},
            {b"length": 0, b"path": [b"meta", b"empty.txt"]},
            {b"length": 1_234, b"path": [b"meta", b"manifest.json"]},
        ]

        # Padding files MUST NOT appear in v2 file tree
        ft = info[b"file tree"]
        assert b".pad" not in ft
        assert ft[b"meta"][b"empty.txt"][b""] == {b"length": 0}
        assert b"pieces root" not in ft[b"meta"][b"empty.txt"][b""]

        # Independently verify v1 SHA-1 pieces over concatenated real + zero-pad stream
        v1_stream = zim_bytes + (b"\x00" * expected_pad) + idx_bytes + manifest_bytes
        expected_v1_pieces = b"".join(
            hashlib.sha1(v1_stream[i : i + piece_len]).digest()
            for i in range(0, len(v1_stream), piece_len)
        )
        assert info[b"pieces"] == expected_v1_pieces

        # Only cascade.zim (> piece_len) should be in piece layers
        zim_root = ft[b"cascade.zim"][b""][b"pieces root"]
        assert set(decoded[b"piece layers"].keys()) == {zim_root}

        # Verify against disk (both passing bundle_dir directly and parent tmp_path)
        res_direct = verify_hybrid_torrent(desc.torrent_bytes, bundle_dir, verify_blake3=True)
        assert res_direct.valid is True
        assert res_direct.v2_files_checked == 4
        assert res_direct.piece_layers_checked == 1

        res_parent = verify_hybrid_torrent(desc.torrent_bytes, tmp_path, verify_blake3=True)
        assert res_parent.valid is True

    def test_multi_file_explicit_file_list(self, tmp_path: Path) -> None:
        f1 = tmp_path / "region.zim"
        f2 = tmp_path / "region.zim.idx"
        f1.write_bytes(_deterministic_bytes(20_000, seed=21))
        f2.write_bytes(_deterministic_bytes(5_000, seed=22))

        desc = create_multi_file_hybrid_torrent([f1, f2], name="region_pair", piece_length=16_384)
        assert desc.padding_files_count == 1
        assert desc.padding_bytes == 16_384 - (20_000 % 16_384)
        res = verify_hybrid_torrent(desc.torrent_bytes, tmp_path)
        assert res.valid is True

    def test_multi_file_identical_files_dedup_piece_layer(self, tmp_path: Path) -> None:
        bundle = tmp_path / "dup_bundle"
        bundle.mkdir()
        same_data = _deterministic_bytes(50_000, seed=31)
        (bundle / "copy_a.zim").write_bytes(same_data)
        (bundle / "copy_b.zim").write_bytes(same_data)

        desc = create_multi_file_hybrid_torrent(bundle, piece_length=32_768)
        decoded = bdecode(desc.torrent_bytes, strict=True)
        # Identical files share one pieces_root -> deduplicated to 1 entry in piece layers
        assert len(decoded[b"piece layers"]) == 1
        res = verify_hybrid_torrent(desc.torrent_bytes, bundle)
        assert res.valid is True
        assert res.v2_files_checked == 2
        assert res.piece_layers_checked == 2


# ---------------------------------------------------------------------------
# 6. Corruption Detection & CLI End-to-End Tests
# ---------------------------------------------------------------------------


class TestCorruptionAndCli:
    @pytest.mark.parametrize("corrupt_offset", [0, 32768, 99_999])
    def test_verify_detects_single_byte_corruption(
        self,
        tmp_path: Path,
        corrupt_offset: int,
    ) -> None:
        zim_path = tmp_path / "pack.zim"
        original = bytearray(_deterministic_bytes(100_000, seed=55))
        zim_path.write_bytes(original)

        desc = create_single_file_hybrid_torrent(zim_path, piece_length=32_768)
        tpath = desc.write(tmp_path / "pack.zim.torrent")
        assert verify_hybrid_torrent(tpath, zim_path).valid is True

        # Flip exactly 1 bit in 1 byte
        corrupted = bytearray(original)
        corrupted[corrupt_offset] ^= 0x01
        zim_path.write_bytes(corrupted)

        res = verify_hybrid_torrent(tpath, zim_path)
        assert res.valid is False
        expected_bad_piece = corrupt_offset // 32_768
        assert res.v1_pieces_failed == [expected_bad_piece]
        assert res.v2_files_failed == ["pack.zim"]
        assert any("v2 Merkle root mismatch" in e for e in res.errors)
        assert any("v1 SHA-1 mismatch" in e for e in res.errors)

    def test_verify_detects_truncation_and_extension(self, tmp_path: Path) -> None:
        zim_path = tmp_path / "size_test.zim"
        original = _deterministic_bytes(40_000, seed=67)
        zim_path.write_bytes(original)
        desc = create_single_file_hybrid_torrent(zim_path, piece_length=32_768)

        # Truncate by 1 byte
        zim_path.write_bytes(original[:-1])
        res_trunc = verify_hybrid_torrent(desc.torrent_bytes, zim_path)
        assert res_trunc.valid is False
        assert any("size mismatch" in e.lower() for e in res_trunc.errors)

        # Extend by 1 byte
        zim_path.write_bytes(original + b"\x00")
        res_ext = verify_hybrid_torrent(desc.torrent_bytes, zim_path)
        assert res_ext.valid is False
        assert any("size mismatch" in e.lower() for e in res_ext.errors)

    def test_verify_detects_tampered_piece_layer_in_torrent(self, tmp_path: Path) -> None:
        zim_path = tmp_path / "layer_test.zim"
        zim_path.write_bytes(_deterministic_bytes(80_000, seed=66))

        desc = create_single_file_hybrid_torrent(zim_path, piece_length=32_768)
        meta = bdecode(desc.torrent_bytes, strict=True)
        root = meta[b"info"][b"file tree"][b"layer_test.zim"][b""][b"pieces root"]
        layer = bytearray(meta[b"piece layers"][root])
        layer[0] ^= 0xFF
        meta[b"piece layers"][root] = bytes(layer)

        tampered_bytes = bencode(meta)
        res = verify_hybrid_torrent(tampered_bytes, zim_path)
        assert res.valid is False
        assert any("piece layers" in e for e in res.errors)

    def test_cli_single_batch_bundle_and_verify_corruption(self, tmp_path: Path) -> None:
        packs_dir = tmp_path / "packs"
        out_dir = tmp_path / "torrents"
        packs_dir.mkdir()
        (packs_dir / "alpha.zim").write_bytes(_deterministic_bytes(50_000, seed=71))
        (packs_dir / "beta.zim").write_bytes(_deterministic_bytes(90_000, seed=72))
        (packs_dir / "alpha.zim.idx").write_bytes(_deterministic_bytes(4_096, seed=73))

        manifest_path = out_dir / "manifest.json"
        # 1. Batch directory export (*.zim)
        proc = subprocess.run(
            [
                sys.executable,
                str(CLI_SCRIPT),
                str(packs_dir),
                "--glob",
                "*.zim",
                "--piece-length",
                "32K",
                "--output-dir",
                str(out_dir),
                "--webseed-base",
                "https://archive.org/download/nosignal-test/",
                "--include-blake3",
                "--manifest-out",
                str(manifest_path),
                "--json",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        stdout_manifest = json.loads(proc.stdout)
        disk_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        assert stdout_manifest == disk_manifest
        assert disk_manifest["count"] == 2
        names = [t["name"] for t in disk_manifest["torrents"]]
        assert names == ["alpha.zim", "beta.zim"]
        assert disk_manifest["torrents"][0]["url_list"] == [
            "https://archive.org/download/nosignal-test/alpha.zim"
        ]
        assert len(disk_manifest["torrents"][0]["blake3_root"]) == 64

        # 2. Batch --verify passes
        vproc = subprocess.run(
            [
                sys.executable,
                str(CLI_SCRIPT),
                "--verify",
                str(out_dir),
                "--target",
                str(packs_dir),
                "--verify-blake3",
                "--json",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert vproc.returncode == 0, vproc.stderr
        vdata = json.loads(vproc.stdout)
        assert vdata["all_valid"] is True
        assert vdata["checked_count"] == 2

        # 3. Bundle mode (.zim + .zim.idx)
        bundle_out = tmp_path / "alpha_bundle.torrent"
        bproc = subprocess.run(
            [
                sys.executable,
                str(CLI_SCRIPT),
                str(packs_dir / "alpha.zim"),
                str(packs_dir / "alpha.zim.idx"),
                "--bundle",
                "--name",
                "alpha_bundle",
                "--piece-length",
                "32K",
                "--output",
                str(bundle_out),
                "--json",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert bproc.returncode == 0, bproc.stderr
        bdata = json.loads(bproc.stdout)
        assert bdata["torrents"][0]["mode"] == "multi"
        assert bdata["torrents"][0]["padding_files_count"] == 1

        vbproc = subprocess.run(
            [
                sys.executable,
                str(CLI_SCRIPT),
                "--verify",
                str(bundle_out),
                "--target",
                str(packs_dir),
                "--json",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert vbproc.returncode == 0, vbproc.stderr
        assert json.loads(vbproc.stdout)["all_valid"] is True

        # 4. Corrupt 1 byte of alpha.zim -> --verify MUST exit 1
        alpha_path = packs_dir / "alpha.zim"
        raw = bytearray(alpha_path.read_bytes())
        raw[12_345] ^= 0x80
        alpha_path.write_bytes(raw)

        fail_proc = subprocess.run(
            [
                sys.executable,
                str(CLI_SCRIPT),
                "--verify",
                str(out_dir / "alpha.zim.torrent"),
                "--target",
                str(alpha_path),
                "--verify-blake3",
                "--json",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert fail_proc.returncode == 1
        fail_data = json.loads(fail_proc.stdout)
        assert fail_data["all_valid"] is False
        assert fail_data["results"][0]["v1_pieces_failed"] == [0]
        assert fail_data["results"][0]["v2_files_failed"] == ["alpha.zim"]

    def test_build_hybrid_magnet_uri_validation(self) -> None:
        v1 = "a" * 40
        v2 = "b" * 64
        uri = build_hybrid_magnet_uri(
            info_hash_v1_hex=v1,
            info_hash_v2_hex=v2,
            display_name="my pack.zim",
            exact_length=12345,
            webseeds=["https://archive.org/download/x/my%20pack.zim"],
        )
        assert f"xt=urn:btih:{v1}" in uri
        assert f"xt=urn:btmh:1220{v2}" in uri
        assert "dn=my%20pack.zim" in uri
        assert "xl=12345" in uri

        with pytest.raises(TorrentExportError):
            build_hybrid_magnet_uri(info_hash_v1_hex="short", info_hash_v2_hex=v2)
        with pytest.raises(TorrentExportError):
            build_hybrid_magnet_uri(info_hash_v1_hex=v1, info_hash_v2_hex="short")
