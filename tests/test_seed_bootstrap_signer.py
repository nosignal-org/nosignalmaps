"""Tests for scripts/sign_bootstrap_catalog.py offline Release Signing CLI."""

from __future__ import annotations

import json
from pathlib import Path
import pytest

from scripts import sign_bootstrap_catalog as signer


def test_keygen_build_catalog_sign_and_verify_roundtrip(tmp_path: Path) -> None:
    key_path = tmp_path / "release_key.json"
    assert signer.main(["keygen", "--out", str(key_path)]) == 0
    key_data = json.loads(key_path.read_text(encoding="utf-8"))
    pub_hex = key_data["public_key_hex"]
    assert len(pub_hex) == 64

    # Build a synthetic downloads dir with .zim + spatial .zim.idx
    dl_dir = tmp_path / "downloads"
    dl_dir.mkdir()
    zim_file = dl_dir / "nosignal_terrain_us-ut-zion.zim"
    zim_file.write_bytes(b"ZIM_STUB_CONTENT_FOR_CATALOG")
    idx_file = dl_dir / "nosignal_terrain_us-ut-zion.zim.idx"
    idx_file.write_text(
        json.dumps(
            {
                "title": "Zion National Park",
                "region": "us-ut-zion",
                "bounds": [-113.22, 37.14, -112.82, 37.50],
                "tile_count": 4200,
                "size_bytes": 12345678,
                "tiers": {"terrain-base": {}, "terrain-lidar": {}},
                "sha256": "ab" * 32,
            }
        ),
        encoding="utf-8",
    )

    cat_path = tmp_path / "catalog.json"
    assert (
        signer.main(
            [
                "build-catalog",
                "--downloads-dir",
                str(dl_dir),
                "--out",
                str(cat_path),
                "--base-url",
                "https://maps.nosignalmaps.com",
            ]
        )
        == 0
    )
    catalog = json.loads(cat_path.read_text(encoding="utf-8"))
    assert catalog["schema"] == "nosignal.catalog.v1"
    assert len(catalog["packs"]) == 1
    pack = catalog["packs"][0]
    assert pack["project"] == "terrain"
    assert pack["bounds"] == [-113.22, 37.14, -112.82, 37.50]
    assert pack["tiers"] == ["terrain-base", "terrain-lidar"]
    assert pack["url"] == "https://maps.nosignalmaps.com/nosignal_terrain_us-ut-zion.zim"
    assert pack["idx_url"] == "https://maps.nosignalmaps.com/nosignal_terrain_us-ut-zion.zim.idx"

    # Sign bootstrap manifest (prod + mesh seed + public R2 + private Seed-Gate + Archive.org)
    boot_path = tmp_path / "bootstrap.json"
    assert (
        signer.main(
            [
                "sign-bootstrap",
                "--key",
                str(key_path),
                "--seq",
                "12",
                "--out",
                str(boot_path),
                "--channel",
                "beta",
                "--catalog-url",
                "https://bootstrap.nosignalmaps.com/v1/catalog.json",
                "--mesh-seed",
                f"{'aa' * 32}@https://relay.example.org",
                "--seed-gate-url",
                "https://seed.nosignalmaps.com",
                "--seed-gate-requires-token",
                "--http-mirror",
                "public-r2=https://maps.nosignalmaps.com@10",
                "--http-mirror",
                "archive-org=https://archive.org/download/nosignalmaps-flagship-packs@30",
            ]
        )
        == 0
    )
    assert signer.main(["verify", "--bootstrap", str(boot_path), "--pubkey", pub_hex, "--min-seq", "12"]) == 0

    boot = json.loads(boot_path.read_text(encoding="utf-8"))
    assert boot["channel"] == "beta"
    assert boot["seed_gate"] == {"url": "https://seed.nosignalmaps.com", "requires_token": True}
    assert [m["id"] for m in boot["http_mirrors"]] == ["public-r2", "archive-org"]

    # Rollback rejected
    with pytest.raises(ValueError, match="catalog_seq"):
        signer.verify_bootstrap_dict(boot, [pub_hex], min_seq=13)

    # Untrusted key rejected
    with pytest.raises(ValueError, match="trusted_pubkeys"):
        signer.verify_bootstrap_dict(boot, ["ff" * 32], min_seq=0)

    # Tampered payload rejected
    tampered = dict(boot)
    tampered["catalog_seq"] = 99
    with pytest.raises(ValueError, match="Ed25519 signature"):
        signer.verify_bootstrap_dict(tampered, [pub_hex], min_seq=0)


def test_security_invariants_reject_raw_r2_and_ip_relays(tmp_path: Path) -> None:
    key_path = tmp_path / "key.json"
    signer.main(["keygen", "--out", str(key_path)])

    with pytest.raises(ValueError, match="zero-IP"):
        signer.main(
            [
                "sign-bootstrap",
                "--key",
                str(key_path),
                "--seq",
                "1",
                "--out",
                str(tmp_path / "bad_ip.json"),
                "--mesh-seed",
                f"{'aa' * 32}@https://192.0.2.10:3340",
            ]
        )

    for bad_url in (
        "https://acct.r2.cloudflarestorage.com/nosignalmesh-seed-private",
        "https://pub-1234.r2.dev",
    ):
        with pytest.raises(ValueError, match="raw R2"):
            signer.main(
                [
                    "sign-bootstrap",
                    "--key",
                    str(key_path),
                    "--seq",
                    "1",
                    "--out",
                    str(tmp_path / "bad_r2.json"),
                    "--http-mirror",
                    f"bad={bad_url}@10",
                ]
            )


def test_transfer_policy_and_client_versions_sign_verify_and_reject_invalid(tmp_path: Path) -> None:
    key_path = tmp_path / "key.json"
    signer.main(["keygen", "--out", str(key_path)])
    pub_hex = json.loads(key_path.read_text(encoding="utf-8"))["public_key_hex"]

    tp = {
        "p2p_piece_size_bytes": 4194304,
        "wan_max_per_peer_inflight": 8,
        "lan_max_per_peer_inflight": 16,
        "lan_prefer_http_range": True,
        "lan_max_rtt_ms": 15,
        "hybrid_r2_webseed_enabled": True,
        "r2_range_chunk_bytes": 33554432,
        "r2_max_concurrent_streams": 2,
        "stall_timeout_s": 90,
        "allow_r2_for_metered": False,
    }
    cv = {
        "mesh_node": {
            "latest": "0.2.0",
            "min_recommended": "0.1.5",
            "min_seed_gate": "0.1.0",
            "release_url": "https://bootstrap.nosignalmaps.com/releases/mesh",
            "manifest_url": "https://bootstrap.nosignalmaps.com/releases/mesh/release-manifest.json",
        },
        "map_ios": {
            "latest": "0.2.0",
            "min_recommended": "0.1.0",
            "min_seed_gate": "0.1.0",
            "release_url": "https://bootstrap.nosignalmaps.com/releases/ios",
        },
    }
    cv_file = tmp_path / "client_versions.json"
    cv_file.write_text(json.dumps(cv), encoding="utf-8")

    out_path = tmp_path / "bootstrap_ext.json"
    assert (
        signer.main(
            [
                "sign-bootstrap",
                "--key",
                str(key_path),
                "--seq",
                "5",
                "--out",
                str(out_path),
                "--transfer-policy-json",
                json.dumps(tp),
                "--client-versions-json",
                f"@{cv_file}",
            ]
        )
        == 0
    )
    assert signer.main(["verify", "--bootstrap", str(out_path), "--pubkey", pub_hex, "--min-seq", "5"]) == 0
    parsed = json.loads(out_path.read_text(encoding="utf-8"))
    assert parsed["transfer_policy"] == tp
    assert parsed["client_versions"] == cv

    # Reject raw R2 manifest_url
    bad_cv_r2 = dict(cv)
    bad_cv_r2["mesh_node"] = dict(cv["mesh_node"], manifest_url="https://acct.r2.cloudflarestorage.com/manifest.json")
    with pytest.raises(ValueError, match="raw R2"):
        signer.main(
            [
                "sign-bootstrap",
                "--key",
                str(key_path),
                "--seq",
                "6",
                "--out",
                str(tmp_path / "bad_cv_r2.json"),
                "--client-versions-json",
                json.dumps(bad_cv_r2),
            ]
        )

    # Reject invalid SemVer
    bad_cv_ver = {"mesh_node": {"latest": "v0.2", "min_recommended": "0.1.0", "min_seed_gate": "0.1.0"}}
    with pytest.raises(ValueError, match="SemVer"):
        signer.main(
            [
                "sign-bootstrap",
                "--key",
                str(key_path),
                "--seq",
                "7",
                "--out",
                str(tmp_path / "bad_cv_ver.json"),
                "--client-versions-json",
                json.dumps(bad_cv_ver),
            ]
        )

    # Reject float in integer transfer_policy field
    bad_tp = dict(tp, lan_max_rtt_ms=15.0)
    with pytest.raises(ValueError, match="integer"):
        signer.main(
            [
                "sign-bootstrap",
                "--key",
                str(key_path),
                "--seq",
                "8",
                "--out",
                str(tmp_path / "bad_tp.json"),
                "--transfer-policy-json",
                json.dumps(bad_tp),
            ]
        )
