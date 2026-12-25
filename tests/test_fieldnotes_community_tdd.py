"""TDD & Validation Suite for FieldNotes Community POIs, Hybrid CRDT Sync & Zero-Cloud Media (FN-V01..FN-V20)."""

from __future__ import annotations

import io
from pathlib import Path
import struct
import zlib

from blake3 import blake3
from PIL import Image
import pytest

from terrazim.fieldnotes import (
    ALLOWED_FORMATS,
    ALLOWED_WIDTHS,
    AnchorageAttributes,
    BAO_CHUNK_GROUP_BYTES,
    BackcountryAttributes,
    BlobStore,
    Ed25519Keypair,
    FieldNoteRecord,
    GeoShardedReplica,
    HamAttributes,
    HazardAttributes,
    MARINEZIM_CANONICAL_LAYERS,
    MAX_EVENT_PAYLOAD_BYTES,
    MAX_FUTURE_SKEW_SECONDS,
    MarinaAttributes,
    MediaRef,
    MediaResizer,
    ModLabel,
    NON_SOLAS_NOTICE,
    NullLoroWikiAdapter,
    LoroWikiAdapter,
    OverlandAttributes,
    ProtectionRose,
    RateLimiter,
    ReplayGuard,
    ReviewAttributes,
    SCHEMA_V1,
    SCHEMA_V2,
    VIEWER_DIST_BUDGET_BYTES,
    VersionVector,
    WIND_SECTORS_8,
    WIND_SECTORS_16,
    bucket_quality,
    check_event_payload_size,
    check_pixel_bomb,
    check_redistribution_allowed,
    check_viewer_dist_budget,
    clamp_observed_at,
    compute_thumbhash_token,
    detect_outdated_snapshot_base,
    downgrade_v2_to_v1_compat,
    ed25519_public_key_from_seed,
    ed25519_sign,
    ed25519_verify,
    encode_geohash,
    evaluate_hazard_staleness,
    geohash4,
    map_to_marinezim_overlay,
    ranking_score,
    rebase_outbox,
    reject_personal_tracks,
    sanitize_markdown,
    sign_event,
    sign_media_url,
    sniff_mime,
    strip_metadata_and_orient,
    strip_private_metadata,
    upgrade_v1_to_v2,
    validate_pack_license_isolation,
    validate_safe_markdown,
    verify_event,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
VIEWER_DIST_DIR = REPO_ROOT / "viewer" / "dist"
DAY_S = 86_400.0
BASE_TS = 1_760_000_000.0  # Fixed deterministic epoch


def _make_rose_8(default: float = 0.7, **overrides: float) -> dict[str, float]:
    rose = {s: default for s in WIND_SECTORS_8}
    rose.update(overrides)
    return rose


def _make_rose_16(default: float = 0.6, **overrides: float) -> dict[str, float]:
    rose = {s: default for s in WIND_SECTORS_16}
    rose.update(overrides)
    return rose


def _make_test_image_bytes(
    size: tuple[int, int] = (1280, 720),
    fmt: str = "JPEG",
    *,
    orientation: int | None = None,
    with_gps: bool = False,
) -> bytes:
    # Asymmetric gradient so rotation is detectable by dimensions & pixel layout.
    img = Image.new("RGB", size, (30, 120, 200))
    for x in range(0, min(size[0], 200)):
        for y in range(0, min(size[1], 100)):
            img.putpixel((x, y), (240, 40, 20))
    buf = io.BytesIO()
    if fmt == "JPEG" and (orientation is not None or with_gps):
        exif = img.getexif()
        if orientation is not None:
            exif[0x0112] = orientation
        if with_gps:
            exif[0x010F] = "TestCamVendor"
            exif[0x0110] = "TestModel9000"
            exif[0xA431] = "SN-SECRET-123456"
            gps_ifd = exif.get_ifd(0x8825)
            gps_ifd[1] = "N"
            gps_ifd[2] = (48.0, 30.0, 15.0)
            gps_ifd[3] = "W"
            gps_ifd[4] = (122.0, 45.0, 10.0)
        img.save(buf, format="JPEG", quality=85, exif=exif.tobytes())
    else:
        img.save(buf, format=fmt)
    return buf.getvalue()


def _make_png_header_bomb(width: int, height: int) -> bytes:
    """Build a minimal syntactically valid PNG header advertising huge dimensions."""
    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IEND", b"")


# ---------------------------------------------------------------------------
# FN-V01..FN-V04: Schema, Anchorage, Marina/Overland/Ham, Hazard Safety
# ---------------------------------------------------------------------------


def test_fn_v01_canonical_v2_v1_schema_roundtrip():
    """FN-V01: Canonical nosignal.fieldnotes.v2 record round-trips and stays backward-compatible with v1."""
    v1 = {
        "schema": SCHEMA_V1,
        "id": "fn-anch-001",
        "record_type": "poi",
        "domain": "marine",
        "category": "anchorage",
        "lat": 48.5321,
        "lon": -123.0189,
        "geohash": "",
        "title": "Echo Bay Cove",
        "body_md": "Protected cove with **good sand** holding.",
        "attributes": {"holding": "good"},
        "observed_at": BASE_TS,
        "ttl_seconds": None,
        "license": "CC0-1.0",
        "source_feed_id": "local",
        "trust_tier": "curated",
        "author_pubkey": "a" * 64,
        "signature_alg": "ed25519",
        "signature": "b" * 128,
    }
    upgraded = upgrade_v1_to_v2(v1)
    assert upgraded["schema"] == SCHEMA_V2
    assert upgraded["poi_id"] == "fn-anch-001"
    assert len(upgraded["geohash"]) == 7
    assert upgraded["parent_ids"] == []
    assert upgraded["media"] == []

    rec = FieldNoteRecord.from_dict(v1)
    assert rec.schema == SCHEMA_V2
    dumped = rec.to_dict()
    assert FieldNoteRecord.from_dict(dumped).title == "Echo Bay Cove"

    compat_v1 = downgrade_v2_to_v1_compat(dumped)
    assert compat_v1["schema"] == SCHEMA_V1
    assert compat_v1["id"] == "fn-anch-001"
    assert "parent_ids" not in compat_v1
    assert "media" not in compat_v1

    with pytest.raises(ValueError, match="unknown schema"):
        upgrade_v1_to_v2({"schema": "bogus.v99"})


def test_fn_v02_marine_anchorage_schema_rose_holding_depth_swing_dinghy():
    """FN-V02: Marine Anchorage validates 8/16-sector wind/swell roses, holding, depth+datum, swing, dinghy."""
    anch8 = AnchorageAttributes(
        wind_rose=_make_rose_8(0.8, SW=0.2),
        swell_rose=_make_rose_8(0.9, SW=0.3),
        holding="excellent",
        bottom_type="mud",
        min_depth_m=4.5,
        max_depth_m=9.2,
        depth_datum="MLLW",
        swing_room_m=120.0,
        dinghy_dock=True,
        shore_access="dock",
        mooring_buoys=4,
    )
    data8 = anch8.to_dict()
    assert data8["holding"] == "excellent"
    assert data8["depth_datum"] == "MLLW"
    assert data8["dinghy_dock"] is True

    # 16-sector rose support
    rose16 = ProtectionRose.from_dict(_make_rose_16(0.75, NNW=0.1))
    assert len(rose16.to_dict()) == 16

    # Invalid cases
    with pytest.raises(ValueError, match="8 or 16 sectors"):
        ProtectionRose.from_dict({"N": 0.5, "S": 0.5}).validate()
    with pytest.raises(ValueError, match="value must be in"):
        ProtectionRose.from_dict(_make_rose_8(0.5, N=1.5)).validate()
    with pytest.raises(ValueError, match="depth bounds invalid"):
        AnchorageAttributes(
            wind_rose=_make_rose_8(), swell_rose=_make_rose_8(), min_depth_m=10.0, max_depth_m=4.0
        ).validate()
    with pytest.raises(ValueError, match="invalid holding"):
        AnchorageAttributes(
            wind_rose=_make_rose_8(), swell_rose=_make_rose_8(), holding="magic"
        ).validate()


def test_fn_v03_marina_overland_backcountry_and_ham_poi_schemas():
    """FN-V03: Marina, Overland, Backcountry, and Ham attribute schemas validate cleanly."""
    marina = MarinaAttributes(
        vhf_ch="66A",
        diesel=True,
        gas=True,
        water=True,
        pumpout=True,
        shore_power=("30A", "50A"),
        slips=84,
        transient_rate_usd=2.25,
        max_loa_m=24.0,
        max_draft_m=3.6,
        haulout=False,
        wifi=True,
    )
    md = marina.to_dict()
    assert md["vhf_ch"] == "66A"
    assert md["shore_power"] == ["30A", "50A"]

    overland = OverlandAttributes(
        surface="dirt",
        clearance_cm=25,
        vehicle_class="4wd",
        water_source="seasonal_creek",
        water_treatment_required=True,
        camp_sites=3,
        fire_ring=True,
        cell_signal="weak",
        permit_required=False,
        max_rig_length_m=7.5,
    )
    assert overland.to_dict()["vehicle_class"] == "4wd"

    bc = BackcountryAttributes(
        elevation_m=1840.0,
        trail_condition="snow_patches",
        snow_depth_cm=20.0,
        water_reliability="reliable",
        bear_canister_required=True,
        exposure="high",
    )
    assert bc.to_dict()["bear_canister_required"] is True

    ham = HamAttributes(
        frequency_mhz=146.94,
        mode="FM",
        offset_mhz=-0.6,
        tone_hz=103.5,
        status="operational",
        emcomm_role="mountain_top_relay",
    )
    assert ham.to_dict()["frequency_mhz"] == 146.94

    with pytest.raises(ValueError, match="transient_rate_usd"):
        MarinaAttributes(transient_rate_usd=-1.0).validate()
    with pytest.raises(ValueError, match="frequency_mhz"):
        HamAttributes(frequency_mhz=0.0).validate()


def test_fn_v04_hazard_safety_ttl_staleness_nonsolas_and_no_single_user_clear():
    """FN-V04: Hazard requires TTL + Non-SOLAS notice, evaluates staleness, and blocks single-user clear."""
    hz_attr = HazardAttributes(
        hazard_type="submerged_log",
        severity="danger",
        verified_status="unverified",
        datum="MLLW",
    )
    assert NON_SOLAS_NOTICE in hz_attr.to_dict()["notice"]

    hz_rec = FieldNoteRecord(
        id="hz-001",
        poi_id="poi-bay-1",
        record_type="hazard",
        domain="marine",
        category="submerged_obstruction",
        lat=48.5,
        lon=-123.0,
        title="Half-submerged piling",
        body_md="Spotted near north channel marker.",
        observed_at=BASE_TS,
        ttl_seconds=10 * int(DAY_S),
        attributes=hz_attr.to_dict(),
    )
    hz_rec.validate()
    assert evaluate_hazard_staleness(hz_rec.to_dict(), BASE_TS + DAY_S)["badge"] == "fresh"
    assert evaluate_hazard_staleness(hz_rec.to_dict(), BASE_TS + 6 * DAY_S)["badge"] == "stale"
    assert evaluate_hazard_staleness(hz_rec.to_dict(), BASE_TS + 12 * DAY_S)["badge"] == "expired"

    # Missing Non-SOLAS or missing TTL fails validation
    with pytest.raises(ValueError, match="ttl_seconds"):
        FieldNoteRecord(
            id="hz-bad",
            poi_id="p",
            record_type="hazard",
            domain="marine",
            category="shoaling",
            lat=48.5,
            lon=-123.0,
            title="Shoal",
            body_md="Shallow spot.",
            observed_at=BASE_TS,
            ttl_seconds=None,
            attributes={"severity": "warning"},
        ).validate()

    # Single or double community clear MUST NOT clear a danger hazard; quorum=3 or official clears it.
    kp_a, kp_b, kp_c, kp_d = (Ed25519Keypair.generate() for _ in range(4))
    rep = GeoShardedReplica("boat-1")
    hz_ev = rep.append_local_event(hz_rec.to_dict(), kp_a, now_ts=BASE_TS)
    wot = {
        kp_a.public_key_hex: 0.8,
        kp_b.public_key_hex: 0.8,
        kp_c.public_key_hex: 0.8,
        kp_d.public_key_hex: 0.8,
    }

    rep.append_local_event(
        {
            "id": "clr-1",
            "poi_id": "poi-bay-1",
            "record_type": "hazard_clear",
            "domain": "marine",
            "category": "submerged_obstruction",
            "lat": 48.5,
            "lon": -123.0,
            "title": "Cleared?",
            "body_md": "Did not see it at high tide.",
            "observed_at": BASE_TS + 100,
            "target_event_id": hz_ev["event_id"],
            "trust_tier": "community",
        },
        kp_b,
        now_ts=BASE_TS + 100,
    )
    mat1 = rep.materialize_poi("poi-bay-1", now_ts=BASE_TS + 200, wot_scores=wot, hazard_clear_quorum_k=3)
    assert mat1["hazards"][0]["status"] == "active"
    assert mat1["hazards"][0]["notice"] == NON_SOLAS_NOTICE

    # Second independent WoT reporter is still below quorum=3
    rep.append_local_event(
        {
            "id": "clr-2",
            "poi_id": "poi-bay-1",
            "record_type": "hazard_clear",
            "domain": "marine",
            "category": "submerged_obstruction",
            "lat": 48.5,
            "lon": -123.0,
            "title": "Still looks clear",
            "body_md": "Low tide pass saw nothing.",
            "observed_at": BASE_TS + 200,
            "target_event_id": hz_ev["event_id"],
            "trust_tier": "community",
        },
        kp_c,
        now_ts=BASE_TS + 200,
    )
    mat2 = rep.materialize_poi("poi-bay-1", now_ts=BASE_TS + 300, wot_scores=wot, hazard_clear_quorum_k=3)
    assert mat2["hazards"][0]["status"] == "active"

    # Third independent WoT reporter meets quorum=3
    rep.append_local_event(
        {
            "id": "clr-3",
            "poi_id": "poi-bay-1",
            "record_type": "hazard_clear",
            "domain": "marine",
            "category": "submerged_obstruction",
            "lat": 48.5,
            "lon": -123.0,
            "title": "Confirmed removed",
            "body_md": "Sounded clear at slack low water.",
            "observed_at": BASE_TS + 300,
            "target_event_id": hz_ev["event_id"],
            "trust_tier": "community",
        },
        kp_d,
        now_ts=BASE_TS + 300,
    )
    mat3 = rep.materialize_poi("poi-bay-1", now_ts=BASE_TS + 400, wot_scores=wot, hazard_clear_quorum_k=3)
    assert mat3["hazards"][0]["status"] == "cleared"


# ---------------------------------------------------------------------------
# FN-V05..FN-V08: Hybrid CRDT Per-Field LWW, Multi-Month Convergence,
#                 Geo-Sharded Delta Sync, Shallow Snapshot Rebase, Consensus
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("offline_days", [30, 90, 180])
def test_fn_v05_hybrid_per_field_lww_and_multi_month_offline_sec_merge(offline_days: int):
    """FN-V05: Multi-device 30/90/180-day offline edits merge per-field (no whole-POI clobber) & converge."""
    kp_a, kp_b, kp_c = (Ed25519Keypair.generate() for _ in range(3))
    wot = {kp_a.public_key_hex: 0.7, kp_b.public_key_hex: 0.9, kp_c.public_key_hex: 0.8}

    boat_a = GeoShardedReplica("boat-a")
    boat_b = GeoShardedReplica("boat-b")
    boat_c = GeoShardedReplica("boat-c")

    # Initial shared POI
    init = boat_a.append_local_event(
        {
            "id": "poi-init",
            "poi_id": "marina-1",
            "record_type": "poi",
            "domain": "marine",
            "category": "marina",
            "lat": 48.54,
            "lon": -123.01,
            "title": "Harbor Marina",
            "body_md": "Full service marina.",
            "observed_at": BASE_TS,
            "attributes": {"vhf_ch": "66A", "slips": 60, "diesel": True},
        },
        kp_a,
        now_ts=BASE_TS,
    )
    boat_b.ingest_event(init, local_now_ts=BASE_TS)
    boat_c.ingest_event(init, local_now_ts=BASE_TS)

    t_later = BASE_TS + offline_days * DAY_S
    # Boat A updates VHF while offline
    boat_a.append_local_event(
        {
            "id": f"edit-vhf-{offline_days}",
            "poi_id": "marina-1",
            "record_type": "field_edit",
            "domain": "marine",
            "category": "marina",
            "lat": 48.54,
            "lon": -123.01,
            "title": "VHF update",
            "body_md": "Switched to 78A.",
            "observed_at": t_later - 10,
            "field_patch": {"vhf_ch": "78A"},
        },
        kp_a,
        now_ts=t_later,
    )
    # Boat B updates slips concurrently while offline (must NOT wipe VHF edit!)
    boat_b.append_local_event(
        {
            "id": f"edit-slips-{offline_days}",
            "poi_id": "marina-1",
            "record_type": "field_edit",
            "domain": "marine",
            "category": "marina",
            "lat": 48.54,
            "lon": -123.01,
            "title": "Slips update",
            "body_md": "Added new transient dock.",
            "observed_at": t_later,
            "field_patch": {"slips": 75},
        },
        kp_b,
        now_ts=t_later,
    )
    # Boat C updates diesel status via higher trust tier (`official`) even with older timestamp
    boat_c.append_local_event(
        {
            "id": f"edit-diesel-{offline_days}",
            "poi_id": "marina-1",
            "record_type": "field_edit",
            "domain": "marine",
            "category": "marina",
            "lat": 48.54,
            "lon": -123.01,
            "title": "Official diesel notice",
            "body_md": "Diesel temporarily offline for tank inspection.",
            "observed_at": BASE_TS + 50,
            "trust_tier": "official",
            "field_patch": {"diesel": False},
        },
        kp_c,
        now_ts=t_later,
    )

    # Different gossip orders across boats must produce identical materialized state (SEC).
    boat_a.sync_pair(boat_b, local_now_ts=t_later)
    boat_b.sync_pair(boat_c, local_now_ts=t_later)
    boat_c.sync_pair(boat_a, local_now_ts=t_later)

    mat_a = boat_a.materialize_poi("marina-1", now_ts=t_later, wot_scores=wot)
    mat_b = boat_b.materialize_poi("marina-1", now_ts=t_later, wot_scores=wot)
    mat_c = boat_c.materialize_poi("marina-1", now_ts=t_later, wot_scores=wot)

    assert mat_a["fields"] == mat_b["fields"] == mat_c["fields"]
    assert mat_a["fields"]["vhf_ch"] == "78A"
    assert mat_a["fields"]["slips"] == 75
    assert mat_a["fields"]["diesel"] is False  # official tier wins over older/lower community
    assert isinstance(NullLoroWikiAdapter(), LoroWikiAdapter)


def test_fn_v06_geo_sharded_vv_delta_export_import_and_sneakernet_sync():
    """FN-V06: Geo-sharded (`geohash4`) VV deltas sync only requested shards and round-trip .poidelta.json.gz."""
    kp = Ed25519Keypair.generate()
    hub = GeoShardedReplica("hub")
    boat = GeoShardedReplica("boat")

    ev_pnw = hub.append_local_event(
        {
            "id": "pnw-1",
            "poi_id": "pnw-cove",
            "record_type": "poi",
            "domain": "marine",
            "category": "anchorage",
            "lat": 48.5,
            "lon": -123.0,
            "title": "PNW Cove",
            "body_md": "San Juans anchorage.",
            "observed_at": BASE_TS,
        },
        kp,
        now_ts=BASE_TS,
    )
    ev_baja = hub.append_local_event(
        {
            "id": "baja-1",
            "poi_id": "baja-bay",
            "record_type": "poi",
            "domain": "marine",
            "category": "anchorage",
            "lat": 24.1,
            "lon": -110.3,
            "title": "Baja Bay",
            "body_md": "Sea of Cortez anchorage.",
            "observed_at": BASE_TS + 10,
        },
        kp,
        now_ts=BASE_TS + 10,
    )
    pnw_shard = geohash4(48.5, -123.0)
    baja_shard = geohash4(24.1, -110.3)
    assert pnw_shard != baja_shard

    # Export only PNW shard over gzipped sneakernet bundle
    gz_blob = hub.export_delta_gzip_bytes(boat.vv, geohashes={pnw_shard})
    res = boat.import_delta_gzip_bytes(gz_blob, local_now_ts=BASE_TS + 20)
    assert res["accepted"] == 1
    assert ev_pnw["event_id"] in boat.events_by_id
    assert ev_baja["event_id"] not in boat.events_by_id

    # Re-importing the same delta yields duplicates=1, accepted=0
    res_dup = boat.import_delta_gzip_bytes(gz_blob, local_now_ts=BASE_TS + 25)
    assert res_dup["accepted"] == 0
    assert res_dup["duplicates"] == 1

    # VV check
    vv_full = VersionVector.from_dict(hub.vv.to_dict())
    assert vv_full.dominates(boat.vv)


def test_fn_v07_shallow_snapshot_compaction_and_pre_cutoff_rebase_guard():
    """FN-V07: Shallow snapshot detects OUTDATED_SNAPSHOT_BASE and rebases pre-cutoff offline ops with zero loss."""
    kp_hub, kp_boat = Ed25519Keypair.generate(), Ed25519Keypair.generate()
    hub = GeoShardedReplica("hub")
    boat = GeoShardedReplica("boat-offline")

    init = hub.append_local_event(
        {
            "id": "anch-init",
            "poi_id": "anch-1",
            "record_type": "poi",
            "domain": "marine",
            "category": "anchorage",
            "lat": 48.5,
            "lon": -123.0,
            "title": "Shelter Cove",
            "body_md": "Calm cove.",
            "observed_at": BASE_TS,
            "attributes": {"mooring_buoys": 2, "dinghy_dock": False},
        },
        kp_hub,
        now_ts=BASE_TS,
    )
    # Boat leaves with only initial state and stays offline for 120 days
    boat.ingest_event(init, local_now_ts=BASE_TS)

    # Hub receives post-cutoff event and compacts at day 60
    cutoff = BASE_TS + 60 * DAY_S
    hub.append_local_event(
        {
            "id": "hub-post-cutoff",
            "poi_id": "anch-1",
            "record_type": "field_edit",
            "domain": "marine",
            "category": "anchorage",
            "lat": 48.5,
            "lon": -123.0,
            "title": "Buoy update",
            "body_md": "Added 3rd buoy.",
            "observed_at": BASE_TS + 80 * DAY_S,
            "field_patch": {"mooring_buoys": 3},
        },
        kp_hub,
        now_ts=BASE_TS + 90 * DAY_S,
    )
    snap = hub.export_shallow_snapshot(cutoff_ts=cutoff)
    assert len(snap["retained_events"]) == 1

    # Boat created a pre-cutoff pending edit at day 40 while offline
    pending_op = boat.append_local_event(
        {
            "id": "boat-pre-cutoff",
            "poi_id": "anch-1",
            "record_type": "field_edit",
            "domain": "marine",
            "category": "anchorage",
            "lat": 48.5,
            "lon": -123.0,
            "title": "Dinghy dock built",
            "body_md": "New seasonal dinghy float installed.",
            "observed_at": BASE_TS + 40 * DAY_S,
            "field_patch": {"dinghy_dock": True},
        },
        kp_boat,
        now_ts=BASE_TS + 40 * DAY_S,
    )

    assert detect_outdated_snapshot_base(snap, [pending_op]) is True
    # Importing raw pre-cutoff delta into compacted replica raises warning flag
    compacted = GeoShardedReplica.from_shallow_snapshot("hub-compact", snap, local_now_ts=BASE_TS + 120 * DAY_S)
    warn_res = compacted.import_delta({"events": [pending_op]}, local_now_ts=BASE_TS + 120 * DAY_S)
    assert warn_res["outdated_snapshot_base"] is True
    assert warn_res["warning"] == "OUTDATED_SNAPSHOT_BASE"

    # Rebase helper cleanly merges pending pre-cutoff outbox onto shallow snapshot with zero lost edits
    rebased = rebase_outbox(snap, [pending_op], local_now_ts=BASE_TS + 120 * DAY_S)
    assert rebased["outdated_snapshot_base"] is True
    assert rebased["status"] == "OUTDATED_SNAPSHOT_BASE_REBASED"
    assert rebased["rebased_count"] == 1
    assert rebased["lost_count"] == 0
    mat = rebased["replica"].materialize_poi("anch-1", now_ts=BASE_TS + 120 * DAY_S, include_unverified=True)
    assert mat["fields"]["mooring_buoys"] == 3
    assert mat["fields"]["dinghy_dock"] is True


def test_fn_v08_recency_weighted_consensus_and_closure_quorum():
    """FN-V08: Sector roses & holding use exponential recency decay; `closed` requires K distinct reporters or official."""
    kp_old, kp_new, kp_c, kp_off = (Ed25519Keypair.generate() for _ in range(4))
    wot = {kp_old.public_key_hex: 1.0, kp_new.public_key_hex: 1.0, kp_c.public_key_hex: 1.0}
    rep = GeoShardedReplica("consensus-node")
    now_ts = BASE_TS + 400 * DAY_S

    # Old review (400 days old) says N protection=0.2, holding=poor
    rep.append_local_event(
        {
            "id": "rev-old",
            "poi_id": "cove-x",
            "record_type": "review",
            "domain": "marine",
            "category": "anchorage",
            "lat": 48.5,
            "lon": -123.0,
            "title": "Old report",
            "body_md": "Dragged anchor in north blow.",
            "observed_at": BASE_TS,
            "attributes": ReviewAttributes(
                rating=2,
                holding_observed="poor",
                wind_rose_observed=_make_rose_8(0.5, N=0.2),
            ).to_dict(),
        },
        kp_old,
        now_ts=BASE_TS,
    )
    # Recent review (today) says N protection=0.9, holding=excellent
    rep.append_local_event(
        {
            "id": "rev-new",
            "poi_id": "cove-x",
            "record_type": "review",
            "domain": "marine",
            "category": "anchorage",
            "lat": 48.5,
            "lon": -123.0,
            "title": "Fresh report",
            "body_md": "New mud patch holds rock solid.",
            "observed_at": now_ts,
            "attributes": ReviewAttributes(
                rating=5,
                holding_observed="excellent",
                wind_rose_observed=_make_rose_8(0.5, N=0.9),
            ).to_dict(),
        },
        kp_new,
        now_ts=now_ts,
    )
    # Only 2 community reporters claim closed (below quorum K=3)
    for idx, kp in enumerate((kp_old, kp_new)):
        rep.append_local_event(
            {
                "id": f"close-{idx}",
                "poi_id": "cove-x",
                "record_type": "field_edit",
                "domain": "marine",
                "category": "anchorage",
                "lat": 48.5,
                "lon": -123.0,
                "title": "Closed?",
                "body_md": "Looks closed.",
                "observed_at": now_ts - 10,
                "field_patch": {"closed": True},
            },
            kp,
            now_ts=now_ts,
        )

    mat = rep.materialize_poi("cove-x", now_ts=now_ts, wot_scores=wot, closed_quorum_k=3)
    # 730 d rose half-life pulls 400-day-old vs fresh N protection above midpoint 0.55 toward 0.9 (~0.6157)
    assert mat["wind_rose_consensus"]["sectors"]["N"] > 0.60
    # 365 d holding half-life decays faster than 730 d rose
    assert mat["holding_consensus"]["score"] > 0.70
    assert mat["closed"] is False  # only 2 < 3

    # 3rd independent WoT reporter triggers quorum closure
    rep.append_local_event(
        {
            "id": "close-2",
            "poi_id": "cove-x",
            "record_type": "field_edit",
            "domain": "marine",
            "category": "anchorage",
            "lat": 48.5,
            "lon": -123.0,
            "title": "Confirmed closed",
            "body_md": "Gate locked.",
            "observed_at": now_ts,
            "field_patch": {"closed": True},
        },
        kp_c,
        now_ts=now_ts,
    )
    mat_closed = rep.materialize_poi("cove-x", now_ts=now_ts, wot_scores=wot, closed_quorum_k=3)
    assert mat_closed["closed"] is True

    # Official reopen overrides community closure
    rep.append_local_event(
        {
            "id": "reopen-off",
            "poi_id": "cove-x",
            "record_type": "field_edit",
            "domain": "marine",
            "category": "anchorage",
            "lat": 48.5,
            "lon": -123.0,
            "title": "Official reopen",
            "body_md": "Anchorage reopened.",
            "observed_at": now_ts + 5,
            "trust_tier": "official",
            "field_patch": {"closed": False},
        },
        kp_off,
        now_ts=now_ts + 5,
    )
    assert rep.materialize_poi("cove-x", now_ts=now_ts + 5, wot_scores=wot)["closed"] is False
    # True half-life verification: at age == half_life, score is exactly 0.5 * fresh score
    assert abs(ranking_score(age_days=30, half_life_days=30, weighted_helpful_votes=0) - 0.5) < 1e-6
    assert ranking_score(age_days=1, half_life_days=30, weighted_helpful_votes=5) > ranking_score(
        age_days=90, half_life_days=30, weighted_helpful_votes=0
    )


# ---------------------------------------------------------------------------
# FN-V09..FN-V15: Ed25519 RFC 8032, Skew/Replay, NIP-32, Rate Limit/8KiB,
#                 XSS Sanitizer, License Isolation/PII, viewer/dist/ Budget
# ---------------------------------------------------------------------------


def test_fn_v09_ed25519_rfc8032_test_vector_1_and_tamper_rejection():
    """FN-V09: Pure-Python Ed25519 matches official RFC 8032 Test Vector 1 and rejects any tampered event."""
    seed = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
    expected_pk = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
    expected_sig = bytes.fromhex(
        "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
        "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
    )
    assert ed25519_public_key_from_seed(seed) == expected_pk
    sig = ed25519_sign(seed, b"")
    assert sig == expected_sig
    assert ed25519_verify(expected_pk, b"", sig) is True
    assert ed25519_verify(expected_pk, b"x", sig) is False

    # Signed FieldNote event envelope verification + tamper detection
    kp = Ed25519Keypair.from_seed(seed)
    ev = sign_event(
        {
            "schema": SCHEMA_V2,
            "id": "ev-sig-1",
            "poi_id": "p1",
            "record_type": "review",
            "domain": "marine",
            "category": "anchorage",
            "lat": 48.5,
            "lon": -123.0,
            "title": "Good shelter",
            "body_md": "Calm overnight.",
            "observed_at": BASE_TS,
        },
        kp,
    )
    assert verify_event(ev) == (True, "ok")

    tampered_body = dict(ev, body_md="Evil tampered body.")
    ok, reason = verify_event(tampered_body)
    assert ok is False and reason == "event_id_mismatch"

    tampered_sig = dict(ev, signature=("00" if ev["signature"][:2] != "00" else "ff") + ev["signature"][2:])
    ok2, reason2 = verify_event(tampered_sig)
    assert ok2 is False and reason2 == "invalid_signature"


def test_fn_v10_future_clock_skew_clamp_and_replay_guard():
    """FN-V10: Events > 24h in future are clamped & flagged `clock_skewed`; replays are rejected."""
    clamped, skewed = clamp_observed_at(BASE_TS + MAX_FUTURE_SKEW_SECONDS + 3600, BASE_TS)
    assert skewed is True
    assert clamped == BASE_TS

    clamped_ok, skewed_ok = clamp_observed_at(BASE_TS + 3600, BASE_TS)
    assert skewed_ok is False
    assert clamped_ok == BASE_TS + 3600

    # End-to-end replica ingest + replay check
    rep = GeoShardedReplica("clock-guard")
    kp = Ed25519Keypair.generate()
    ev_future = sign_event(
        {
            "id": "future-1",
            "poi_id": "p1",
            "record_type": "review",
            "domain": "marine",
            "category": "anchorage",
            "lat": 48.5,
            "lon": -123.0,
            "title": "Time traveler",
            "body_md": "Report from next month.",
            "observed_at": BASE_TS + 30 * DAY_S,
        },
        kp,
    )
    ok, reason = rep.ingest_event(ev_future, local_now_ts=BASE_TS)
    assert ok is True and reason == "clock_skewed"
    assert rep.events_by_id[ev_future["event_id"]]["clock_skewed"] is True
    assert rep.events_by_id[ev_future["event_id"]]["observed_at_clamped"] == BASE_TS

    ok_replay, reason_replay = rep.ingest_event(ev_future, local_now_ts=BASE_TS)
    assert ok_replay is False and reason_replay == "duplicate_event"

    rg = ReplayGuard(max_entries=2)
    assert rg.record("a") is True
    assert rg.record("b") is True
    assert rg.record("c") is True
    assert rg.seen("a") is False  # evicted


def test_fn_v11_nip32_mod_labels_and_wot_trust_tier_isolation():
    """FN-V11: Default view quarantines unverified peers; subscribed NIP-32 curator labels hide spam."""
    kp_spam, kp_anon, kp_cur, kp_untrusted_mod = (Ed25519Keypair.generate() for _ in range(4))
    rep = GeoShardedReplica("mod-node")

    spam_ev = rep.append_local_event(
        {
            "id": "rev-spam",
            "poi_id": "p1",
            "record_type": "review",
            "domain": "marine",
            "category": "anchorage",
            "lat": 48.5,
            "lon": -123.0,
            "title": "Buy cheap fenders",
            "body_md": "Spam review.",
            "observed_at": BASE_TS,
            "trust_tier": "community",
        },
        kp_spam,
        now_ts=BASE_TS,
    )
    rep.append_local_event(
        {
            "id": "rev-anon",
            "poi_id": "p1",
            "record_type": "review",
            "domain": "marine",
            "category": "anchorage",
            "lat": 48.5,
            "lon": -123.0,
            "title": "Anon note",
            "body_md": "Unverified peer.",
            "observed_at": BASE_TS + 10,
            "trust_tier": "community",
        },
        kp_anon,
        now_ts=BASE_TS + 10,
    )
    # Untrusted mod tries to label spam — must be ignored when not subscribed!
    label_untrusted = ModLabel(target_event_id=spam_ev["event_id"], label="spam", reason="test")
    label_untrusted.validate()
    rep.append_local_event(
        {
            "id": "mod-untrusted",
            "poi_id": "p1",
            "record_type": "mod_label",
            "domain": "marine",
            "category": "moderation",
            "lat": 48.5,
            "lon": -123.0,
            "title": "label",
            "body_md": "",
            "observed_at": BASE_TS + 20,
            "target_event_id": spam_ev["event_id"],
            "attributes": label_untrusted.to_dict(),
        },
        kp_untrusted_mod,
        now_ts=BASE_TS + 20,
    )

    wot = {kp_spam.public_key_hex: 0.5}
    mat_default = rep.materialize_poi(
        "p1",
        now_ts=BASE_TS + 30,
        trusted_curators={kp_cur.public_key_hex},
        wot_scores=wot,
        include_unverified=False,
    )
    assert mat_default["quarantined_count"] == 1  # kp_anon quarantined
    assert len(mat_default["reviews"]) == 1  # kp_spam visible until trusted curator labels it

    # Now subscribed curator emits NIP-32 spam label
    rep.append_local_event(
        {
            "id": "mod-cur",
            "poi_id": "p1",
            "record_type": "mod_label",
            "domain": "marine",
            "category": "moderation",
            "lat": 48.5,
            "lon": -123.0,
            "title": "label",
            "body_md": "",
            "observed_at": BASE_TS + 35,
            "target_event_id": spam_ev["event_id"],
            "attributes": ModLabel(target_event_id=spam_ev["event_id"], label="spam", reason="commercial").to_dict(),
        },
        kp_cur,
        now_ts=BASE_TS + 35,
    )
    mat_mod = rep.materialize_poi(
        "p1",
        now_ts=BASE_TS + 40,
        trusted_curators={kp_cur.public_key_hex},
        wot_scores=wot,
        include_unverified=False,
    )
    assert len(mat_mod["reviews"]) == 0
    assert mat_mod["moderated_hidden_count"] == 1


def test_fn_v12_anti_sybil_rate_limits_and_8kib_payload_cap():
    """FN-V12: Enforces per-(author, geohash4) rate limits and 8 KiB event payload cap."""
    rl = RateLimiter(max_per_author_geohash=3, max_per_author_global=5, window_seconds=3600.0)
    author = "a" * 64
    assert rl.allow(author, "c28x", now_ts=BASE_TS) == (True, "ok")
    assert rl.allow(author, "c28x", now_ts=BASE_TS + 1) == (True, "ok")
    assert rl.allow(author, "c28x", now_ts=BASE_TS + 2) == (True, "ok")
    assert rl.allow(author, "c28x", now_ts=BASE_TS + 3) == (False, "rate_limited_author_geohash")
    # Different geohash still allowed until global cap
    assert rl.allow(author, "c29a", now_ts=BASE_TS + 4) == (True, "ok")
    assert rl.allow(author, "c29b", now_ts=BASE_TS + 5) == (True, "ok")
    assert rl.allow(author, "c29c", now_ts=BASE_TS + 6) == (False, "rate_limited_author_global")

    oversized = {"id": "big", "body_md": "x" * (MAX_EVENT_PAYLOAD_BYTES + 100)}
    with pytest.raises(ValueError, match="event_payload_too_large"):
        check_event_payload_size(oversized)


def test_fn_v13_strict_xss_markdown_csp_sanitizer():
    """FN-V13: Blocks `<script>`, raw HTML, `javascript:`, event handlers, CSS escapes, and remote `<img>`."""
    payloads = [
        "<script>alert(1)</script>Hello",
        "<img src=x onerror=alert(1)>",
        "Click [me](javascript:alert(1))",
        "![remote](https://evil.example/track.png)",
        "![proto](//evil.example/x.png)",
        "style=@import url(https://evil.example/a.css)",
        "background: expression(alert(1))",
        "data:text/html,<script>alert(1)</script>",
    ]
    for p in payloads:
        safe, findings = validate_safe_markdown(p)
        assert safe is False and findings
        cleaned = sanitize_markdown(p)
        assert validate_safe_markdown(cleaned)[0] is True

    ok_md, _ = validate_safe_markdown("Protected from **NW swell**. Anchor in `6 m` sand.")
    assert ok_md is True


def test_fn_v14_license_isolation_zero_scraping_and_personal_tracks_exclusion():
    """FN-V14: Blocks proprietary/NC redistribution, isolates ODbL/CC-BY-SA, strips PII, rejects personal_tracks*."""
    blocked_sources = [
        "ActiveCaptain",
        "NoForeignLand",
        "Navily",
        "Waterway Guide",
        "Squidd.io",
        "iOverlander",
        "Park4Night",
        "Freecampsites",
        "Campendium",
        "The Dyrt",
        "Trailforks",
        "AllTrails",
        "OnX",
        "Gaia GPS",
        "Global Fishing Watch",
    ]
    for src in blocked_sources:
        ok, reason = check_redistribution_allowed(src, "CC0-1.0", trust_tier="community")
        assert ok is False, f"{src} must be blocked from redistribution"
        assert reason == "excluded_source_redistribution"
        # Personal BYO local import allowed only at trust_tier="personal"
        ok_byo, byo_reason = check_redistribution_allowed(src, "CC-BY-NC-4.0", trust_tier="personal")
        assert ok_byo is True and byo_reason == "local_only_personal_byo"

    # Horizontal Layers: cannot mix ODbL-1.0 and CC-BY-SA-4.0 in the same pack
    ok_mix, errs = validate_pack_license_isolation(
        "ODbL-1.0",
        [
            {"source_feed_id": "osm", "license": "ODbL-1.0", "trust_tier": "curated"},
            {"source_feed_id": "wikivoyage", "license": "CC-BY-SA-4.0", "trust_tier": "curated"},
        ],
    )
    assert ok_mix is False
    assert any("horizontal_layer_violation" in e for e in errs)

    # PII stripping
    stripped = strip_private_metadata(
        {
            "title": "Camp",
            "device_id": "dev-999",
            "callsign": "W7TEST",
            "mmsi": "366000000",
            "home_start_ts": 123456,
            "endpoint_id": "ep-private",
            "attributes": {"surface": "gravel", "camera_serial": "SN-42"},
        }
    )
    for forbidden in ("device_id", "callsign", "mmsi", "home_start_ts", "endpoint_id"):
        assert forbidden not in stripped
    assert "camera_serial" not in stripped["attributes"]
    assert stripped["attributes"]["surface"] == "gravel"

    # personal_tracks* rejection
    with pytest.raises(ValueError, match="personal_tracks_forbidden"):
        reject_personal_tracks({"layer": "personal_tracks_gps"})
    with pytest.raises(ValueError, match="personal_tracks_forbidden"):
        reject_personal_tracks("packs/personal_tracks_2026.zim")


def test_fn_v15_immutable_base_maps_and_viewer_dist_budget_zero_crdt_wasm():
    """FN-V15: Real `viewer/dist/` stays < 1.5 MiB with zero CRDT WASM assets."""
    report = check_viewer_dist_budget(VIEWER_DIST_DIR, budget_bytes=VIEWER_DIST_BUDGET_BYTES)
    assert report["within_budget"] is True
    assert report["total_bytes"] < VIEWER_DIST_BUDGET_BYTES
    assert report["zero_crdt_wasm"] is True
    assert report["wasm_files"] == []
    assert report["crdt_files"] == []


# ---------------------------------------------------------------------------
# FN-V16..FN-V19: Zero-GCS/R2 Media Pipeline & On-the-Fly Resizer
# ---------------------------------------------------------------------------


def test_fn_v16_client_side_exif_gps_strip_orientation_and_thumbhash():
    """FN-V16: Bakes EXIF orientation=6 into pixels, strips GPS/serial metadata, emits <=48 B ThumbHash."""
    raw = _make_test_image_bytes((400, 200), fmt="JPEG", orientation=6, with_gps=True)
    # Confirm raw input truly contains GPS IFD & Orientation before stripping
    with Image.open(io.BytesIO(raw)) as before:
        assert before.getexif().get(0x0112) == 6
        assert before.getexif().get_ifd(0x8825)

    clean = strip_metadata_and_orient(raw, claimed_ext=".jpg")
    # Orientation 6 rotates 400x200 landscape into 200x400 portrait!
    assert clean.size == (200, 400)
    buf = io.BytesIO()
    clean.save(buf, format="WEBP", quality=75)
    with Image.open(io.BytesIO(buf.getvalue())) as after:
        assert len(after.getexif()) == 0
        assert not after.info.get("exif")

    token = compute_thumbhash_token(clean)
    assert 1 <= len(token.encode("utf-8")) <= 48
    # Deterministic
    assert token == compute_thumbhash_token(clean)


def test_fn_v17_blake3_blobstore_p2p_renditions_bao_groups_and_mobile_lru(tmp_path: Path):
    """FN-V17: BLAKE3 content-addressed store generates P2P w320/w1024 WebP & evicts w1600->w1024->w320."""
    store = BlobStore(tmp_path / "blobs")
    raw_a = _make_test_image_bytes((1800, 1200), fmt="JPEG")
    ref_a = store.ingest_photo(raw_a, claimed_ext=".jpg", pinned=False, include_w1600=True, now_ts=BASE_TS)

    assert len(ref_a["thumb_hash"].encode("utf-8")) <= 48
    assert set(ref_a["renditions"].keys()) == {"w320", "w1024", "w1600"}
    assert ref_a["details"]["w320"]["bao_chunk_groups"] >= 1
    assert BAO_CHUNK_GROUP_BYTES == 16 * 1024

    # Validate MediaRef schema embedding
    media_ref = MediaRef(
        thumb_hash=ref_a["thumb_hash"],
        renditions=ref_a["renditions"],
        aspect_ratio=ref_a["aspect_ratio"],
        mime=ref_a["mime"],
        byte_len=ref_a["byte_len"],
    )
    media_ref.validate()

    # Add a pinned POI photo that must survive eviction
    raw_pin = _make_test_image_bytes((1200, 800), fmt="PNG")
    ref_pin = store.ingest_photo(raw_pin, claimed_ext=".png", pinned=True, now_ts=BASE_TS - 100)

    target_cap = store.meta[ref_a["renditions"]["w320"]]["byte_len"] + store.meta[ref_pin["renditions"]["w320"]]["byte_len"] + store.meta[ref_pin["renditions"]["w1024"]]["byte_len"]
    evicted = store.evict_mobile_lru(target_cap)

    assert ref_a["renditions"]["w1600"] in evicted
    assert ref_a["renditions"]["w1024"] in evicted
    assert store.exists(ref_a["renditions"]["w320"]) is True  # w320 retained last
    assert store.exists(ref_pin["renditions"]["w320"]) is True  # pinned preserved
    assert store.exists(ref_pin["renditions"]["w1024"]) is True


def test_fn_v18_zero_cloud_api_media_http_contract_etag_304_hmac_lru(tmp_path: Path):
    """FN-V18: /api/media/{blake3} enforces allowlists, no-upscale, q buckets, ETag/304, HMAC, and LRU."""
    store = BlobStore(tmp_path / "blobs")
    raw = _make_test_image_bytes((800, 600), fmt="JPEG")
    ref = store.ingest_photo(raw, claimed_ext=".jpg")
    digest = ref["primary_blake3"]

    resizer = MediaResizer(store, tmp_path / "cache", cache_max_bytes=200_000)
    assert ALLOWED_WIDTHS == (160, 320, 640, 1024, 1600)
    assert ALLOWED_FORMATS == ("webp", "jpeg", "orig")
    assert bucket_quality(73) == 75
    assert bucket_quality(62) == 65
    assert bucket_quality(84) == 82

    # Direct pre-gen P2P rendition hit
    r_rend = resizer.handle_request(f"/api/media/{digest}", {"w": 320, "fmt": "webp", "q": 75})
    assert r_rend.status == 200
    assert r_rend.headers["X-Media-Cache"] == "RENDITION"
    assert r_rend.headers["Content-Type"] == "image/webp"
    assert r_rend.headers["Cache-Control"] == "public, max-age=31536000, immutable"
    assert r_rend.headers["X-Content-Type-Options"] == "nosniff"

    # Derivative MISS then HIT + If-None-Match 304 (and no upscale on w=1600 for 800px src!)
    r_miss = resizer.handle_request(f"/api/media/{digest}", {"w": 1600, "fmt": "jpeg", "q": 81})
    assert r_miss.status == 200
    assert r_miss.headers["X-Media-Cache"] == "MISS"
    assert f"-w800-jpeg-q82" in r_miss.headers["ETag"]
    with Image.open(io.BytesIO(r_miss.body)) as out_img:
        assert out_img.width <= 800  # never upscaled

    r_hit = resizer.handle_request(f"/api/media/{digest}", {"w": 1600, "fmt": "jpeg", "q": 83})
    assert r_hit.status == 200
    assert r_hit.headers["X-Media-Cache"] == "HIT"

    r_304 = resizer.handle_request(
        f"/api/media/{digest}",
        {"w": 1600, "fmt": "jpeg", "q": 82},
        headers={"If-None-Match": r_hit.headers["ETag"]},
    )
    assert r_304.status == 304
    assert r_304.body == b""

    # Allowlist rejections
    assert resizer.handle_request(f"/api/media/{digest}", {"w": 555}).status == 400
    assert resizer.handle_request(f"/api/media/{digest}", {"fmt": "svg"}).status == 400
    assert resizer.handle_request(f"/api/media/{digest}", {"q": 99}).status == 400
    assert resizer.handle_request(f"/api/media/{'f' * 64}", {"w": 320}).status == 404

    # HMAC signing mode
    key = b"super-secret-hub-key-bytes"
    salt = b"salt-1"
    gated = MediaResizer(store, tmp_path / "cache_gated", signing_key=key, signing_salt=salt)
    assert gated.handle_request(f"/api/media/{digest}", {"w": 320}).status == 403
    assert gated.handle_request(f"/api/media/{digest}", {"w": 320, "sig": "bad"}).status == 403
    params = {"w": 320, "fmt": "webp", "q": 75}
    params["sig"] = sign_media_url(digest, params, key=key, salt=salt)
    r_ok = gated.handle_request(f"/api/media/{digest}", params)
    assert r_ok.status == 200
    assert r_ok.headers["Cache-Control"].startswith("private,")

    # Bounded disk LRU cache eviction triggers when exceeding 90% high-watermark
    tiny_resizer = MediaResizer(store, tmp_path / "cache_tiny", cache_max_bytes=max(1024, int(len(r_miss.body) * 1.1)))
    assert tiny_resizer.handle_request(f"/api/media/{digest}", {"w": 1600, "fmt": "jpeg", "q": 82}).status == 200
    assert tiny_resizer.handle_request(f"/api/media/{digest}", {"w": 640, "fmt": "jpeg", "q": 82}).status == 200
    assert tiny_resizer.cache_total_bytes() <= tiny_resizer.cache_max_bytes


def test_fn_v19_media_security_magic_sniff_pixel_bomb_no_svg_ssrf_traversal(tmp_path: Path):
    """FN-V19: Rejects SVG/HTML/XML/PDF, ext mismatch, pixel bombs, SSRF URLs, and path traversal."""
    for bad in (b"<svg xmlns='http://www.w3.org/2000/svg'/>", b"<!doctype html><html>", b"<?xml version='1.0'?>", b"%PDF-1.7"):
        with pytest.raises(ValueError):
            sniff_mime(bad)

    png_bytes = _make_test_image_bytes((64, 64), fmt="PNG")
    assert sniff_mime(png_bytes, claimed_ext=".png") == "image/png"
    with pytest.raises(ValueError, match="mime_extension_mismatch"):
        sniff_mime(png_bytes, claimed_ext=".jpg")

    # Pixel-bomb header-only rejection (7000x7000 = 49 MP > 24 MP and > 6000 dim)
    bomb = _make_png_header_bomb(7000, 7000)
    with pytest.raises(ValueError, match="pixel_bomb"):
        check_pixel_bomb(bomb)

    # Path traversal & SSRF rejection
    store = BlobStore(tmp_path / "blobs")
    resizer = MediaResizer(store, tmp_path / "cache")
    for evil_path in (
        "/api/media/../../etc/passwd",
        "/api/media/https://evil.example/img.jpg",
        "/api/media/..%2fsecret",
        "/api/media/not-a-blake3-hash",
    ):
        assert resizer.handle_request(evil_path).status == 400


# ---------------------------------------------------------------------------
# FN-V20: MarineZIM 11-Layer / Companion / MCP Overlay Compatibility Contract
# ---------------------------------------------------------------------------


def test_fn_v20_marinezim_11_layer_overlay_contract_and_offline_passage_drill():
    """FN-V20: Marine FieldNotes project onto immutable MarineZIM S-101 layers with datum + Non-SOLAS notices."""
    assert len(MARINEZIM_CANONICAL_LAYERS) == 11
    kp_a, kp_b = Ed25519Keypair.generate(), Ed25519Keypair.generate()
    boat_a = GeoShardedReplica("sv-albatross")
    boat_b = GeoShardedReplica("sv-zephyr")

    # Boat A logs anchorage, bridge clearance hazard, and shoaling hazard during passage
    anch = boat_a.append_local_event(
        {
            "id": "mz-anch-1",
            "poi_id": "sucia-echo",
            "record_type": "poi",
            "domain": "marine",
            "category": "anchorage",
            "lat": 48.756,
            "lon": -122.905,
            "title": "Echo Bay Anchorage",
            "body_md": "Good mud holding, watch log booms.",
            "observed_at": BASE_TS,
            "attributes": AnchorageAttributes(
                wind_rose=_make_rose_8(0.8, E=0.3),
                swell_rose=_make_rose_8(0.85, E=0.35),
                holding="good",
                bottom_type="mud",
                min_depth_m=3.5,
                max_depth_m=8.0,
                depth_datum="MLLW",
                swing_room_m=90.0,
                dinghy_dock=True,
            ).to_dict(),
        },
        kp_a,
        now_ts=BASE_TS,
    )
    bridge_hz = boat_a.append_local_event(
        {
            "id": "mz-bridge-1",
            "poi_id": "deception-pass-bridge",
            "record_type": "hazard",
            "domain": "marine",
            "category": "bridge_clearance_restriction",
            "lat": 48.409,
            "lon": -122.644,
            "title": "Maintenance scaffold under bridge",
            "body_md": "Reduces vertical clearance by ~2.0 m.",
            "observed_at": BASE_TS + 120,
            "ttl_seconds": 14 * int(DAY_S),
            "notice": NON_SOLAS_NOTICE,
            "attributes": HazardAttributes(
                hazard_type="overhead_scaffold",
                severity="warning",
                clearance_m=52.0,
                datum="MHW",
            ).to_dict(),
        },
        kp_a,
        now_ts=BASE_TS + 120,
    )
    shoal_hz = boat_a.append_local_event(
        {
            "id": "mz-shoal-1",
            "poi_id": "channel-shoal-7",
            "record_type": "hazard",
            "domain": "marine",
            "category": "shoaling",
            "lat": 48.45,
            "lon": -122.71,
            "title": "New shoal south of buoy",
            "body_md": "Sounded 1.8 m at MLLW.",
            "observed_at": BASE_TS + 240,
            "ttl_seconds": 30 * int(DAY_S),
            "notice": NON_SOLAS_NOTICE,
            "attributes": HazardAttributes(
                hazard_type="shoaling",
                severity="danger",
                datum="MLLW",
            ).to_dict(),
        },
        kp_a,
        now_ts=BASE_TS + 240,
    )

    # Boat-to-boat offline sneakernet sync at anchorage
    sync_res = boat_a.sync_pair(boat_b, local_now_ts=BASE_TS + 300)
    assert sync_res["other_result"]["accepted"] == 3

    # Project synced FieldNotes onto MarineZIM non-mutating overlay contract
    ov_anch = map_to_marinezim_overlay(boat_b.events_by_id[anch["event_id"]])
    ov_bridge = map_to_marinezim_overlay(boat_b.events_by_id[bridge_hz["event_id"]])
    ov_shoal = map_to_marinezim_overlay(boat_b.events_by_id[shoal_hz["event_id"]])

    assert ov_anch["target_s101_layer"] == "anchorages_areas"
    assert ov_anch["verdat"] == "MLLW"
    assert ov_bridge["target_s101_layer"] == "bridges_overhead"
    assert ov_bridge["verdat"] == "MHW"
    assert ov_shoal["target_s101_layer"] == "hazards"
    assert ov_shoal["verdat"] == "MLLW"

    for ov in (ov_anch, ov_bridge, ov_shoal):
        assert ov["overlay_only"] is True
        assert ov["mutates_base_zim"] is False
        assert ov["target_s101_layer"] in MARINEZIM_CANONICAL_LAYERS
        assert ov["notice"] == NON_SOLAS_NOTICE
        assert ov["verdat"] in ov["datum_warning"]
