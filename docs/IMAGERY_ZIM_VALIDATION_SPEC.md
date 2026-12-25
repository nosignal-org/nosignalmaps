# ImageryZIM Validation Specification

Maps each requirement in `docs/IMAGERY_ZIM_SPEC.md` to deterministic offline unit gates (`IM-01`–`IM-11`) and the live GCP canary acceptance gate (`IM-12`).

| Gate | Requirement | Verification Method | Pass Criteria |
| :--- | :--- | :--- | :--- |
| **`IM-01`** | Zoom-tapered quality curve | `tests/test_imagery_zim_v2.py` | `quality_for_zoom(z, taper=True)` returns `80` (`z<=12`), `72` (`13<=z<=15`), `65` (`z>=16`); `taper=False` returns `base_quality`. |
| **`IM-02`** | Entropy / variance gating | `tests/test_imagery_zim_v2.py` | Uniform solid/near-flat tiles skipped at `z>=min_zoom` (`gated_tiles` incremented); textured tiles retained; `z<min_zoom` parent tiles always retained. |
| **`IM-03`** | Optional AVIF codec guard | `tests/test_imagery_zim_v2.py` | `--format avif` produces valid AVIF bytes when Pillow supports AVIF or raises an explicit `RuntimeError` without silent WebP fallback when unavailable. |
| **`IM-04`** | `.zim.idx` spatial byte-offset sidecar | `tests/test_imagery_zim_v2.py` | `build_imagery_zim(..., emit_idx=True)` emits `<name>.zim.idx` indexing `tiers["imagery"]` with raw file bytes matching `libzim.reader.Archive` byte-for-byte. |
| **`IM-05`** | `AdaptiveRateLimiter` & `HTTP 429` backoff | `tests/test_imagery_zim_v2.py` | Paces token acquisition at `max_rps`; halves `current_rps` on `429` honoring `Retry-After`; recovers additively after clean streak; retries `429`/`503` up to 5 times. |
| **`IM-06`** | Direct NAIP COG `z14–z15` reader | `tests/test_imagery_zim_v2.py` | `fetch_naip_cog_tiles` (mocked STAC + COG) slices `z14–z15` WebP tiles with tapering and entropy gating without calling ArcGIS tile endpoints. |
| **`IM-07`** | Data-only ZIM structure & metadata | `tests/test_imagery_zim_v2.py` | `map-config.json` includes `tileFormat`, `taperQuality`, `entropyGate`, `sourceMode`, `gatedTiles`, `rateLimitHits`; tiles stored uncompressed (`compress=False`). |
| **`IM-08`** | Viewer sibling discovery & size budget | `viewer/` build + `tests/test_branding_consistency.py` | `imagery_bridge.ts` checks `nosignal_imagery_*` before legacy `terrazim_imagery_*`; `viewer/dist/` stays `< 1,500,000` B. |
| **`IM-09`** | `skip_existing` preemption resume | `tests/test_imagery_zim_v2.py` | Re-running `fetch_imagery_tiles` over a partially populated directory skips existing non-empty tiles (`skipped_existing > 0`) without issuing redundant HTTP GETs. |
| **`IM-10`** | CLI flags & GCP fleet dry-run / guardrail | `tests/test_imagery_zim_v2.py` | CLI exposes all v2 flags; `gcp_imagery_fleet_build.sh` exits non-zero without `--dry-run` or `--confirm-billable`, and exits `0` emitting valid plan JSON with `--dry-run`. |
| **`IM-11`** | Public repository hygiene | `scripts/export_public_repo.sh` | Zero PII, homelab hostnames/IPs, or personal paths in exported public tree. |
| **`IM-12`** | Live 3-node GCP canary gate | `scripts/gcp_imagery_fleet_build.sh` (`us-nj,us-ma-ct-ri,us-md-de-dc`) | `3/3` `.zim` + `.zim.idx` pairs uploaded to `gdrive:TerraZIM/releases/2026-12-imagery/`, `0` surviving canary VMs, `0` fatal errors, acceptable `429` rate before scaling to `north-america`. |
