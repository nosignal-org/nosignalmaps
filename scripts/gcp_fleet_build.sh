#!/usr/bin/env bash
# ==============================================================================
# TerraZIM Multi-Region GCP Spot Fleet Orchestrator
#
# Plans and (only when explicitly authorized with --confirm-billable and without
# --dry-run) executes parallel 48-vCPU Spot builds across US GCP regions using
# c4d-standard-48-lssd (primary) with n4d-standard-48 fallback.
#
# STRICT COST GUARDRAIL:
#   Refuses to execute any `gcloud compute instances create` unless
#   --confirm-billable is explicitly passed alongside NO --dry-run.
#   In --dry-run mode, emits a crisp table + JSON plan and exits 0 with zero
#   cloud API calls.
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

PROJECT_ID="${GCP_PROJECT_ID:-$(gcloud config get-value project 2>/dev/null || echo 'your-gcp-project-id')}"
WAVE="pilot"
CUSTOM_REGIONS=""
SLOPE_THRESHOLD_DEG="0"
WORKERS="48"
DRY_RUN=0
CONFIRM_BILLABLE=0
MAX_RUN_DURATION="86400s"
MAX_PARALLEL="8"
CHECKPOINT_EVERY="15"
FORCE_REBUILD=0
RCLONE_REMOTE="gdrive:TerraZIM/releases"
RELEASE_MONTH="$(date -u +%Y-%m)"
VERSION_TAG=""
RCLONE_CONF_LOCAL="${HOME}/.config/rclone/rclone.conf"

usage() {
  cat <<EOF
Usage: $(basename "$0") [OPTIONS]

Options:
  --wave <pilot|west|east|conus|conus-states|us-all|canada|north-america>  Predefined region wave (default: ${WAVE})
  --regions <slug1,slug2,...>                  Explicit comma-separated region slugs
  --selective-lidar-slope-deg <deg>            1m LiDAR slope threshold in degrees (default: ${SLOPE_THRESHOLD_DEG})
  --workers <N>                                Worker processes per Spot VM (default: ${WORKERS})
  --max-parallel <N>                           Max concurrent Spot VMs across zones (default: ${MAX_PARALLEL})
  --project <id>                               GCP project ID (default: ${PROJECT_ID})
  --release-month <YYYY-MM>                    Output release folder (default: ${RELEASE_MONTH})
  --version-tag <YYYY-MM>                      Embed version tag in ZIM filename (nosignal_terrain_<slug>_<tag>.zim)
  --rclone-remote <remote>                     Remote artifact destination (default: ${RCLONE_REMOTE})
  --max-run-duration <dur>                     Spot VM max-run-duration (default: ${MAX_RUN_DURATION})
  --checkpoint-every <N>                       Flush checkpoint tarballs every N chunks (default: ${CHECKPOINT_EVERY})
  --force-rebuild                              Rebuild even if .zim + .zim.idx already exist on remote
  --dry-run                                    Print JSON/table build & cost plan; exit 0 with ZERO cloud calls
  --confirm-billable                           REQUIRED (without --dry-run) to allow creating billable GCP VMs
  -h, --help                                   Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --wave) WAVE="${2:?Missing value for --wave}"; shift 2 ;;
    --regions) CUSTOM_REGIONS="${2:?Missing value for --regions}"; shift 2 ;;
    --selective-lidar-slope-deg) SLOPE_THRESHOLD_DEG="${2:?Missing value for --selective-lidar-slope-deg}"; shift 2 ;;
    --workers) WORKERS="${2:?Missing value for --workers}"; shift 2 ;;
    --max-parallel) MAX_PARALLEL="${2:?Missing value for --max-parallel}"; shift 2 ;;
    --project) PROJECT_ID="${2:?Missing value for --project}"; shift 2 ;;
    --release-month) RELEASE_MONTH="${2:?Missing value for --release-month}"; shift 2 ;;
    --version-tag) VERSION_TAG="${2:?Missing value for --version-tag}"; RELEASE_MONTH="${VERSION_TAG}"; shift 2 ;;
    --rclone-remote) RCLONE_REMOTE="${2:?Missing value for --rclone-remote}"; shift 2 ;;
    --max-run-duration) MAX_RUN_DURATION="${2:?Missing value for --max-run-duration}"; shift 2 ;;
    --checkpoint-every) CHECKPOINT_EVERY="${2:?Missing value for --checkpoint-every}"; shift 2 ;;
    --force-rebuild) FORCE_REBUILD=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    --confirm-billable) CONFIRM_BILLABLE=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "ERROR: Unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

case "${WAVE}" in
  pilot|west|east|conus|conus-states|us-all|canada|north-america) ;;
  *) echo "ERROR: Invalid --wave '${WAVE}'. Expected one of: pilot, west, east, conus, conus-states, us-all, canada, north-america." >&2; exit 2 ;;
esac

# Strict cost guardrail: block any live launch unless --confirm-billable is set AND --dry-run is off.
if [[ "${DRY_RUN}" -eq 0 && "${CONFIRM_BILLABLE}" -ne 1 ]]; then
  echo "ERROR: Live GCP Spot VM launch is billable and blocked by default." >&2
  echo "       Pass --dry-run to print the fleet plan with zero cloud API calls," >&2
  echo "       or pass --confirm-billable (without --dry-run) to authorize gcloud compute instances create." >&2
  exit 2
fi

log()  { printf '[TERRA-FLEET %s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }
warn() { printf '[TERRA-FLEET %s] WARN: %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }

# Compute deterministic region plan & cost/size estimates locally in Python (ZERO cloud API calls)
PLAN_JSON="$(mktemp "${TMPDIR:-/tmp}/terrazim-fleet-plan.XXXXXX")"
trap 'rm -f "${PLAN_JSON}"' EXIT

python3 - "${REPO_ROOT}" "${PROJECT_ID}" "${WAVE}" "${CUSTOM_REGIONS}" "${SLOPE_THRESHOLD_DEG}" "${WORKERS}" "${MAX_RUN_DURATION}" "${MAX_PARALLEL}" "${PLAN_JSON}" <<'PY'
import json
import math
import sys
from pathlib import Path

repo_root = Path(sys.argv[1])
project_id = sys.argv[2]
wave = sys.argv[3]
custom_raw = [x.strip() for x in sys.argv[4].split(",") if x.strip()]
slope_deg = float(sys.argv[5])
workers = int(sys.argv[6])
max_run_duration = sys.argv[7]
max_parallel = int(sys.argv[8])
plan_path = Path(sys.argv[9])

sys.path.insert(0, str(repo_root))

# Built-in regional catalog (bbox = [west, south, east, north]).
# If terrazim.regions is available, merge its definitions on top.
BUILTIN_REGIONS = {
    # Pilot / National Forests & Mountain Corridors
    "us-ca-yosemite": {"title": "Yosemite Valley Pilot", "wave": "pilot", "bbox": [-119.65, 37.70, -119.50, 37.78], "lidar_fraction": 1.0, "machine": "c4d-standard-48-lssd"},
    "us-nc-pisgah": {"title": "Pisgah National Forest, NC", "wave": "pilot", "bbox": [-83.05, 35.10, -82.45, 35.55], "lidar_fraction": 1.0, "machine": "c4d-standard-48-lssd"},
    "us-co-front-range": {"title": "Colorado Front Range", "wave": "pilot", "bbox": [-105.75, 39.55, -105.15, 40.45], "lidar_fraction": 1.0, "machine": "c4d-standard-48-lssd"},
    "us-wa-olympic": {"title": "Olympic Peninsula, WA", "wave": "pilot", "bbox": [-124.25, 47.45, -123.05, 48.10], "lidar_fraction": 1.0, "machine": "c4d-standard-48-lssd"},
    "us-ut-wasatch": {"title": "Wasatch Range, UT", "wave": "pilot", "bbox": [-111.95, 40.35, -111.35, 40.95], "lidar_fraction": 1.0, "machine": "c4d-standard-48-lssd"},
    # West Wave
    "us-ca": {"title": "California", "wave": "west", "bbox": [-124.48, 32.53, -114.13, 42.01], "lidar_fraction": 0.35, "machine": "c4d-standard-48-lssd"},
    "us-co": {"title": "Colorado", "wave": "west", "bbox": [-109.06, 36.99, -102.04, 41.00], "lidar_fraction": 0.40, "machine": "c4d-standard-48-lssd"},
    "us-wa": {"title": "Washington", "wave": "west", "bbox": [-124.85, 45.54, -116.92, 49.00], "lidar_fraction": 0.38, "machine": "c4d-standard-48-lssd"},
    "us-or": {"title": "Oregon", "wave": "west", "bbox": [-124.70, 41.99, -116.46, 46.29], "lidar_fraction": 0.35, "machine": "c4d-standard-48-lssd"},
    "us-ut": {"title": "Utah", "wave": "west", "bbox": [-114.05, 36.99, -109.04, 42.00], "lidar_fraction": 0.30, "machine": "c4d-standard-48-lssd"},
    "us-mt": {"title": "Montana", "wave": "west", "bbox": [-116.05, 44.36, -104.04, 49.00], "lidar_fraction": 0.25, "machine": "n4d-standard-48"},
    "us-id": {"title": "Idaho", "wave": "west", "bbox": [-117.24, 41.99, -111.04, 49.00], "lidar_fraction": 0.32, "machine": "n4d-standard-48"},
    "us-wy": {"title": "Wyoming", "wave": "west", "bbox": [-111.06, 40.99, -104.05, 45.01], "lidar_fraction": 0.28, "machine": "n4d-standard-48"},
    "us-az": {"title": "Arizona", "wave": "west", "bbox": [-114.82, 31.33, -109.04, 37.00], "lidar_fraction": 0.25, "machine": "c4d-standard-48-lssd"},
    "us-nm": {"title": "New Mexico", "wave": "west", "bbox": [-109.05, 31.33, -103.00, 37.00], "lidar_fraction": 0.22, "machine": "c4d-standard-48-lssd"},
    "us-nv": {"title": "Nevada", "wave": "west", "bbox": [-120.01, 35.00, -114.04, 42.00], "lidar_fraction": 0.25, "machine": "n4d-standard-48"},
    # East Wave
    "us-nc": {"title": "North Carolina", "wave": "east", "bbox": [-84.32, 33.84, -75.46, 36.59], "lidar_fraction": 0.30, "machine": "c4d-standard-48-lssd"},
    "us-va": {"title": "Virginia", "wave": "east", "bbox": [-83.68, 36.54, -75.24, 39.47], "lidar_fraction": 0.28, "machine": "c4d-standard-48-lssd"},
    "us-wv": {"title": "West Virginia", "wave": "east", "bbox": [-82.64, 37.20, -77.72, 40.64], "lidar_fraction": 0.45, "machine": "c4d-standard-48-lssd"},
    "us-tn": {"title": "Tennessee", "wave": "east", "bbox": [-90.31, 34.98, -81.65, 36.68], "lidar_fraction": 0.25, "machine": "c4d-standard-48-lssd"},
    "us-ny": {"title": "New York", "wave": "east", "bbox": [-79.76, 40.50, -71.86, 45.02], "lidar_fraction": 0.25, "machine": "c4d-standard-48-lssd"},
    "us-pa": {"title": "Pennsylvania", "wave": "east", "bbox": [-80.52, 39.72, -74.69, 42.27], "lidar_fraction": 0.28, "machine": "c4d-standard-48-lssd"},
    "us-nh-vt-me": {"title": "Northern New England (VT/NH/ME)", "wave": "east", "bbox": [-73.44, 42.70, -66.95, 47.46], "lidar_fraction": 0.32, "machine": "c4d-standard-48-lssd"},
    "us-ga": {"title": "Georgia", "wave": "east", "bbox": [-85.61, 30.36, -80.84, 35.00], "lidar_fraction": 0.18, "machine": "c4d-standard-48-lssd"},
    # Central & Midwest State Wave
    "us-nd": {"title": "North Dakota", "wave": "central", "bbox": [-104.05, 45.93, -96.55, 49.00], "lidar_fraction": 0.08, "machine": "c4d-standard-48-lssd"},
    "us-sd": {"title": "South Dakota", "wave": "central", "bbox": [-104.06, 42.48, -96.44, 45.95], "lidar_fraction": 0.10, "machine": "c4d-standard-48-lssd"},
    "us-ne": {"title": "Nebraska", "wave": "central", "bbox": [-104.06, 40.00, -95.31, 43.01], "lidar_fraction": 0.06, "machine": "c4d-standard-48-lssd"},
    "us-ks": {"title": "Kansas", "wave": "central", "bbox": [-102.05, 36.99, -94.59, 40.01], "lidar_fraction": 0.06, "machine": "c4d-standard-48-lssd"},
    "us-mn": {"title": "Minnesota", "wave": "central", "bbox": [-97.24, 43.50, -89.49, 49.38], "lidar_fraction": 0.08, "machine": "c4d-standard-48-lssd"},
    "us-ia": {"title": "Iowa", "wave": "central", "bbox": [-96.64, 40.37, -90.14, 43.50], "lidar_fraction": 0.07, "machine": "c4d-standard-48-lssd"},
    "us-mo": {"title": "Missouri", "wave": "central", "bbox": [-95.77, 35.99, -89.10, 40.62], "lidar_fraction": 0.14, "machine": "c4d-standard-48-lssd"},
    "us-wi": {"title": "Wisconsin", "wave": "central", "bbox": [-92.89, 42.49, -86.80, 47.08], "lidar_fraction": 0.10, "machine": "c4d-standard-48-lssd"},
    "us-il": {"title": "Illinois", "wave": "central", "bbox": [-91.51, 36.97, -87.49, 42.51], "lidar_fraction": 0.06, "machine": "c4d-standard-48-lssd"},
    "us-in": {"title": "Indiana", "wave": "central", "bbox": [-88.10, 37.77, -84.78, 41.76], "lidar_fraction": 0.08, "machine": "c4d-standard-48-lssd"},
    "us-oh": {"title": "Ohio", "wave": "central", "bbox": [-84.82, 38.40, -80.52, 41.98], "lidar_fraction": 0.12, "machine": "c4d-standard-48-lssd"},
    "us-mi": {"title": "Michigan", "wave": "central", "bbox": [-90.42, 41.70, -82.41, 48.20], "lidar_fraction": 0.09, "machine": "c4d-standard-48-lssd"},
    # South & Gulf State Wave
    "us-tx-west": {"title": "West Texas & Panhandle", "wave": "south", "bbox": [-106.65, 28.90, -99.50, 36.50], "lidar_fraction": 0.10, "machine": "c4d-standard-48-lssd"},
    "us-tx-east": {"title": "East & Central Texas", "wave": "south", "bbox": [-99.55, 25.84, -93.51, 36.50], "lidar_fraction": 0.08, "machine": "c4d-standard-48-lssd"},
    "us-ok": {"title": "Oklahoma", "wave": "south", "bbox": [-103.00, 33.62, -94.43, 37.00], "lidar_fraction": 0.09, "machine": "c4d-standard-48-lssd"},
    "us-ar": {"title": "Arkansas", "wave": "south", "bbox": [-94.62, 33.00, -89.64, 36.50], "lidar_fraction": 0.16, "machine": "c4d-standard-48-lssd"},
    "us-la": {"title": "Louisiana", "wave": "south", "bbox": [-94.04, 28.93, -88.82, 33.02], "lidar_fraction": 0.04, "machine": "c4d-standard-48-lssd"},
    "us-ms": {"title": "Mississippi", "wave": "south", "bbox": [-91.66, 30.17, -88.10, 35.00], "lidar_fraction": 0.06, "machine": "c4d-standard-48-lssd"},
    "us-al": {"title": "Alabama", "wave": "south", "bbox": [-88.47, 30.19, -84.89, 35.01], "lidar_fraction": 0.12, "machine": "c4d-standard-48-lssd"},
    "us-fl": {"title": "Florida", "wave": "south", "bbox": [-87.63, 24.50, -80.03, 31.00], "lidar_fraction": 0.03, "machine": "c4d-standard-48-lssd"},
    "us-sc": {"title": "South Carolina", "wave": "south", "bbox": [-83.35, 32.03, -78.54, 35.22], "lidar_fraction": 0.10, "machine": "c4d-standard-48-lssd"},
    "us-ky": {"title": "Kentucky", "wave": "south", "bbox": [-89.57, 36.50, -81.96, 39.15], "lidar_fraction": 0.24, "machine": "c4d-standard-48-lssd"},
    # Mid-Atlantic & Southern New England State Wave
    "us-md-de-dc": {"title": "Maryland, Delaware & DC", "wave": "east", "bbox": [-79.49, 37.91, -75.05, 39.72], "lidar_fraction": 0.18, "machine": "c4d-standard-48-lssd"},
    "us-nj": {"title": "New Jersey", "wave": "east", "bbox": [-75.56, 38.93, -73.89, 41.36], "lidar_fraction": 0.14, "machine": "c4d-standard-48-lssd"},
    "us-ma-ct-ri": {"title": "Southern New England (MA/CT/RI)", "wave": "east", "bbox": [-73.73, 40.98, -69.93, 42.89], "lidar_fraction": 0.20, "machine": "c4d-standard-48-lssd"},
    # Hawaii & Alaska Wave
    "us-hi": {"title": "Hawaii", "wave": "ak-hi", "bbox": [-160.30, 18.85, -154.75, 22.30], "lidar_fraction": 0.28, "machine": "c4d-standard-48-lssd"},
    "us-ak-southcentral": {"title": "Alaska Southcentral & Denali", "wave": "ak-hi", "bbox": [-156.50, 57.50, -140.50, 64.50], "lidar_fraction": 0.25, "machine": "c4d-standard-48-lssd"},
    "us-ak-southeast": {"title": "Alaska Southeast & Inside Passage", "wave": "ak-hi", "bbox": [-140.60, 54.60, -129.95, 60.50], "lidar_fraction": 0.30, "machine": "c4d-standard-48-lssd"},
    "us-ak-interior-west": {"title": "Alaska Interior, Brooks Range & West", "wave": "ak-hi", "bbox": [-168.10, 58.00, -141.00, 71.40], "lidar_fraction": 0.14, "machine": "c4d-standard-48-lssd"},
    "us-ak-aleutians": {"title": "Alaska Peninsula & Aleutians", "wave": "ak-hi", "bbox": [-179.90, 51.20, -156.40, 57.60], "lidar_fraction": 0.12, "machine": "c4d-standard-48-lssd"},
    # Canada Regional Wave (v1 native z8-z13 Copernicus 30m; lidar_fraction=0.0 until NRCan HRDEM/ArcticDEM integration)
    "ca-bc": {"title": "British Columbia, Canada", "wave": "canada", "bbox": [-139.06, 48.30, -114.03, 60.00], "lidar_fraction": 0.0, "machine": "c4d-standard-48-lssd"},
    "ca-ab": {"title": "Alberta & Canadian Rockies", "wave": "canada", "bbox": [-120.00, 49.00, -110.00, 60.00], "lidar_fraction": 0.0, "machine": "c4d-standard-48-lssd"},
    "ca-sk-mb": {"title": "Saskatchewan & Manitoba", "wave": "canada", "bbox": [-110.00, 49.00, -89.00, 60.00], "lidar_fraction": 0.0, "machine": "c4d-standard-48-lssd"},
    "ca-on": {"title": "Ontario, Canada", "wave": "canada", "bbox": [-95.16, 41.68, -74.34, 56.86], "lidar_fraction": 0.0, "machine": "c4d-standard-48-lssd"},
    "ca-qc": {"title": "Quebec, Canada", "wave": "canada", "bbox": [-79.76, 44.99, -57.10, 62.58], "lidar_fraction": 0.0, "machine": "c4d-standard-48-lssd"},
    "ca-atlantic": {"title": "Atlantic Canada (NB/NS/PE/NL)", "wave": "canada", "bbox": [-69.05, 43.37, -52.62, 60.38], "lidar_fraction": 0.0, "machine": "c4d-standard-48-lssd"},
    "ca-yt-nt": {"title": "Yukon & Northwest Territories", "wave": "canada", "bbox": [-141.00, 60.00, -102.00, 70.00], "lidar_fraction": 0.0, "machine": "c4d-standard-48-lssd"},
    # CONUS Super-Regions (for full CONUS wave)
    "us-conus-nw": {"title": "CONUS Northwest", "wave": "conus", "bbox": [-124.85, 41.99, -104.04, 49.00], "lidar_fraction": 0.22, "machine": "c4d-standard-48-lssd"},
    "us-conus-sw": {"title": "CONUS Southwest", "wave": "conus", "bbox": [-124.48, 31.33, -102.04, 42.01], "lidar_fraction": 0.22, "machine": "c4d-standard-48-lssd"},
    "us-conus-central": {"title": "CONUS Central Plains", "wave": "conus", "bbox": [-104.05, 25.84, -89.50, 49.00], "lidar_fraction": 0.08, "machine": "c4d-standard-48-lssd"},
    "us-conus-ne": {"title": "CONUS Northeast & Appalachia", "wave": "conus", "bbox": [-89.50, 36.50, -66.95, 47.46], "lidar_fraction": 0.22, "machine": "c4d-standard-48-lssd"},
    "us-conus-se": {"title": "CONUS Southeast", "wave": "conus", "bbox": [-89.50, 24.50, -75.46, 36.50], "lidar_fraction": 0.14, "machine": "c4d-standard-48-lssd"},
}

try:
    from terrazim.regions import REGIONS as MODULE_REGIONS  # type: ignore
    for slug, spec in MODULE_REGIONS.items():
        bbox = list(getattr(spec, "bbox", None) or spec["bbox"])
        title = getattr(spec, "title", None) or spec.get("title", slug)
        wname = getattr(spec, "wave", None) or (spec.get("wave", "pilot") if isinstance(spec, dict) else "pilot")
        existing = BUILTIN_REGIONS.get(slug, {})
        BUILTIN_REGIONS[slug] = {
            "title": title,
            "wave": existing.get("wave", wname),
            "bbox": bbox,
            "lidar_fraction": existing.get("lidar_fraction", 1.0 if wname == "pilot" else 0.30),
            "machine": existing.get("machine", "c4d-standard-48-lssd"),
        }
except Exception:
    pass

CONUS_STATE_WAVES = {"west", "east", "central", "south"}
US_ALL_WAVES = CONUS_STATE_WAVES | {"ak-hi"}
NORTH_AMERICA_WAVES = US_ALL_WAVES | {"canada"}
if custom_raw:
    unknown = [s for s in custom_raw if s not in BUILTIN_REGIONS]
    if unknown:
        print(f"ERROR: Unknown region slug(s): {', '.join(unknown)}", file=sys.stderr)
        sys.exit(2)
    selected_slugs = custom_raw
elif wave == "conus-states":
    selected_slugs = [s for s, meta in BUILTIN_REGIONS.items() if meta["wave"] in CONUS_STATE_WAVES]
elif wave == "us-all":
    selected_slugs = [s for s, meta in BUILTIN_REGIONS.items() if meta["wave"] in US_ALL_WAVES]
elif wave == "north-america":
    selected_slugs = [s for s, meta in BUILTIN_REGIONS.items() if meta["wave"] in NORTH_AMERICA_WAVES]
else:
    selected_slugs = [s for s, meta in BUILTIN_REGIONS.items() if meta["wave"] == wave]

def bbox_area_km2(bbox):
    w, s, e, n = bbox
    earth_r_km = 6371.0088
    dlon = math.radians(e - w)
    return abs(earth_r_km * earth_r_km * dlon * (math.sin(math.radians(n)) - math.sin(math.radians(s))))

EARTH_CIRC_KM = 40075.016686
# Calibrated lossless WebP bytes/tile from TerraZIM storage estimator
BPT_30M = 22_000.0
BPT_10M = (35_458.0 + 52_491.0 * 4.0) / 5.0
BPT_1M = (38_726.0 + 27_162.0 * 4.0) / 5.0

SPOT_HOURLY_USD = {
    "c4d-standard-48-lssd": (1.10, 1.30),
    "c4-standard-48-lssd": (1.15, 1.38),
    "n4d-standard-48": (0.80, 1.00),
    "c4d-standard-16-lssd": (0.37, 0.45),
    "c4-standard-16-lssd": (0.38, 0.47),
    "c4d-standard-16": (0.33, 0.41),
    "c4-standard-16": (0.35, 0.43),
    "n4d-standard-16": (0.27, 0.35),
}

# Slope gate retention curve relative to full 1m LiDAR
if slope_deg <= 0.0:
    slope_retention = 1.0
elif slope_deg <= 5.0:
    slope_retention = 0.55
elif slope_deg <= 10.0:
    slope_retention = 0.35
else:
    slope_retention = 0.20

region_plans = []
for slug in selected_slugs:
    meta = BUILTIN_REGIONS[slug]
    bbox = meta["bbox"]
    area_km2 = bbox_area_km2(bbox)
    mid_lat = 0.5 * (bbox[1] + bbox[3])
    cos_lat = max(0.25, math.cos(math.radians(mid_lat)))

    def tpk(z):
        w_km = (EARTH_CIRC_KM * cos_lat) / (2**z)
        return 1.0 / (w_km * w_km)

    tiles_z8_11 = area_km2 * sum(tpk(z) for z in (8, 9, 10, 11))
    tiles_z12_13 = area_km2 * (tpk(12) + tpk(13))
    if slope_deg <= 0.0:
        effective_lidar_frac = 1.0 if meta["wave"] == "pilot" else meta["lidar_fraction"]
    else:
        effective_lidar_frac = meta["lidar_fraction"] * slope_retention
    tiles_z14_15 = area_km2 * (tpk(14) + tpk(15)) * effective_lidar_frac

    total_tiles = max(1, int(round(tiles_z8_11 + tiles_z12_13 + tiles_z14_15)))
    zim_bytes = (
        3_500_000
        + tiles_z8_11 * BPT_30M
        + tiles_z12_13 * BPT_10M
        + tiles_z14_15 * BPT_1M
    )
    zim_gb = round(zim_bytes / (1024**3), 3)

    machine = meta["machine"]
    if workers <= 16:
        if machine == "n4d-standard-48":
            machine = "n4d-standard-16"
        else:
            machine = "c4d-standard-16-lssd"
        # Calibrated for 16-vCPU I/O-bound /vsicurl/ + fast lossless WebP
        tiles_per_sec = 40.0
    else:
        # Calibrated for fast bit-exact lossless WebP (method=1, quality=50) + /vsicurl/ fetch & ZIM pack
        tiles_per_sec = max(15.0, 55.0 * (min(workers, 48) / 48.0))
    est_minutes = round(max(1.5, (total_tiles / tiles_per_sec) / 60.0 + 1.5), 1)
    rate_lo, rate_hi = SPOT_HOURLY_USD.get(machine, (0.37, 0.45) if workers <= 16 else (1.00, 1.25))
    usd_lo = round(max(0.01, (est_minutes / 60.0) * rate_lo), 2)
    usd_hi = round(max(0.02, (est_minutes / 60.0) * rate_hi * 1.15), 2)

    region_plans.append({
        "region": slug,
        "title": meta["title"],
        "wave": meta["wave"],
        "bbox": bbox,
        "estimated_area_km2": round(area_km2, 1),
        "estimated_tiles": total_tiles,
        "estimated_zim_gb": zim_gb,
        "machine_type": machine,
        "estimated_wall_minutes": est_minutes,
        "estimated_spot_usd_range": [usd_lo, usd_hi],
    })

plan = {
    "project_id": project_id,
    "wave": wave,
    "selective_lidar_slope_deg": slope_deg,
    "workers": workers,
    "max_run_duration": max_run_duration,
    "max_parallel": max_parallel,
    "region_count": len(region_plans),
    "total_estimated_area_km2": round(sum(r["estimated_area_km2"] for r in region_plans), 1),
    "total_estimated_tiles": sum(r["estimated_tiles"] for r in region_plans),
    "total_estimated_zim_gb": round(sum(r["estimated_zim_gb"] for r in region_plans), 3),
    "total_estimated_spot_usd_range": [
        round(sum(r["estimated_spot_usd_range"][0] for r in region_plans), 2),
        round(sum(r["estimated_spot_usd_range"][1] for r in region_plans), 2),
    ],
    "regions": region_plans,
}
plan_path.write_text(json.dumps(plan, indent=2), encoding="utf-8")

print("========================================================================================================================")
print(f"TerraZIM GCP Spot Fleet Plan | wave={wave} | slope_deg={slope_deg} | workers={workers} | project={project_id}")
print("========================================================================================================================")
print(f"{'REGION':22s} {'BBOX [W,S,E,N]':30s} {'AREA km2':>10s} {'TILES':>10s} {'ZIM GB':>8s} {'MACHINE':21s} {'MIN':>6s} {'SPOT USD':>13s}")
print("-" * 120)
for r in region_plans:
    b = r["bbox"]
    bstr = f"[{b[0]:.2f},{b[1]:.2f},{b[2]:.2f},{b[3]:.2f}]"
    usd_str = f"${r['estimated_spot_usd_range'][0]:.2f}-${r['estimated_spot_usd_range'][1]:.2f}"
    print(
        f"{r['region']:22s} {bstr:30s} {r['estimated_area_km2']:10.1f} {r['estimated_tiles']:10d} "
        f"{r['estimated_zim_gb']:8.3f} {r['machine_type']:21s} {r['estimated_wall_minutes']:6.1f} {usd_str:>13s}"
    )
print("-" * 120)
print(
    f"{'TOTAL':22s} {'':30s} {plan['total_estimated_area_km2']:10.1f} {plan['total_estimated_tiles']:10d} "
    f"{plan['total_estimated_zim_gb']:8.3f} {'':21s} {'':6s} "
    f"${plan['total_estimated_spot_usd_range'][0]:.2f}-${plan['total_estimated_spot_usd_range'][1]:.2f}"
)
print("\n--- PLAN_JSON_BEGIN ---")
print(json.dumps(plan, indent=2))
print("--- PLAN_JSON_END ---")
PY

if [[ "${DRY_RUN}" -eq 1 ]]; then
  log "DRY-RUN COMPLETE: Zero GCP API calls executed; zero billable instances created."
  exit 0
fi

# Double-check billable authorization gate before any gcloud call
if [[ "${CONFIRM_BILLABLE}" -ne 1 ]]; then
  echo "ERROR: Internal guardrail tripped (--confirm-billable missing)." >&2
  exit 2
fi

command -v gcloud >/dev/null 2>&1 || { echo "ERROR: gcloud CLI not found." >&2; exit 1; }

RUN_STAMP="$(date -u +%Y%m%d-%H%M%S)"
FLEET_DIR="${REPO_ROOT}/.gcp_reports/fleet_${RUN_STAMP}"
mkdir -p "${FLEET_DIR}"
SHARED_TARBALL="${FLEET_DIR}/terrazim_src.tar.gz"
CREATED_VMS_FILE="${FLEET_DIR}/created_vms.txt"
touch "${CREATED_VMS_FILE}"

# Clean only the temporary local plan file on exit; NEVER delete detached VMs if local SSH/orchestrator disconnects.
cleanup_local_only() {
  rm -f "${PLAN_JSON}"
}
trap cleanup_local_only EXIT

log "Packaging lean TerraZIM builder tarball -> ${SHARED_TARBALL}"
COPYFILE_DISABLE=1 tar -czf "${SHARED_TARBALL}" \
  --exclude='__pycache__' \
  --exclude='*.pyc' \
  -C "${REPO_ROOT}" pyproject.toml terrazim deploy

GCP_ZONES=(
  "us-south1-a"
  "us-west1-a"
  "us-west3-a"
  "us-west4-a"
  "us-west2-c"
  "us-south1-b"
  "us-west1-c"
  "us-west3-b"
  "us-west4-b"
  "us-central1-a"
  "us-east1-b"
  "us-east4-a"
  "us-east5-a"
  "us-central1-b"
  "us-east1-c"
  "us-east4-b"
  "us-east5-b"
)

TERRAZIM_VERSION_TAG="${VERSION_TAG}" python3 - "${PLAN_JSON}" "${PROJECT_ID}" "${WORKERS}" "${SLOPE_THRESHOLD_DEG}" "${MAX_RUN_DURATION}" "${MAX_PARALLEL}" "${FORCE_REBUILD}" "${RELEASE_MONTH}" "${RCLONE_REMOTE}" "${RCLONE_CONF_LOCAL}" "${SHARED_TARBALL}" "${CREATED_VMS_FILE}" "${FLEET_DIR}" "${GCP_ZONES[*]}" "${CHECKPOINT_EVERY}" <<'PY'
import json
import os
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

plan = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
project_id = sys.argv[2]
workers = int(sys.argv[3])
slope_deg = sys.argv[4]
max_dur = sys.argv[5]
max_parallel = max(1, int(sys.argv[6]))
force_rebuild = int(sys.argv[7]) == 1
release_month = sys.argv[8]
rclone_remote = sys.argv[9].rstrip("/")
rclone_conf = sys.argv[10]
tarball = sys.argv[11]
created_vms_file = Path(sys.argv[12])
fleet_dir = Path(sys.argv[13])
zones = sys.argv[14].split()
checkpoint_every = max(1, int(sys.argv[15]))

REGION_VCPU_LIMIT = {
    "us-central1": 96,
    "us-east1": 100,
    "us-east4": 96,
    "us-east5": 96,
    "us-south1": 96,
    "us-west1": 68,
    "us-west2": 48,
    "us-west3": 74,
    "us-west4": 74,
}
region_cond = threading.Condition()
region_vcpus_used: dict[str, int] = {}
file_lock = threading.Lock()


def zone_region(zone: str) -> str:
    return zone.rsplit("-", 1)[0]


def machine_vcpus(mtype: str) -> int:
    m = re.search(r"-(\d+)(?:-|$)", mtype)
    return int(m.group(1)) if m else 48


def try_reserve_region(reg: str, mvcpus: int) -> bool:
    lim = REGION_VCPU_LIMIT.get(reg, 96)
    with region_cond:
        used = region_vcpus_used.get(reg, 0)
        if used + mvcpus <= lim:
            region_vcpus_used[reg] = used + mvcpus
            return True
        return False


def release_region(reg: str, mvcpus: int) -> None:
    with region_cond:
        region_vcpus_used[reg] = max(0, region_vcpus_used.get(reg, mvcpus) - mvcpus)
        region_cond.notify_all()


def _brief_gcloud_err(stderr: str) -> str:
    lines = [
        ln.strip()
        for ln in (stderr or "").splitlines()
        if ln.strip() and not ln.strip().startswith(("WARNING:", "- Disk size:", "The image's", "http://", "https://"))
    ]
    joined = " | ".join(lines) if lines else (stderr or "").strip()
    return joined[:180]


def discover_live_vms(region_entries: list[dict]) -> dict[str, tuple[str, str, int]]:
    """Adopt any already-running terrazim-build-* Spot VMs without duplicating them."""
    res = subprocess.run(
        [
            "gcloud", "compute", "instances", "list",
            f"--project={project_id}",
            "--filter=name~'^terrazim-build-' AND status:(RUNNING STAGING PROVISIONING)",
            "--format=json",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if res.returncode != 0 or not res.stdout.strip():
        return {}
    short_to_slug = {
        r["region"].replace("_", "-")[:18]: r["region"]
        for r in region_entries
    }
    adopted: dict[str, tuple[str, str, int]] = {}
    name_re = re.compile(r"^terrazim-build-(?P<short>[a-z0-9-]+?)-\d{9,}-\d+$")
    for inst in json.loads(res.stdout):
        vname = inst.get("name", "")
        z_raw = inst.get("zone", "")
        vzone = z_raw.rsplit("/", 1)[-1]
        mtype_raw = inst.get("machineType", "").rsplit("/", 1)[-1]
        m = name_re.match(vname)
        if not m or not vzone:
            continue
        slug = short_to_slug.get(m.group("short"))
        if slug and slug not in adopted:
            adopted[slug] = (vname, vzone, machine_vcpus(mtype_raw))
    return adopted


adopted_map = discover_live_vms(plan["regions"])
for a_slug, (a_vm, a_zone, a_vcpus) in adopted_map.items():
    a_reg = zone_region(a_zone)
    region_vcpus_used[a_reg] = region_vcpus_used.get(a_reg, 0) + a_vcpus
    lim = REGION_VCPU_LIMIT.get(a_reg, 96)
    print(f"[FLEET] PRE-ADOPTED {a_slug}: {a_vm} ({a_zone}, {a_vcpus}vCPU) -> {a_reg} {region_vcpus_used[a_reg]}/{lim} vCPU", flush=True)


def remote_has_pair(slug: str, zim_name: str, idx_name: str) -> bool:
    if not Path(rclone_conf).exists():
        return False
    res = subprocess.run(
        [
            "rclone", "--config", rclone_conf, "lsf",
            "--retries", "6", "--low-level-retries", "15", "--retries-sleep", "5s",
            f"{rclone_remote}/{release_month}/{slug}/",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        return False
    items = {line.strip().rstrip("/") for line in res.stdout.splitlines() if line.strip()}
    return zim_name in items and idx_name in items


def build_remote_runner_script(slug: str, zim_name: str, idx_name: str, require_upload: bool) -> str:
    remote_dir = f"{rclone_remote}/{release_month}/{slug}"
    ckpt_base = (
        rclone_remote[: -len("/releases")] + "/checkpoints"
        if rclone_remote.endswith("/releases")
        else f"{rclone_remote}/checkpoints"
    )
    ckpt_remote = f"{ckpt_base}/{release_month}/{slug}"
    req_upload_val = 1 if require_upload else 0
    return f"""#!/usr/bin/env bash
set -uo pipefail
BUILD_RC=1
STAGE="init"
OUT_BASE="/tmp/terrazim_out"
CKPT_DIR="${{OUT_BASE}}/checkpoints"
CKPT_SYNC_PID=""
DOCKER_PID=""
RCLONE_CFG="/root/rclone.conf"
REQUIRE_UPLOAD={req_upload_val}
RCLONE_UPLOAD_FLAGS="--drive-chunk-size 128M --retries 15 --low-level-retries 30 --retries-sleep 15s"

sync_checkpoints() {{
  if [[ -f "${{RCLONE_CFG}}" && -d "${{CKPT_DIR}}" ]]; then
    rclone --config "${{RCLONE_CFG}}" copy "${{CKPT_DIR}}/" "{ckpt_remote}/" \\
      --include "*.tar" --include "checkpoint_state.json" \\
      --drive-chunk-size 128M --retries 5 --low-level-retries 10 --transfers 2 >/dev/null 2>&1 || true
  fi
}}

on_preempt() {{
  STAGE="preempted"
  sudo docker stop -t 2 "tz-{slug}" >/dev/null 2>&1 || true
  if [[ -n "${{DOCKER_PID}}" ]]; then
    sudo kill -TERM "${{DOCKER_PID}}" >/dev/null 2>&1 || true
    wait "${{DOCKER_PID}}" >/dev/null 2>&1 || true
    DOCKER_PID=""
  fi
  if [[ -n "${{CKPT_SYNC_PID}}" ]]; then
    kill "${{CKPT_SYNC_PID}}" >/dev/null 2>&1 || true
    wait "${{CKPT_SYNC_PID}}" >/dev/null 2>&1 || true
    CKPT_SYNC_PID=""
  fi
  sync_checkpoints
  exit 143
}}
trap on_preempt TERM INT

self_delete() {{
  local rc=$?
  set +e
  if [[ -n "${{CKPT_SYNC_PID}}" ]]; then
    kill "${{CKPT_SYNC_PID}}" >/dev/null 2>&1 || true
    wait "${{CKPT_SYNC_PID}}" >/dev/null 2>&1 || true
    CKPT_SYNC_PID=""
  fi
  if [[ "${{BUILD_RC}}" -ne 0 && "${{STAGE}}" != "preempted" ]]; then
    sync_checkpoints
  fi
  if [[ -f "${{RCLONE_CFG}}" ]]; then
    printf '{{"region":"%s","rc":%d,"stage":"%s"}}\\n' "{slug}" "${{BUILD_RC}}" "${{STAGE}}" > /tmp/build_status.json
    rclone --config "${{RCLONE_CFG}}" copy /tmp/build_status.json "{remote_dir}/" >/dev/null 2>&1 || true
    tail -n 200 /tmp/terrazim_build.log > /tmp/build_tail.log 2>/dev/null || true
    rclone --config "${{RCLONE_CFG}}" copy /tmp/build_tail.log "{remote_dir}/" >/dev/null 2>&1 || true
    rm -f "${{RCLONE_CFG}}"
  fi
  PROJ="$(curl -fsS -H 'Metadata-Flavor: Google' http://metadata.google.internal/computeMetadata/v1/project/project-id || true)"
  ZONE_FULL="$(curl -fsS -H 'Metadata-Flavor: Google' http://metadata.google.internal/computeMetadata/v1/instance/zone || true)"
  ZONE="${{ZONE_FULL##*/}}"
  INST="$(curl -fsS -H 'Metadata-Flavor: Google' http://metadata.google.internal/computeMetadata/v1/instance/name || true)"
  TOKEN="$(curl -fsS -H 'Metadata-Flavor: Google' http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token | python3 -c 'import sys,json; print(json.load(sys.stdin).get("access_token",""))' || true)"
  if [[ -n "${{PROJ}}" && -n "${{ZONE}}" && -n "${{INST}}" && -n "${{TOKEN}}" ]]; then
    curl -fsS -X DELETE -H "Authorization: Bearer ${{TOKEN}}" \\
      "https://compute.googleapis.com/compute/v1/projects/${{PROJ}}/zones/${{ZONE}}/instances/${{INST}}" >/dev/null 2>&1 || true
  fi
  exit "${{rc}}"
}}
trap self_delete EXIT

STAGE="apt_install"
sudo apt-get update -qq && sudo apt-get install -y -qq docker.io rclone curl python3 >/dev/null || exit 1
if [[ -b /dev/nvme0n1 ]]; then
  sudo mkfs.ext4 -F /dev/nvme0n1 >/dev/null 2>&1 || true
  sudo mkdir -p /mnt/nvme
  sudo mount -o discard,defaults /dev/nvme0n1 /mnt/nvme || true
  sudo chmod 1777 /mnt/nvme || true
  if mountpoint -q /mnt/nvme; then
    OUT_BASE="/mnt/nvme/out"
  fi
fi
CKPT_DIR="${{OUT_BASE}}/checkpoints"
mkdir -p /tmp/terrazim_src "${{OUT_BASE}}" "${{CKPT_DIR}}"
tar -xzf /tmp/terrazim_src.tar.gz -C /tmp/terrazim_src || exit 1

STAGE="docker_build"
sudo docker build -f /tmp/terrazim_src/deploy/builder/Dockerfile.builder -t terrazim-builder /tmp/terrazim_src || exit 1

STAGE="pull_checkpoints"
if [[ -f "${{RCLONE_CFG}}" ]]; then
  rclone --config "${{RCLONE_CFG}}" copy "{ckpt_remote}/" "${{CKPT_DIR}}/" --transfers 8 >/dev/null 2>&1 || true
elif [[ "${{REQUIRE_UPLOAD}}" -eq 1 ]]; then
  echo "ERROR: ${{RCLONE_CFG}} missing before build stage" >&2
  exit 1
fi

STAGE="build_region"
(
  while true; do
    sleep 120
    sync_checkpoints
  done
) &
CKPT_SYNC_PID=$!

sudo docker run --rm --name "tz-{slug}" -v "${{OUT_BASE}}:/out" terrazim-builder \\
  terrazim build-region {slug} --workers {workers} --selective-lidar-slope-deg {slope_deg} \\
  --data-only --no-compare --no-hydrography --no-pmtiles --dist-dir /out/{slug} --zim-path /out/{zim_name} \\
  --checkpoint-dir /out/checkpoints --checkpoint-every {checkpoint_every} --pack-zim &
DOCKER_PID=$!
wait "${{DOCKER_PID}}"
DOCKER_RC=$?
DOCKER_PID=""

if [[ -n "${{CKPT_SYNC_PID}}" ]]; then
  kill "${{CKPT_SYNC_PID}}" >/dev/null 2>&1 || true
  wait "${{CKPT_SYNC_PID}}" >/dev/null 2>&1 || true
  CKPT_SYNC_PID=""
fi
if [[ "${{DOCKER_RC}}" -ne 0 ]]; then
  exit "${{DOCKER_RC}}"
fi

ls -lh "${{OUT_BASE}}/{zim_name}" "${{OUT_BASE}}/{idx_name}" || exit 1
STAGE="upload"
if [[ "${{REQUIRE_UPLOAD}}" -eq 1 && ! -f "${{RCLONE_CFG}}" ]]; then
  echo "ERROR: ${{RCLONE_CFG}} missing at upload stage" >&2
  exit 1
fi
if [[ -f "${{RCLONE_CFG}}" ]]; then
  rclone --config "${{RCLONE_CFG}}" copy ${{RCLONE_UPLOAD_FLAGS}} "${{OUT_BASE}}/{zim_name}" "{remote_dir}/" || exit 1
  rclone --config "${{RCLONE_CFG}}" copy ${{RCLONE_UPLOAD_FLAGS}} "${{OUT_BASE}}/{idx_name}" "{remote_dir}/" || exit 1
  rclone --config "${{RCLONE_CFG}}" purge "{ckpt_remote}" >/dev/null 2>&1 || true
fi
BUILD_RC=0
STAGE="completed"
"""


def run_region_vm(region_entry: dict, idx: int) -> dict:
    slug = region_entry["region"]
    preferred_machine = region_entry["machine_type"]
    version_tag = os.environ.get("TERRAZIM_VERSION_TAG", "").strip()
    if version_tag:
        zim_name = f"nosignal_terrain_{slug.replace('-', '_')}_{version_tag}.zim"
    else:
        zim_name = f"terrazim_{slug.replace('-', '_')}.zim"
    idx_name = f"{zim_name}.idx"
    short = slug.replace("_", "-")[:18]

    if not force_rebuild and remote_has_pair(slug, zim_name, idx_name):
        print(f"[FLEET] SKIP {slug}: already uploaded at {rclone_remote}/{release_month}/{slug}/", flush=True)
        return {"region": slug, "status": "skipped_existing", "zim": zim_name}

    has_rclone_conf = Path(rclone_conf).exists()
    runner_local = fleet_dir / f"run_{slug}.sh"
    runner_local.write_text(build_remote_runner_script(slug, zim_name, idx_name, has_rclone_conf), encoding="utf-8")

    req_vcpus = 16 if workers <= 16 else 48
    if req_vcpus == 16:
        candidate_base = [
            preferred_machine,
            "c4d-standard-16-lssd",
            "c4-standard-16-lssd",
            "c4d-standard-16",
            "c4-standard-16",
            "n4d-standard-16",
        ]
    else:
        candidate_base = [preferred_machine, "c4d-standard-48-lssd", "c4-standard-48-lssd", "n4d-standard-48"]
    machine_candidates = list(dict.fromkeys(candidate_base))

    for spot_attempt in range(3):
        adopted_info = adopted_map.pop(slug, None) if spot_attempt == 0 else None
        chosen_zone = None
        chosen_region = None
        chosen_vcpus = req_vcpus
        vm_name = None
        was_adopted = False

        if adopted_info is not None:
            vm_name, chosen_zone, chosen_vcpus = adopted_info
            chosen_region = zone_region(chosen_zone)
            was_adopted = True
            print(f"[FLEET] ADOPTED {slug}: watching {vm_name} ({chosen_zone}, {chosen_vcpus}vCPU) until self-delete...", flush=True)
        else:
            # Non-blocking region vCPU quota reservation across available US regions (never hold lock during gcloud calls)
            for prov_round in range(4):
                with region_cond:
                    while not any(
                        region_vcpus_used.get(zone_region(z), 0) + req_vcpus <= REGION_VCPU_LIMIT.get(zone_region(z), 96)
                        for z in zones
                    ):
                        region_cond.wait(timeout=15.0)
                    rotated = [zones[(idx + (spot_attempt + prov_round) * 2 + off) % len(zones)] for off in range(len(zones))]
                    candidate_zones = [
                        z for z in rotated
                        if region_vcpus_used.get(zone_region(z), 0) + req_vcpus <= REGION_VCPU_LIMIT.get(zone_region(z), 96)
                    ]
                    candidate_zones.sort(key=lambda z: region_vcpus_used.get(zone_region(z), 0))

                for z_try_idx, zone in enumerate(candidate_zones):
                    reg = zone_region(zone)
                    for mtype in machine_candidates:
                        mvcpus = machine_vcpus(mtype)
                        if not try_reserve_region(reg, mvcpus):
                            continue
                        boot_disk_type = "hyperdisk-balanced" if any(p in mtype for p in ("c4d-", "c4-", "n4")) else "pd-balanced"
                        candidate_vm = f"terrazim-build-{short}-{int(time.time())}-{spot_attempt}{z_try_idx}"[:62].rstrip("-")
                        create_cmd = [
                            "gcloud", "compute", "instances", "create", candidate_vm,
                            f"--project={project_id}",
                            f"--zone={zone}",
                            f"--machine-type={mtype}",
                            "--provisioning-model=SPOT",
                            "--instance-termination-action=DELETE",
                            f"--max-run-duration={max_dur}",
                            "--boot-disk-size=150GB",
                            f"--boot-disk-type={boot_disk_type}",
                            "--image-family=ubuntu-2404-lts-amd64",
                            "--image-project=ubuntu-os-cloud",
                            "--scopes=cloud-platform",
                        ]
                        print(f"[FLEET] Creating Spot VM {candidate_vm} ({mtype} @ {zone}, max={max_dur}) for {slug}...", flush=True)
                        res = subprocess.run(create_cmd, check=False, capture_output=True, text=True)
                        if res.returncode == 0:
                            chosen_zone = zone
                            chosen_region = reg
                            chosen_vcpus = mvcpus
                            vm_name = candidate_vm
                            break
                        release_region(reg, mvcpus)
                        print(f"[FLEET] {mtype} @ {zone} failed for {slug} ({_brief_gcloud_err(res.stderr)}); trying next...", flush=True)
                    if vm_name:
                        break
                if vm_name:
                    break
                if prov_round < 3:
                    print(f"[FLEET] WAIT {slug}: no Spot capacity on round {prov_round + 1}/4; sleeping 25s...", flush=True)
                    time.sleep(25)

        if not vm_name or not chosen_zone or not chosen_region:
            raise RuntimeError(f"Failed to provision Spot VM for {slug} across zones {zones}")

        if not was_adopted:
            with file_lock:
                with created_vms_file.open("a", encoding="utf-8") as fh:
                    fh.write(f"{vm_name} {chosen_zone}\n")

        try:
            if not was_adopted:
                # 1. Stage source tarball, detached runner script, and rclone config onto VM
                for s_try in range(8):
                    scp_res = subprocess.run(
                        ["gcloud", "compute", "scp", tarball, str(runner_local), f"{vm_name}:/tmp/", f"--zone={chosen_zone}", f"--project={project_id}"],
                        check=False,
                        capture_output=True,
                        text=True,
                    )
                    if scp_res.returncode == 0:
                        break
                    if s_try == 7:
                        raise RuntimeError(f"SCP failed to {vm_name}: {scp_res.stderr}")
                    time.sleep(5)

                if has_rclone_conf:
                    subprocess.run(
                        ["gcloud", "compute", "scp", rclone_conf, f"{vm_name}:/tmp/terrazim_rclone.conf", f"--zone={chosen_zone}", f"--project={project_id}"],
                        check=True,
                    )

                # 2. Install rclone.conf owned by root outside /dev/shm (immune to systemd RemoveIPC=yes), then launch detached
                launch_cmd = (
                    f"if [[ -f /tmp/terrazim_rclone.conf ]]; then "
                    f"sudo install -m 600 -o root -g root /tmp/terrazim_rclone.conf /root/rclone.conf && "
                    f"rm -f /tmp/terrazim_rclone.conf; fi && "
                    f"chmod +x /tmp/run_{slug}.sh && "
                    f"sudo systemd-run --unit=terrazim-build --description='TerraZIM build {slug}' "
                    f"/bin/bash -c 'bash /tmp/run_{slug}.sh > /tmp/terrazim_build.log 2>&1' && "
                    f"echo DETACHED_SYSTEMD=terrazim-build"
                )
                subprocess.run(
                    ["gcloud", "compute", "ssh", vm_name, f"--zone={chosen_zone}", f"--project={project_id}", "--ssh-flag=-T", f"--command={launch_cmd}"],
                    check=True,
                )
                print(f"[FLEET] DETACHED {slug} on {vm_name} ({chosen_zone}); watching VM status until self-delete...", flush=True)

            # 3. Poll lightweight GCE instance status every 45s (tolerant of transient network/laptop sleep)
            t0 = time.monotonic()
            last_heartbeat = t0
            while True:
                time.sleep(45)
                desc = subprocess.run(
                    ["gcloud", "compute", "instances", "describe", vm_name, f"--zone={chosen_zone}", f"--project={project_id}", "--format=value(status)"],
                    check=False,
                    capture_output=True,
                    text=True,
                )
                st_out = desc.stdout.strip()
                err_out = desc.stderr.strip()
                if desc.returncode != 0 and ("was not found" in err_out or "HTTPError 404" in err_out):
                    print(f"[FLEET] VM_EXITED {slug}: {vm_name} self-deleted after {int(time.monotonic() - t0)}s", flush=True)
                    break
                if st_out in ("TERMINATED", "STOPPED"):
                    print(f"[FLEET] VM_STOPPED {slug}: {vm_name} status={st_out}; deleting...", flush=True)
                    subprocess.run(["gcloud", "compute", "instances", "delete", vm_name, f"--zone={chosen_zone}", f"--project={project_id}", "--quiet"], check=False)
                    break
                if time.monotonic() - last_heartbeat >= 300:
                    last_heartbeat = time.monotonic()
                    print(f"[FLEET] RUNNING {slug}: {vm_name} ({chosen_zone}) status={st_out or 'POLL_RETRY'} elapsed={int(time.monotonic() - t0)}s", flush=True)
        finally:
            release_region(chosen_region, chosen_vcpus)

        if remote_has_pair(slug, zim_name, idx_name) or not Path(rclone_conf).exists():
            return {"region": slug, "vm": vm_name, "zone": chosen_zone, "status": "completed", "zim": zim_name}

        print(f"[FLEET] WARN {slug}: VM {vm_name} exited without {zim_name}+{idx_name} on remote (attempt {spot_attempt + 1}/3)", flush=True)

    raise RuntimeError(f"Region {slug} did not produce {zim_name} + {idx_name} on {rclone_remote}/{release_month}/{slug}/ after Spot retry")


# Schedule adopted VMs first so they immediately occupy the active worker pool slots without deadlocking
ordered_regions = sorted(plan["regions"], key=lambda r: 0 if r["region"] in adopted_map else 1)
effective_parallel = max(max_parallel, len(adopted_map))
results = []
failed_regions = []
with ThreadPoolExecutor(max_workers=min(effective_parallel, max(1, len(ordered_regions)))) as pool:
    futs = {pool.submit(run_region_vm, reg, i): reg["region"] for i, reg in enumerate(ordered_regions)}
    for fut in as_completed(futs):
        slug = futs[fut]
        try:
            res = fut.result()
            results.append(res)
            print(f"[FLEET] DONE {slug}: {res}", flush=True)
        except Exception as exc:
            failed_regions.append((slug, str(exc)))
            print(f"[FLEET] FAILED {slug}: {exc} (continuing remaining regions)", flush=True)
print(
    f"[FLEET] SUMMARY: succeeded={len(results)} failed={len(failed_regions)} failed_regions={[s for s, _ in failed_regions]}",
    flush=True,
)
if failed_regions:
    sys.exit(1)
PY

log "Auditing for any surviving terrazim-build-* VMs in ${PROJECT_ID}..."
SURVIVING="$(gcloud compute instances list --project="${PROJECT_ID}" --filter="name~'^terrazim-build-'" --format="value(name,zone,status)" || true)"
if [[ -z "${SURVIVING}" ]]; then
  log "VM AUDIT CLEAN: Zero surviving terrazim-build-* instances (\$0/hr idle)."
else
  warn "VM AUDIT WARNING: Surviving instances:\n${SURVIVING}"
fi
