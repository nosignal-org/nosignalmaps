#!/usr/bin/env bash
# ==============================================================================
# NoSignalMaps ImageryZIM GCP Spot Fleet Orchestrator
#
# Plans and (only when explicitly authorized with --confirm-billable and without
# --dry-run) executes polite, rate-limited Spot builds of decoupled satellite
# imagery archives (`nosignal_imagery_<slug>_z<max_zoom>_<YYYY-MM>.zim` +
# `.zim.idx`) across distinct US GCP regions so each VM has an independent egress
# IP and adaptive HTTP 429 backoff.
#
# STRICT COST GUARDRAIL:
#   Refuses to execute any `gcloud compute instances create` unless
#   --confirm-billable is explicitly passed alongside NO --dry-run.
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

PROJECT_ID="${GCP_PROJECT_ID:-$(gcloud config get-value project 2>/dev/null || echo 'your-gcp-project-id')}"
WAVE="north-america"
CUSTOM_REGIONS=""
MIN_ZOOM="0"
MAX_ZOOM="13"
SPLIT_ZOOM="13"
SOURCE_MODE="eox"
TILE_FORMAT="webp"
WEBP_QUALITY="75"
TAPER_QUALITY=1
ENTROPY_GATE_MIN_ZOOM="11"
ENTROPY_GATE_STD="4.5"
MAX_RPS="10"
WORKERS="8"
MAX_PARALLEL="12"
CHECKPOINT_EVERY="5000"
MAX_RUN_DURATION="86400s"
FORCE_REBUILD=0
SORT_LARGEST_FIRST=1
DRY_RUN=0
CONFIRM_BILLABLE=0
RCLONE_REMOTE="gdrive:TerraZIM/releases"
VERSION_TAG="$(date -u +%Y-%m)"
RELEASE_MONTH="${VERSION_TAG}-imagery"
RCLONE_CONF_LOCAL="${HOME}/.config/rclone/rclone.conf"
MACHINE_TIER="e2-standard-4"

usage() {
  cat <<EOF
Usage: $(basename "$0") [OPTIONS]

Options:
  --wave <pilot|west|east|conus|conus-states|us-all|canada|north-america>
  --regions <slug1,slug2,...>        Explicit comma-separated region slugs
  --min-zoom <N>                     Min zoom level (default: ${MIN_ZOOM})
  --max-zoom <N>                     Max zoom level (default: ${MAX_ZOOM})
  --split-zoom <N>                   EOX/NAIP split zoom (default: ${SPLIT_ZOOM})
  --source-mode <auto|eox|naip-cog>  Source routing mode (default: ${SOURCE_MODE})
  --format <webp|avif>               Tile encoding format (default: ${TILE_FORMAT})
  --webp-quality <N>                 Base quality when --no-taper-quality (default: ${WEBP_QUALITY})
  --taper-quality                    Enable 80 -> 72 -> 65 zoom quality tapering (default: on)
  --no-taper-quality                 Disable zoom quality tapering
  --entropy-gate-min-zoom <N>        Min zoom for flat-tile entropy gating (default: ${ENTROPY_GATE_MIN_ZOOM})
  --entropy-gate-std <float>         Grayscale std-dev threshold (default: ${ENTROPY_GATE_STD})
  --max-rps <float>                  Adaptive per-VM request cap (default: ${MAX_RPS})
  --workers <N>                      Fetch worker threads per VM (default: ${WORKERS})
  --max-parallel <N>                 Max concurrent Spot VMs across distinct regions (default: ${MAX_PARALLEL})
  --machine-tier <type>              Primary GCP Spot machine type (default: ${MACHINE_TIER})
  --checkpoint-every <N>             Checkpoint flush interval in tiles (default: ${CHECKPOINT_EVERY})
  --max-run-duration <dur>           Spot VM max-run-duration (default: ${MAX_RUN_DURATION})
  --project <id>                     GCP project ID (default: ${PROJECT_ID})
  --release-month <YYYY-MM-suffix>   Release folder name (default: ${RELEASE_MONTH})
  --version-tag <YYYY-MM>            Version tag embedded in output filenames (default: ${VERSION_TAG})
  --rclone-remote <remote>           Remote artifact root (default: ${RCLONE_REMOTE})
  --sort-largest-first               Start largest packs first (LPT, default: on)
  --no-sort-largest-first            Preserve wave ordering
  --force-rebuild                    Rebuild even if .zim + .zim.idx exist on remote
  --dry-run                          Print JSON/table plan; exit 0 with ZERO cloud calls
  --confirm-billable                 REQUIRED (without --dry-run) to launch billable VMs
  -h, --help                         Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --wave) WAVE="${2:?Missing value for --wave}"; shift 2 ;;
    --regions) CUSTOM_REGIONS="${2:?Missing value for --regions}"; shift 2 ;;
    --min-zoom) MIN_ZOOM="${2:?Missing value for --min-zoom}"; shift 2 ;;
    --max-zoom) MAX_ZOOM="${2:?Missing value for --max-zoom}"; shift 2 ;;
    --split-zoom) SPLIT_ZOOM="${2:?Missing value for --split-zoom}"; shift 2 ;;
    --source-mode) SOURCE_MODE="${2:?Missing value for --source-mode}"; shift 2 ;;
    --format) TILE_FORMAT="${2:?Missing value for --format}"; shift 2 ;;
    --webp-quality) WEBP_QUALITY="${2:?Missing value for --webp-quality}"; shift 2 ;;
    --taper-quality) TAPER_QUALITY=1; shift ;;
    --no-taper-quality) TAPER_QUALITY=0; shift ;;
    --entropy-gate-min-zoom) ENTROPY_GATE_MIN_ZOOM="${2:?Missing value for --entropy-gate-min-zoom}"; shift 2 ;;
    --entropy-gate-std) ENTROPY_GATE_STD="${2:?Missing value for --entropy-gate-std}"; shift 2 ;;
    --max-rps) MAX_RPS="${2:?Missing value for --max-rps}"; shift 2 ;;
    --workers) WORKERS="${2:?Missing value for --workers}"; shift 2 ;;
    --max-parallel) MAX_PARALLEL="${2:?Missing value for --max-parallel}"; shift 2 ;;
    --machine-tier) MACHINE_TIER="${2:?Missing value for --machine-tier}"; shift 2 ;;
    --checkpoint-every) CHECKPOINT_EVERY="${2:?Missing value for --checkpoint-every}"; shift 2 ;;
    --max-run-duration) MAX_RUN_DURATION="${2:?Missing value for --max-run-duration}"; shift 2 ;;
    --project) PROJECT_ID="${2:?Missing value for --project}"; shift 2 ;;
    --release-month) RELEASE_MONTH="${2:?Missing value for --release-month}"; shift 2 ;;
    --version-tag) VERSION_TAG="${2:?Missing value for --version-tag}"; RELEASE_MONTH="${VERSION_TAG}-imagery"; shift 2 ;;
    --rclone-remote) RCLONE_REMOTE="${2:?Missing value for --rclone-remote}"; shift 2 ;;
    --sort-largest-first) SORT_LARGEST_FIRST=1; shift ;;
    --no-sort-largest-first) SORT_LARGEST_FIRST=0; shift ;;
    --force-rebuild) FORCE_REBUILD=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    --confirm-billable) CONFIRM_BILLABLE=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "ERROR: Unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

case "${WAVE}" in
  pilot|west|east|conus|conus-states|us-all|canada|north-america) ;;
  *) echo "ERROR: Invalid --wave '${WAVE}'." >&2; exit 2 ;;
esac

if [[ "${DRY_RUN}" -eq 0 && "${CONFIRM_BILLABLE}" -ne 1 ]]; then
  echo "ERROR: Live GCP Spot VM launch is billable and blocked by default." >&2
  echo "       Pass --dry-run for a zero-cloud-call plan, or --confirm-billable to launch." >&2
  exit 2
fi

log()  { printf '[IMG-FLEET %s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }

PLAN_JSON="$(mktemp "${TMPDIR:-/tmp}/nosignal-imagery-plan.XXXXXX")"
trap 'rm -f "${PLAN_JSON}"' EXIT

python3 - "${REPO_ROOT}" "${PROJECT_ID}" "${WAVE}" "${CUSTOM_REGIONS}" "${MIN_ZOOM}" "${MAX_ZOOM}" "${SPLIT_ZOOM}" "${SOURCE_MODE}" "${TILE_FORMAT}" "${TAPER_QUALITY}" "${ENTROPY_GATE_MIN_ZOOM}" "${ENTROPY_GATE_STD}" "${MAX_RPS}" "${WORKERS}" "${MAX_PARALLEL}" "${RELEASE_MONTH}" "${MACHINE_TIER}" "${PLAN_JSON}" "${SORT_LARGEST_FIRST}" <<'PY'
import json
import math
import sys
from pathlib import Path

repo_root = Path(sys.argv[1])
project_id = sys.argv[2]
wave = sys.argv[3]
custom_raw = [x.strip() for x in sys.argv[4].split(",") if x.strip()]
min_zoom = int(sys.argv[5])
max_zoom = int(sys.argv[6])
split_zoom = int(sys.argv[7])
source_mode = sys.argv[8]
tile_format = sys.argv[9]
taper_quality = bool(int(sys.argv[10]))
gate_min_zoom = int(sys.argv[11]) if sys.argv[11] != "" else None
gate_std = float(sys.argv[12])
max_rps = float(sys.argv[13])
workers = int(sys.argv[14])
max_parallel = int(sys.argv[15])
release_month = sys.argv[16]
machine_tier = sys.argv[17]
plan_path = Path(sys.argv[18])
sort_largest_first = bool(int(sys.argv[19]))

sys.path.insert(0, str(repo_root))
from terrazim.regions import get_region, list_regions  # noqa: E402

WAVE_SLUGS = {
    "pilot": ["us-ca-yosemite", "us-nc-pisgah", "us-ut-zion", "us-ut-bryce"],
    "west": ["us-ca", "us-co", "us-wa", "us-or", "us-ut", "us-mt", "us-id", "us-wy", "us-az", "us-nm", "us-nv"],
    "east": ["us-nc", "us-va", "us-wv", "us-tn", "us-ny", "us-pa", "us-nh-vt-me", "us-ga"],
    "conus-states": [
        "us-ca", "us-co", "us-wa", "us-or", "us-ut", "us-mt", "us-id", "us-wy", "us-az", "us-nm", "us-nv",
        "us-nc", "us-va", "us-wv", "us-tn", "us-ny", "us-pa", "us-nh-vt-me", "us-ga",
        "us-nd", "us-sd", "us-ne", "us-ks", "us-mn", "us-ia", "us-mo", "us-wi", "us-il", "us-in", "us-oh",
        "us-mi", "us-tx-west", "us-tx-east", "us-ok", "us-ar", "us-la", "us-ms", "us-al", "us-fl", "us-sc",
        "us-ky", "us-md-de-dc", "us-nj", "us-ma-ct-ri",
    ],
    "canada": ["ca-bc", "ca-ab", "ca-sk-mb", "ca-on", "ca-qc", "ca-atlantic", "ca-yt-nt"],
}
WAVE_SLUGS["conus"] = WAVE_SLUGS["conus-states"]
WAVE_SLUGS["us-all"] = WAVE_SLUGS["conus-states"] + ["us-hi", "us-ak-southcentral", "us-ak-southeast", "us-ak-interior-west", "us-ak-aleutians"]
WAVE_SLUGS["north-america"] = WAVE_SLUGS["us-all"] + WAVE_SLUGS["canada"]

if custom_raw:
    slugs = custom_raw
else:
    slugs = WAVE_SLUGS[wave]

def deg2num(lat_deg, lon_deg, zoom):
    lat_rad = math.radians(max(-85.0511, min(85.0511, lat_deg)))
    n = 2.0 ** zoom
    xtile = int((lon_deg + 180.0) / 360.0 * n)
    ytile = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)
    return (xtile, ytile)

def estimate_tiles(bbox, z_min, z_max):
    w, s, e, n = bbox
    total = 0
    for z in range(z_min, z_max + 1):
        x0, y1 = deg2num(s, w, z)
        x1, y0 = deg2num(n, e, z)
        total += (abs(x1 - x0) + 1) * (abs(y1 - y0) + 1)
    return total

rows = []
tot_tiles = 0
tot_gb = 0.0
tot_min = 0.0
est_rate_per_tile_s = 1.0 / max(1.0, max_rps)
avg_bytes_per_tile = 9200 if tile_format == "avif" else (12800 if taper_quality else 15500)
if gate_min_zoom is not None:
    avg_bytes_per_tile = int(avg_bytes_per_tile * 0.80)

for slug in slugs:
    reg = get_region(slug)
    t_count = estimate_tiles(reg.bbox, min_zoom, max_zoom)
    est_gb = round((t_count * avg_bytes_per_tile) / (1024 ** 3), 3)
    est_min = round((t_count * est_rate_per_tile_s) / 60.0, 1)
    zim_name = f"nosignal_imagery_{slug.replace('-', '_')}_z{max_zoom}_{release_month.replace('-imagery', '')}.zim"
    rows.append({
        "region": slug,
        "bbox": list(reg.bbox),
        "estimated_tiles": t_count,
        "estimated_zim_gb": est_gb,
        "estimated_minutes": est_min,
        "zim_filename": zim_name,
        "idx_filename": f"{zim_name}.idx",
        "machine_type": machine_tier,
    })
    tot_tiles += t_count
    tot_gb += est_gb
    tot_min += est_min

if sort_largest_first:
    rows.sort(key=lambda r: r["estimated_tiles"], reverse=True)

# Spot hourly rate estimate by machine tier
if "-2" in machine_tier:
    rate_low, rate_high = 0.02, 0.03
elif "-4" in machine_tier:
    rate_low, rate_high = 0.04, 0.06
else:
    rate_low, rate_high = 0.08, 0.12
cost_low = round((tot_min / 60.0) * rate_low, 2)
cost_high = round((tot_min / 60.0) * rate_high, 2)

plan = {
    "project_id": project_id,
    "wave": wave,
    "release_month": release_month,
    "min_zoom": min_zoom,
    "max_zoom": max_zoom,
    "split_zoom": split_zoom,
    "source_mode": source_mode,
    "tile_format": tile_format,
    "taper_quality": taper_quality,
    "entropy_gate_min_zoom": gate_min_zoom,
    "entropy_gate_std": gate_std,
    "max_rps": max_rps,
    "workers": workers,
    "max_parallel": max_parallel,
    "region_count": len(rows),
    "total_estimated_tiles": tot_tiles,
    "total_estimated_zim_gb": round(tot_gb, 3),
    "total_estimated_minutes_serial": round(tot_min, 1),
    "estimated_spot_cost_usd_range": [cost_low, cost_high],
    "regions": rows,
}
plan_path.write_text(json.dumps(plan, indent=2), encoding="utf-8")

print("=" * 108)
print(f"NoSignalMaps ImageryZIM GCP Spot Plan | wave={wave} | z{min_zoom}-z{max_zoom} | mode={source_mode} | fmt={tile_format} | rps={max_rps}/vm | parallel={max_parallel}")
print("=" * 108)
print(f"{'REGION':22s} {'BBOX [W,S,E,N]':32s} {'TILES':>10s} {'EST GB':>8s} {'EST MIN':>8s}  {'MACHINE'}")
print("-" * 108)
for r in rows:
    bb = "[" + ",".join(f"{v:.2f}" for v in r["bbox"]) + "]"
    print(f"{r['region']:22s} {bb:32s} {r['estimated_tiles']:>10d} {r['estimated_zim_gb']:>8.3f} {r['estimated_minutes']:>8.1f}  {r['machine_type']}")
print("-" * 108)
print(f"{'TOTAL':22s} {'':32s} {tot_tiles:>10d} {tot_gb:>8.3f} {tot_min:>8.1f}  ${cost_low:.2f}-${cost_high:.2f} Spot")
print("\n--- PLAN_JSON_BEGIN ---")
print(json.dumps(plan, indent=2))
print("--- PLAN_JSON_END ---")
PY

if [[ "${DRY_RUN}" -eq 1 ]]; then
  log "DRY RUN complete — zero GCP API calls made."
  exit 0
fi

# Live execution (only reached when --confirm-billable is set AND --dry-run is off)
if [[ -z "${PROJECT_ID}" || "${PROJECT_ID}" == "your-gcp-project-id" ]]; then
  echo "ERROR: Set --project <gcp-project-id> or GCP_PROJECT_ID." >&2
  exit 2
fi

WORKDIR="$(mktemp -d "${TMPDIR:-/tmp}/nosignal-imagery-fleet.XXXXXX")"
TARBALL="${WORKDIR}/terrazim_src.tar.gz"
CREATED_VMS_FILE="${WORKDIR}/created_vms.txt"
: > "${CREATED_VMS_FILE}"

cleanup() {
  if [[ -s "${CREATED_VMS_FILE}" ]]; then
    while read -r vm_name vm_zone; do
      [[ -z "${vm_name:-}" ]] && continue
      gcloud compute instances delete "${vm_name}" --zone="${vm_zone}" --project="${PROJECT_ID}" --quiet >/dev/null 2>&1 || true
    done < "${CREATED_VMS_FILE}"
  fi
  rm -rf "${WORKDIR}"
}
trap cleanup EXIT

log "Packaging repository source tarball..."
tar -C "${REPO_ROOT}" \
  --exclude='.git' \
  --exclude='.venv' \
  --exclude='node_modules' \
  --exclude='rust/*/target' \
  --exclude='dist' \
  --exclude='.gcp_reports' \
  -czf "${TARBALL}" \
  pyproject.toml terrazim scripts

log "Launching detached Spot fleet (${WAVE}, max_parallel=${MAX_PARALLEL}, max_rps=${MAX_RPS}/vm)..."

python3 - "${PLAN_JSON}" "${PROJECT_ID}" "${TARBALL}" "${WORKDIR}" "${CREATED_VMS_FILE}" "${RCLONE_REMOTE}" "${RELEASE_MONTH}" "${RCLONE_CONF_LOCAL}" "${FORCE_REBUILD}" "${CHECKPOINT_EVERY}" "${WEBP_QUALITY}" "${MAX_RUN_DURATION}" <<'PY'
import json
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

plan = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
project_id = sys.argv[2]
tarball = sys.argv[3]
workdir = Path(sys.argv[4])
created_vms_file = Path(sys.argv[5])
rclone_remote = sys.argv[6].rstrip("/")
release_month = sys.argv[7]
rclone_conf = sys.argv[8]
force_rebuild = bool(int(sys.argv[9]))
checkpoint_every = int(sys.argv[10])
webp_quality = int(sys.argv[11])
max_run_duration = sys.argv[12]

file_lock = threading.Lock()
zone_pool = [
    ("us-central1-a", "us-central1"),
    ("us-east4-a", "us-east4"),
    ("us-west1-a", "us-west1"),
    ("us-east1-b", "us-east1"),
    ("us-south1-a", "us-south1"),
    ("us-west4-a", "us-west4"),
    ("us-west2-a", "us-west2"),
    ("us-west3-a", "us-west3"),
    ("us-east5-a", "us-east5"),
    ("northamerica-northeast1-a", "northamerica-northeast1"),
    ("northamerica-northeast2-a", "northamerica-northeast2"),
    ("europe-west1-b", "europe-west1"),
    ("europe-west4-a", "europe-west4"),
    ("europe-north1-a", "europe-north1"),
]
machine_fallbacks = [plan["regions"][0]["machine_type"], "n2d-standard-4", "n2-standard-4", "e2-standard-4", "e2-standard-8"]
machine_fallbacks = list(dict.fromkeys(machine_fallbacks))

def remote_has_pair(slug, zim_name, idx_name):
    if force_rebuild or not Path(rclone_conf).exists():
        return False
    res = subprocess.run(
        ["rclone", "--config", rclone_conf, "lsf", "--files-only", f"{rclone_remote}/{release_month}/{slug}/"],
        check=False,
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        return False
    files = {ln.strip() for ln in res.stdout.splitlines() if ln.strip()}
    return (zim_name in files) and (idx_name in files)

def build_runner(slug, zim_name, idx_name, has_rclone):
    remote_dir = f"{rclone_remote}/{release_month}/{slug}"
    ckpt_root = (
        rclone_remote[: -len("/releases")] + "/checkpoints-imagery"
        if rclone_remote.endswith("/releases")
        else f"{rclone_remote}/checkpoints-imagery"
    )
    ckpt_remote = f"{ckpt_root}/{release_month}/{slug}"
    taper_flag = "--taper-quality" if plan["taper_quality"] else "--no-taper-quality"
    gate_flag = (
        f"--entropy-gate-min-zoom {plan['entropy_gate_min_zoom']} --entropy-gate-std {plan['entropy_gate_std']}"
        if plan["entropy_gate_min_zoom"] is not None
        else ""
    )
    return f"""#!/usr/bin/env bash
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
SLUG="{slug}"
ZIM_NAME="{zim_name}"
IDX_NAME="{idx_name}"
RCLONE_CFG="/root/rclone.conf"
WORK="/mnt/work"
mkdir -p "${{WORK}}/src" "${{WORK}}/out"

self_delete() {{
  TOKEN="$(curl -fsS -H 'Metadata-Flavor: Google' 'http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token' | python3 -c 'import sys,json; print(json.load(sys.stdin)["access_token"])' || true)"
  ZONE="$(curl -fsS -H 'Metadata-Flavor: Google' 'http://metadata.google.internal/computeMetadata/v1/instance/zone' | awk -F/ '{{print $NF}}' || true)"
  NAME="$(curl -fsS -H 'Metadata-Flavor: Google' 'http://metadata.google.internal/computeMetadata/v1/instance/name' || true)"
  PROJ="$(curl -fsS -H 'Metadata-Flavor: Google' 'http://metadata.google.internal/computeMetadata/v1/project/project-id' || true)"
  if [[ -n "${{TOKEN}}" && -n "${{ZONE}}" && -n "${{NAME}}" && -n "${{PROJ}}" ]]; then
    curl -fsS -X DELETE -H "Authorization: Bearer ${{TOKEN}}" \
      "https://compute.googleapis.com/compute/v1/projects/${{PROJ}}/zones/${{ZONE}}/instances/${{NAME}}" >/dev/null 2>&1 || true
  fi
}}
trap 'rc=$?; echo "[RUNNER] exit=${{rc}}"; if [[ -f /tmp/imagery_build.log && -f "${{RCLONE_CFG}}" ]]; then rclone --config "${{RCLONE_CFG}}" copy /tmp/imagery_build.log "{remote_dir}/" >/dev/null 2>&1 || true; fi; self_delete' EXIT

apt-get update -qq && apt-get install -y -qq python3 python3-venv python3-pip rclone curl libgdal-dev g++ >/dev/null
tar -xzf /tmp/terrazim_src.tar.gz -C "${{WORK}}/src"
python3 -m venv "${{WORK}}/venv"
"${{WORK}}/venv/bin/pip" install --quiet --upgrade pip
"${{WORK}}/venv/bin/pip" install --quiet --no-cache-dir -e "${{WORK}}/src"

if [[ "{int(has_rclone)}" -eq 1 && -f "${{RCLONE_CFG}}" ]]; then
  mkdir -p "${{WORK}}/ckpt_in"
  if rclone --config "${{RCLONE_CFG}}" copy "{ckpt_remote}/" "${{WORK}}/ckpt_in/" --include "*.tar" --transfers 4 >/dev/null 2>&1; then
    if [[ -f "${{WORK}}/ckpt_in/tiles_ckpt.tar" ]]; then
      tar -xf "${{WORK}}/ckpt_in/tiles_ckpt.tar" -C "${{WORK}}/out" >/dev/null 2>&1 || true
    fi
    for tf in $(ls -1 "${{WORK}}/ckpt_in/"ckpt_*.tar 2>/dev/null | sort); do
      tar -xf "${{tf}}" -C "${{WORK}}/out" >/dev/null 2>&1 || true
    done
    restored_n=$(find "${{WORK}}/out/tiles" -type f 2>/dev/null | wc -l || echo 0)
    echo "[RUNNER] Restored ${{restored_n}} checkpoint tiles from {ckpt_remote}/"
  fi
  rm -rf "${{WORK}}/ckpt_in"
fi
touch "${{WORK}}/.ckpt_marker"

# Background incremental delta checkpoint & status heartbeat every 15 minutes
sync_ckpt() {{
  while true; do
    sleep 900
    if [[ "{int(has_rclone)}" -eq 1 && -f "${{RCLONE_CFG}}" ]]; then
      touch "${{WORK}}/.ckpt_next"
      if [[ -d "${{WORK}}/out/tiles" ]]; then
        (cd "${{WORK}}/out" && find tiles -type f -newer "${{WORK}}/.ckpt_marker" > "${{WORK}}/.ckpt_files") || true
        if [[ -s "${{WORK}}/.ckpt_files" ]]; then
          ts="$(date -u +%Y%m%d_%H%M%S)"
          rc=0
          tar --warning=no-file-changed -cf "${{WORK}}/ckpt_${{ts}}.tar.tmp" -C "${{WORK}}/out" -T "${{WORK}}/.ckpt_files" >/dev/null 2>&1 || rc=$?
          if [[ "${{rc}}" -le 1 && -f "${{WORK}}/ckpt_${{ts}}.tar.tmp" ]]; then
            mv -f "${{WORK}}/ckpt_${{ts}}.tar.tmp" "${{WORK}}/ckpt_${{ts}}.tar"
            if rclone --config "${{RCLONE_CFG}}" copyto "${{WORK}}/ckpt_${{ts}}.tar" "{ckpt_remote}/ckpt_${{ts}}.tar" --drive-chunk-size 128M >/dev/null 2>&1; then
              mv -f "${{WORK}}/.ckpt_next" "${{WORK}}/.ckpt_marker"
            fi
            rm -f "${{WORK}}/ckpt_${{ts}}.tar"
          else
            rm -f "${{WORK}}/ckpt_${{ts}}.tar.tmp"
          fi
        else
          mv -f "${{WORK}}/.ckpt_next" "${{WORK}}/.ckpt_marker"
        fi
        rm -f "${{WORK}}/.ckpt_files"
      fi
      rclone --config "${{RCLONE_CFG}}" copy /tmp/imagery_build.log "{remote_dir}/" >/dev/null 2>&1 || true
    fi
  done
}}
sync_ckpt &
CKPT_PID=$!

echo "[RUNNER] Starting build-imagery-zim for ${{SLUG}}..."
"${{WORK}}/venv/bin/terrazim" build-imagery-zim "${{SLUG}}" \
  --dist-dir "${{WORK}}/out" \
  --zim-path "${{WORK}}/out/${{ZIM_NAME}}" \
  --min-zoom {plan['min_zoom']} \
  --max-zoom {plan['max_zoom']} \
  --split-zoom {plan['split_zoom']} \
  --source-mode {plan['source_mode']} \
  --format {plan['tile_format']} \
  --webp-quality {webp_quality} \
  {taper_flag} \
  {gate_flag} \
  --max-rps {plan['max_rps']} \
  --workers {plan['workers']} \
  --skip-existing \
  --emit-idx \
  --data-only | tee "${{WORK}}/out/build_result.json"

kill "${{CKPT_PID}}" >/dev/null 2>&1 || true

if [[ "{int(has_rclone)}" -eq 1 && -f "${{RCLONE_CFG}}" ]]; then
  rclone --config "${{RCLONE_CFG}}" copy "${{WORK}}/out/${{ZIM_NAME}}" "{remote_dir}/" --drive-chunk-size 128M || exit 1
  rclone --config "${{RCLONE_CFG}}" copy "${{WORK}}/out/${{IDX_NAME}}" "{remote_dir}/" || exit 1
  rclone --config "${{RCLONE_CFG}}" copy "${{WORK}}/out/build_result.json" "{remote_dir}/" || true
  rclone --config "${{RCLONE_CFG}}" purge "{ckpt_remote}" >/dev/null 2>&1 || true
fi
echo "[RUNNER] COMPLETE ${{SLUG}}"
"""

def brief_err(stderr):
    lines = [ln.strip() for ln in stderr.splitlines() if ln.strip()]
    return lines[-1][:180] if lines else "unknown error"

def run_region(reg, idx):
    slug = reg["region"]
    zim_name = reg["zim_filename"]
    idx_name = reg["idx_filename"]
    if remote_has_pair(slug, zim_name, idx_name):
        print(f"[FLEET] SKIP {slug}: already uploaded at {rclone_remote}/{release_month}/{slug}/", flush=True)
        return {"region": slug, "status": "skipped_existing", "zim": zim_name}

    has_rclone = Path(rclone_conf).exists()
    runner_local = workdir / f"run_{slug}.sh"
    runner_local.write_text(build_runner(slug, zim_name, idx_name, has_rclone), encoding="utf-8")

    for attempt in range(6):
        vm_name = None
        chosen_zone = None
        for round_i in range(3):
            for z_off in range(len(zone_pool)):
                zone, _region = zone_pool[(idx + z_off + attempt * 3 + round_i) % len(zone_pool)]
                for mtype in machine_fallbacks:
                    cand = f"nsm-img-{slug.replace('_', '-')[:26]}-{int(time.time())}-{attempt}{round_i}"
                    cmd = [
                        "gcloud", "compute", "instances", "create", cand,
                        f"--project={project_id}",
                        f"--zone={zone}",
                        f"--machine-type={mtype}",
                        "--provisioning-model=SPOT",
                        "--instance-termination-action=DELETE",
                        f"--max-run-duration={max_run_duration}",
                        "--boot-disk-size=100GB",
                        "--boot-disk-type=pd-balanced",
                        "--image-family=debian-12",
                        "--image-project=debian-cloud",
                        "--scopes=cloud-platform",
                    ]
                    print(f"[FLEET] Creating Spot VM {cand} ({mtype} @ {zone}) for {slug}...", flush=True)
                    res = subprocess.run(cmd, check=False, capture_output=True, text=True)
                    if res.returncode == 0:
                        vm_name, chosen_zone = cand, zone
                        break
                    print(f"[FLEET] {mtype} @ {zone} failed for {slug} ({brief_err(res.stderr)})", flush=True)
                if vm_name:
                    break
            if vm_name:
                break
            time.sleep(20)
        if not vm_name or not chosen_zone:
            raise RuntimeError(f"No Spot capacity for {slug}")

        with file_lock:
            with created_vms_file.open("a", encoding="utf-8") as fh:
                fh.write(f"{vm_name} {chosen_zone}\n")

        for s_try in range(8):
            scp = subprocess.run(
                ["gcloud", "compute", "scp", tarball, str(runner_local), f"{vm_name}:/tmp/", f"--zone={chosen_zone}", f"--project={project_id}"],
                check=False, capture_output=True, text=True,
            )
            if scp.returncode == 0:
                break
            if s_try == 7:
                raise RuntimeError(f"SCP failed to {vm_name}: {scp.stderr}")
            time.sleep(5)

        if has_rclone:
            subprocess.run(
                ["gcloud", "compute", "scp", rclone_conf, f"{vm_name}:/tmp/img_rclone.conf", f"--zone={chosen_zone}", f"--project={project_id}"],
                check=True,
            )

        launch_cmd = (
            f"if [[ -f /tmp/img_rclone.conf ]]; then "
            f"sudo install -m 600 -o root -g root /tmp/img_rclone.conf /root/rclone.conf && "
            f"rm -f /tmp/img_rclone.conf; fi && "
            f"chmod +x /tmp/run_{slug}.sh && "
            f"sudo systemd-run --unit=imagery-build --description='ImageryZIM {slug}' "
            f"/bin/bash -c 'bash /tmp/run_{slug}.sh > /tmp/imagery_build.log 2>&1' && "
            f"echo DETACHED_SYSTEMD=imagery-build"
        )
        subprocess.run(
            ["gcloud", "compute", "ssh", vm_name, f"--zone={chosen_zone}", f"--project={project_id}", "--ssh-flag=-T", f"--command={launch_cmd}"],
            check=True,
        )
        print(f"[FLEET] DETACHED {slug} on {vm_name} ({chosen_zone})", flush=True)

        t0 = time.monotonic()
        last_hb = t0
        while True:
            time.sleep(45)
            desc = subprocess.run(
                ["gcloud", "compute", "instances", "describe", vm_name, f"--zone={chosen_zone}", f"--project={project_id}", "--format=value(status)"],
                check=False, capture_output=True, text=True,
            )
            st_out = desc.stdout.strip()
            err_out = desc.stderr.strip()
            if desc.returncode != 0 and ("was not found" in err_out or "HTTPError 404" in err_out):
                print(f"[FLEET] VM_EXITED {slug}: {vm_name} self-deleted after {int(time.monotonic() - t0)}s", flush=True)
                break
            if st_out in ("TERMINATED", "STOPPED"):
                subprocess.run(["gcloud", "compute", "instances", "delete", vm_name, f"--zone={chosen_zone}", f"--project={project_id}", "--quiet"], check=False)
                break
            if time.monotonic() - last_hb >= 300:
                last_hb = time.monotonic()
                print(f"[FLEET] RUNNING {slug}: {vm_name} ({chosen_zone}) status={st_out} elapsed={int(time.monotonic() - t0)}s", flush=True)

        if remote_has_pair(slug, zim_name, idx_name) or not has_rclone:
            return {"region": slug, "vm": vm_name, "zone": chosen_zone, "status": "completed", "zim": zim_name}
        print(f"[FLEET] WARN {slug}: VM exited without {zim_name}+{idx_name} on remote (attempt {attempt + 1}/6)", flush=True)

    raise RuntimeError(f"Region {slug} failed to upload {zim_name}+{idx_name} after 6 attempts")

results = []
failed = []
with ThreadPoolExecutor(max_workers=min(plan["max_parallel"], max(1, len(plan["regions"])))) as pool:
    futs = {pool.submit(run_region, r, i): r["region"] for i, r in enumerate(plan["regions"])}
    for fut in as_completed(futs):
        slug = futs[fut]
        try:
            res = fut.result()
            results.append(res)
            print(f"[FLEET] DONE {slug}: {res}", flush=True)
        except Exception as exc:
            failed.append((slug, str(exc)))
            print(f"[FLEET] FAILED {slug}: {exc}", flush=True)

print(f"[FLEET] SUMMARY: succeeded={len(results)} failed={len(failed)} failed_regions={[s for s, _ in failed]}", flush=True)
if failed:
    sys.exit(1)
PY

log "Auditing for any surviving nsm-img-* VMs in ${PROJECT_ID}..."
SURVIVING="$(gcloud compute instances list --project="${PROJECT_ID}" --filter="name~nsm-img" --format="value(name)" 2>/dev/null || true)"
if [[ -n "${SURVIVING}" ]]; then
  log "WARNING: Surviving VMs detected: ${SURVIVING}"
else
  log "VM AUDIT CLEAN: Zero surviving nsm-img-* instances (\$0/hr idle)."
fi
