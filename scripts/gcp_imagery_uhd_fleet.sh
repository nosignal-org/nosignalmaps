#!/usr/bin/env bash
# ==============================================================================
# NoSignalMaps Full-US Preset B ImageryZIM Multi-Region GCP Spot Fleet Orchestrator
#
# STRICT US-ONLY POLICY:
#   Allows ONLY US GCP regions:
#     us-east4, us-south1, us-central1, us-east5, us-east1,
#     us-west1, us-west2, us-west3, us-west4
#   Hard-rejects ANY non-US / europe-* / asia-* zone or region!
#
# Live Quota-Aware Scheduler:
#   Probes `gcloud compute regions describe` before provisioning and maintains
#   per-region PREEMPTIBLE_CPUS (>= 8 vCPU safety buffer), IN_USE_ADDRESSES
#   (>= 1 IP safety buffer), and E2_CPUS (for e2-* tiers) reservation locks so
#   active `marinezim-build-*` VMs are NEVER starved or collided with.
#
# STRICT COST GUARDRAIL:
#   Default-safe `--dry-run` prints a deterministic JSON plan with ZERO cloud
#   calls. Live execution requires explicit `--confirm-billable` (without
#   `--dry-run`).
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
PYTHON_BIN="${TERRAZIM_PYTHON:-${REPO_ROOT}/.venv/bin/python}"
if [[ ! -x "${PYTHON_BIN}" ]]; then
  _git_common="$(git -C "${REPO_ROOT}" rev-parse --git-common-dir 2>/dev/null || true)"
  if [[ -n "${_git_common}" ]]; then
    _main_root="$(cd "${REPO_ROOT}" && cd "${_git_common}/.." 2>/dev/null && pwd || true)"
    if [[ -n "${_main_root}" && -x "${_main_root}/.venv/bin/python" ]]; then
      PYTHON_BIN="${_main_root}/.venv/bin/python"
    fi
  fi
fi
if [[ ! -x "${PYTHON_BIN}" ]]; then
  PYTHON_BIN="$(command -v python3)"
fi

# Strictly US-only allowlist in lowest-RTT priority order
US_ALLOWED_REGIONS=(
  "us-east4"
  "us-south1"
  "us-central1"
  "us-east5"
  "us-east1"
  "us-west1"
  "us-west2"
  "us-west3"
  "us-west4"
)

PROJECT_ID="${GCP_PROJECT_ID:-${GCP_PROJECT:-your-gcp-project-id}}"
WAVE="all"
REGIONS_FILTER=""
RELEASE_DIR="gdrive:TerraZIM/releases/2026-12-imagery-uhd"
TILE_FORMAT="webp"
TAPER_QUALITY=1
WEBP_QUALITY="72"
MAX_WORKERS="4"
PREFETCH_WORKERS="16"
MAX_PARALLEL="36"
STAGGER_SECONDS="5"
MACHINE_TYPE="e2-standard-4"
MACHINE_FALLBACKS=("e2-standard-4" "e2-standard-2" "n2d-standard-4" "n2-standard-4")
BOOT_DISK_GB="60"
MAX_RUN_DURATION="86400s"
MAX_RETRIES="4"
CPU_SAFETY_BUFFER="8"
IP_SAFETY_BUFFER="1"
VERSION_TAG="2026-12"
RCLONE_CONF_LOCAL="${HOME}/.config/rclone/rclone.conf"
CUSTOM_ZONES=()
DRY_RUN=0
CONFIRM_BILLABLE=0
FORCE_REBUILD=0

log() { printf '[IMG-UHD-FLEET %s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }
err() { printf '[IMG-UHD-FLEET %s] ERROR: %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }

usage() {
  cat <<EOF
Usage: $(basename "$0") [OPTIONS]

Options:
  --wave <coastal|land|all>      Region wave to build (default: ${WAVE})
  --regions <slug1,slug2,...>    Comma-separated region slugs subset
  --release-dir <rclone-path>    Release destination (default: ${RELEASE_DIR})
  --max-parallel <N>             Max concurrent Spot VMs (default: ${MAX_PARALLEL})
  --stagger-seconds <N>          Staggered launch jitter between VMs (default: ${STAGGER_SECONDS})
  --machine-type <type>          Default Spot machine type (default: ${MACHINE_TYPE})
  --zones <z1,z2,...>            Optional US-only candidate zones override
  --boot-disk-gb <N>             Boot disk size GB, pd-balanced (default: ${BOOT_DISK_GB})
  --max-run-duration <dur>       Spot VM max run duration (default: ${MAX_RUN_DURATION})
  --max-retries <N>              Max Spot preemption retries per region (default: ${MAX_RETRIES})
  --format <webp|avif>           Tile encoding format (default: ${TILE_FORMAT})
  --taper-quality                Enable zoom quality tapering 80->72->65 (default: on)
  --no-taper-quality             Disable zoom quality tapering
  --webp-quality <N>             Base WebP quality (default: ${WEBP_QUALITY})
  --max-workers <N>              Local tile render workers per VM (default: ${MAX_WORKERS})
  --prefetch-workers <N>         HTTP COG prefetch workers per VM (default: ${PREFETCH_WORKERS})
  --version-tag <YYYY-MM>        Version tag embedded in output filenames (default: ${VERSION_TAG})
  --project <id>                 GCP project ID (default: GCP_PROJECT_ID / placeholder)
  --force-rebuild                Ignore completed remote regions and checkpoints
  --dry-run                      Print JSON plan and exit 0 with ZERO cloud calls
  --confirm-billable             REQUIRED (without --dry-run) to launch billable Spot VMs
  -h, --help                     Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --wave) WAVE="${2:?Missing value for --wave}"; shift 2 ;;
    --regions) REGIONS_FILTER="${2:?Missing value for --regions}"; shift 2 ;;
    --release-dir) RELEASE_DIR="${2:?Missing value for --release-dir}"; shift 2 ;;
    --max-parallel) MAX_PARALLEL="${2:?Missing value for --max-parallel}"; shift 2 ;;
    --stagger-seconds) STAGGER_SECONDS="${2:?Missing value for --stagger-seconds}"; shift 2 ;;
    --machine-type) MACHINE_TYPE="${2:?Missing value for --machine-type}"; shift 2 ;;
    --zones) IFS=',' read -r -a CUSTOM_ZONES <<< "${2:?Missing value for --zones}"; shift 2 ;;
    --boot-disk-gb) BOOT_DISK_GB="${2:?Missing value for --boot-disk-gb}"; shift 2 ;;
    --max-run-duration) MAX_RUN_DURATION="${2:?Missing value for --max-run-duration}"; shift 2 ;;
    --max-retries) MAX_RETRIES="${2:?Missing value for --max-retries}"; shift 2 ;;
    --format) TILE_FORMAT="${2:?Missing value for --format}"; shift 2 ;;
    --taper-quality) TAPER_QUALITY=1; shift ;;
    --no-taper-quality) TAPER_QUALITY=0; shift ;;
    --webp-quality) WEBP_QUALITY="${2:?Missing value for --webp-quality}"; shift 2 ;;
    --max-workers|--workers) MAX_WORKERS="${2:?Missing value for --max-workers}"; shift 2 ;;
    --prefetch-workers) PREFETCH_WORKERS="${2:?Missing value for --prefetch-workers}"; shift 2 ;;
    --version-tag) VERSION_TAG="${2:?Missing value for --version-tag}"; shift 2 ;;
    --project) PROJECT_ID="${2:?Missing value for --project}"; shift 2 ;;
    --force-rebuild) FORCE_REBUILD=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    --confirm-billable) CONFIRM_BILLABLE=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) err "Unknown argument: $1"; usage >&2; exit 2 ;;
  esac
done

case "${WAVE}" in
  coastal|land|all) ;;
  *) err "Invalid --wave '${WAVE}'. Expected coastal, land, or all."; exit 2 ;;
esac

case "${TILE_FORMAT}" in
  webp|avif) ;;
  *) err "Invalid --format '${TILE_FORMAT}'. Expected webp or avif."; exit 2 ;;
esac

# Validate machine type vCPU count for live quota math
vcpus_for_machine() {
  case "$1" in
    e2-standard-4|n2d-standard-4|n2-standard-4) echo 4 ;;
    e2-standard-2) echo 2 ;;
    *)
      local tail="${1##*-}"
      if [[ "${tail}" =~ ^[0-9]+$ ]]; then
        echo "${tail}"
      else
        echo 4
      fi
      ;;
  esac
}

is_e2_machine() {
  [[ "$1" == e2-* ]]
}

case "${MACHINE_TYPE}" in
  e2-standard-4|e2-standard-2|n2d-standard-4|n2-standard-4) ;;
  *)
    err "Unsupported --machine-type '${MACHINE_TYPE}'. Allowed: e2-standard-4, e2-standard-2, n2d-standard-4, n2-standard-4."
    exit 2
    ;;
esac

# Strict US-only allowlist validator (hard-rejects europe-*, asia-*, etc.)
is_us_allowed_region() {
  local reg="$1"
  for allowed in "${US_ALLOWED_REGIONS[@]}"; do
    if [[ "${reg}" == "${allowed}" ]]; then
      return 0
    fi
  done
  return 1
}

zone_to_region() {
  local z="$1"
  echo "${z%-*}"
}

validate_us_zone() {
  local z="$1"
  local reg
  reg="$(zone_to_region "${z}")"
  if [[ ! "${z}" =~ ^us-(east1|east4|east5|south1|central1|west1|west2|west3|west4)-[a-z]$ ]]; then
    err "US-ONLY POLICY VIOLATION: Zone '${z}' (region '${reg}') is FORBIDDEN. Allowed US regions: ${US_ALLOWED_REGIONS[*]}"
    exit 2
  fi
  if ! is_us_allowed_region "${reg}"; then
    err "US-ONLY POLICY VIOLATION: Region '${reg}' is not in the US allowlist: ${US_ALLOWED_REGIONS[*]}"
    exit 2
  fi
}

# Build validated candidate zones list
CANDIDATE_ZONES=()
if [[ "${#CUSTOM_ZONES[@]}" -gt 0 ]]; then
  for z in "${CUSTOM_ZONES[@]}"; do
    z_trim="${z//[[:space:]]/}"
    [[ -z "${z_trim}" ]] && continue
    validate_us_zone "${z_trim}"
    CANDIDATE_ZONES+=("${z_trim}")
  done
  if [[ "${#CANDIDATE_ZONES[@]}" -eq 0 ]]; then
    err "No valid US candidate zones supplied via --zones."
    exit 2
  fi
else
  for reg in "${US_ALLOWED_REGIONS[@]}"; do
    case "${reg}" in
      us-east4)    CANDIDATE_ZONES+=("us-east4-a" "us-east4-b" "us-east4-c") ;;
      us-south1)   CANDIDATE_ZONES+=("us-south1-a" "us-south1-b" "us-south1-c") ;;
      us-central1) CANDIDATE_ZONES+=("us-central1-a" "us-central1-b" "us-central1-c") ;;
      us-east5)    CANDIDATE_ZONES+=("us-east5-a" "us-east5-b" "us-east5-c") ;;
      us-east1)    CANDIDATE_ZONES+=("us-east1-b" "us-east1-c" "us-east1-d") ;;
      us-west1)    CANDIDATE_ZONES+=("us-west1-a" "us-west1-b" "us-west1-c") ;;
      us-west2)    CANDIDATE_ZONES+=("us-west2-a" "us-west2-b" "us-west2-c") ;;
      us-west3)    CANDIDATE_ZONES+=("us-west3-a" "us-west3-b" "us-west3-c") ;;
      us-west4)    CANDIDATE_ZONES+=("us-west4-a" "us-west4-b" "us-west4-c") ;;
    esac
  done
fi

# Double-check every candidate zone against US-only guardrail
for z in "${CANDIDATE_ZONES[@]}"; do
  validate_us_zone "${z}"
done

# Enforce billable guardrail AFTER argument/zone validation
if [[ "${DRY_RUN}" -eq 0 && "${CONFIRM_BILLABLE}" -ne 1 ]]; then
  err "Live GCP Spot Fleet launch is billable and blocked by default."
  err "Pass --dry-run for a zero-cloud-call plan, or --confirm-billable to launch."
  exit 2
fi

# Build deterministic job matrix from Python region registry (ZERO cloud calls!)
JOBS_JSON="$("${PYTHON_BIN}" - "${REPO_ROOT}" "${WAVE}" "${REGIONS_FILTER}" <<'PY'
import json, sys
from pathlib import Path

sys.path.insert(0, str(Path(sys.argv[1])))
from terrazim.fetch.us_imagery_masks import COASTAL_UHD_REGIONS, LAND_UHD_REGIONS

wave = sys.argv[2].strip().lower()
raw_filter = [s.strip() for s in sys.argv[3].split(",") if s.strip()]

pool = []
if wave in ("coastal", "all"):
    pool.extend(COASTAL_UHD_REGIONS)
if wave in ("land", "all"):
    pool.extend(LAND_UHD_REGIONS)

if raw_filter:
    filter_set = set(raw_filter)
    selected = [r for r in pool if r.slug in filter_set]
    found = {r.slug for r in selected}
    missing = sorted(filter_set - found)
    if missing:
        raise SystemExit(f"ERROR: Unknown region slug(s) for wave={wave}: {', '.join(missing)}")
else:
    selected = pool

jobs = [
    {
        "kind": r.kind,
        "slug": r.slug,
        "title": r.title,
        "job_id": f"{r.kind}-{r.slug}",
        "filename_prefix": r.filename_prefix,
        "layer_type": r.layer_type,
        "priority_rank": r.priority_rank,
    }
    for r in selected
]
print(json.dumps(jobs))
PY
)"

JOB_COUNT="$("${PYTHON_BIN}" -c 'import json,sys; print(len(json.loads(sys.argv[1])))' "${JOBS_JSON}")"
if [[ "${JOB_COUNT}" -eq 0 ]]; then
  err "No jobs matched --wave=${WAVE} --regions='${REGIONS_FILTER}'."
  exit 2
fi

# Build machine fallback order starting with requested MACHINE_TYPE
MACHINE_ORDER=("${MACHINE_TYPE}")
for alt in "${MACHINE_FALLBACKS[@]}"; do
  [[ "${alt}" != "${MACHINE_TYPE}" ]] && MACHINE_ORDER+=("${alt}")
done

TAPER_FLAG="--taper-quality"
[[ "${TAPER_QUALITY}" -eq 0 ]] && TAPER_FLAG="--no-taper-quality"

PLAN_JSON="$("${PYTHON_BIN}" - "${PROJECT_ID}" "${WAVE}" "${RELEASE_DIR}" "${VERSION_TAG}" "${TILE_FORMAT}" "${TAPER_QUALITY}" "${WEBP_QUALITY}" "${MAX_WORKERS}" "${PREFETCH_WORKERS}" "${MAX_PARALLEL}" "${STAGGER_SECONDS}" "${MACHINE_TYPE}" "${BOOT_DISK_GB}" "${MAX_RUN_DURATION}" "${MAX_RETRIES}" "${CPU_SAFETY_BUFFER}" "${IP_SAFETY_BUFFER}" "${JOBS_JSON}" "${US_ALLOWED_REGIONS[*]}" "${CANDIDATE_ZONES[*]}" "${MACHINE_ORDER[*]}" <<'PY'
import json, sys

(
    project_id, wave, release_dir, version_tag, tile_format, taper_raw,
    webp_quality, max_workers, prefetch_workers, max_parallel, stagger_seconds, machine_type, boot_disk_gb,
    max_run_duration, max_retries, cpu_buf, ip_buf, jobs_raw,
    allowed_regions_raw, cand_zones_raw, machine_order_raw
) = sys.argv[1:]

jobs = json.loads(jobs_raw)
for j in jobs:
    j["remote_dir"] = f"{release_dir.rstrip('/')}/{j['job_id']}"
    j["ckpt_dir"] = f"{release_dir.rstrip('/')}/checkpoints/{j['job_id']}"

plan = {
    "schema": "terrazim.imagery-uhd-fleet-plan.v1",
    "project_id": project_id,
    "us_only_policy": True,
    "allowed_regions": allowed_regions_raw.split(),
    "candidate_zones": cand_zones_raw.split(),
    "wave": wave,
    "job_count": len(jobs),
    "max_parallel": int(max_parallel),
    "stagger_seconds": int(stagger_seconds),
    "machine_type": machine_type,
    "machine_fallbacks": machine_order_raw.split(),
    "boot_disk_gb": int(boot_disk_gb),
    "boot_disk_type": "pd-balanced",
    "max_run_duration": max_run_duration,
    "max_retries": int(max_retries),
    "quota_safety_buffers": {
        "preemptible_cpus": int(cpu_buf),
        "in_use_addresses": int(ip_buf),
        "e2_cpus_tracked": True,
    },
    "tile_format": tile_format,
    "taper_quality": taper_raw == "1",
    "webp_quality": int(webp_quality),
    "max_workers": int(max_workers),
    "prefetch_workers": int(prefetch_workers),
    "version_tag": version_tag,
    "release_dir": release_dir.rstrip("/"),
    "rclone_config_remote_path": "/root/rclone.conf",
    "systemd_unit": "imagery-uhd-region",
    "jobs": jobs,
}
print(json.dumps(plan, indent=2))
PY
)"

echo "=== NoSignalMaps Full-US Preset B ImageryZIM Spot Fleet Plan ==="
echo "  Project:       ${PROJECT_ID}"
echo "  Policy:        US-ONLY (${US_ALLOWED_REGIONS[*]})"
echo "  Wave / Jobs:   ${WAVE} (${JOB_COUNT} regions, max_parallel=${MAX_PARALLEL})"
echo "  Machine:       ${MACHINE_TYPE} Spot (fallbacks: ${MACHINE_ORDER[*]})"
echo "  Disk / Run:    ${BOOT_DISK_GB}GB pd-balanced, max-run-duration=${MAX_RUN_DURATION}, retries=${MAX_RETRIES}"
echo "  Release Dir:   ${RELEASE_DIR}"
echo "--- PLAN_JSON_BEGIN ---"
echo "${PLAN_JSON}"
echo "--- PLAN_JSON_END ---"

if [[ "${DRY_RUN}" -eq 1 ]]; then
  log "DRY RUN COMPLETE (zero cloud calls made)."
  exit 0
fi

# ==============================================================================
# Live Billable Execution Path (requires --confirm-billable)
# ==============================================================================
if [[ "${PROJECT_ID}" == "your-gcp-project-id" || -z "${PROJECT_ID}" ]]; then
  err "Set --project <id> or GCP_PROJECT_ID before launching live Spot VMs."
  exit 2
fi

if [[ ! -f "${RCLONE_CONF_LOCAL}" ]]; then
  err "Local rclone config not found at ${RCLONE_CONF_LOCAL}; refusing to launch live fleet without upload creds."
  exit 1
fi

WORKDIR="$(mktemp -d "${TMPDIR:-/tmp}/terrazim-uhd-fleet.XXXXXX")"
LOCK_DIR="${WORKDIR}/quota_locks"
STATE_DIR="${WORKDIR}/state"
mkdir -p "${LOCK_DIR}" "${STATE_DIR}"

cleanup_workdir() {
  rm -rf "${WORKDIR}"
}
trap cleanup_workdir EXIT

TARBALL="${WORKDIR}/terrazim_src.tar.gz"
log "Packing lean source tarball from ${REPO_ROOT}..."
tar -czf "${TARBALL}" -C "${REPO_ROOT}" pyproject.toml terrazim

# Check whether remote already holds a complete verified region (manifest.json + .zim + .zim.idx)
remote_has_complete_region() {
  local remote_dir="$1"
  local listing
  listing="$(rclone --config "${RCLONE_CONF_LOCAL}" lsf "${remote_dir}/" 2>/dev/null || true)"
  [[ -z "${listing}" ]] && return 1
  local has_manifest=0 has_zim=0 has_idx=0
  echo "${listing}" | grep -qx "manifest.json" && has_manifest=1
  echo "${listing}" | grep -qE '\.zim$' && has_zim=1
  echo "${listing}" | grep -qE '\.zim\.idx$' && has_idx=1
  [[ "${has_manifest}" -eq 1 && "${has_zim}" -eq 1 && "${has_idx}" -eq 1 ]]
}

# Atomically reserve/release per-region quota slots (PREEMPTIBLE_CPUS, IN_USE_ADDRESSES, E2_CPUS)
acquire_region_quota() {
  local reg="$1"
  local need_cpu="$2"
  local is_e2="${3:-0}"
  local res_file="${LOCK_DIR}/${reg}.reserved"
  local ok=1

  # Atomic mkdir-based mutex (portable on both macOS and Linux)
  local mtx="${LOCK_DIR}/${reg}.mtx"
  local spins=0
  while ! mkdir "${mtx}" 2>/dev/null; do
    spins=$((spins + 1))
    [[ "${spins}" -gt 100 ]] && return 1
    sleep 0.1
  done

  local r_cpus=0 r_ips=0 r_e2=0
  if [[ -f "${res_file}" ]]; then
    read -r r_cpus r_ips r_e2 < "${res_file}" || true
    r_e2="${r_e2:-0}"
  fi

  local desc_json=""
  desc_json="$(gcloud compute regions describe "${reg}" --project="${PROJECT_ID}" --format=json 2>/dev/null || true)"
  if [[ -n "${desc_json}" ]]; then
    if "${PYTHON_BIN}" - "${desc_json}" "${need_cpu}" "${is_e2}" "${CPU_SAFETY_BUFFER}" "${IP_SAFETY_BUFFER}" "${r_cpus}" "${r_ips}" "${r_e2}" <<'PY'
import json, sys
data = json.loads(sys.argv[1])
need_cpu = int(sys.argv[2])
is_e2 = int(sys.argv[3]) == 1
cpu_buf = int(sys.argv[4])
ip_buf = int(sys.argv[5])
r_cpus = int(sys.argv[6])
r_ips = int(sys.argv[7])
r_e2 = int(sys.argv[8])
quotas = {q.get("metric"): q for q in (data.get("quotas") or [])}
p_cpu = quotas.get("PREEMPTIBLE_CPUS") or {}
ips = quotas.get("IN_USE_ADDRESSES") or {}
avail_cpu = float(p_cpu.get("limit", 0)) - float(p_cpu.get("usage", 0)) - r_cpus
avail_ip = float(ips.get("limit", 0)) - float(ips.get("usage", 0)) - r_ips
if not (avail_cpu - need_cpu >= cpu_buf and avail_ip - 1 >= ip_buf):
    sys.exit(1)
if is_e2 and "E2_CPUS" in quotas:
    e2_q = quotas["E2_CPUS"]
    avail_e2 = float(e2_q.get("limit", 0)) - float(e2_q.get("usage", 0)) - r_e2
    if avail_e2 - need_cpu < 0:
        sys.exit(1)
sys.exit(0)
PY
    then
      local n_e2="${r_e2}"
      [[ "${is_e2}" -eq 1 ]] && n_e2=$((r_e2 + need_cpu))
      echo "$((r_cpus + need_cpu)) $((r_ips + 1)) ${n_e2}" > "${res_file}"
      ok=0
    fi
  fi

  rmdir "${mtx}" 2>/dev/null || true
  return "${ok}"
}

release_region_quota() {
  local reg="$1"
  local rel_cpu="$2"
  local is_e2="${3:-0}"
  local res_file="${LOCK_DIR}/${reg}.reserved"
  local mtx="${LOCK_DIR}/${reg}.mtx"
  local spins=0
  while ! mkdir "${mtx}" 2>/dev/null; do
    spins=$((spins + 1))
    [[ "${spins}" -gt 100 ]] && return 0
    sleep 0.1
  done
  local r_cpus=0 r_ips=0 r_e2=0
  if [[ -f "${res_file}" ]]; then
    read -r r_cpus r_ips r_e2 < "${res_file}" || true
    r_e2="${r_e2:-0}"
  fi
  local n_cpus=$((r_cpus - rel_cpu))
  local n_ips=$((r_ips - 1))
  local n_e2="${r_e2}"
  [[ "${is_e2}" -eq 1 ]] && n_e2=$((r_e2 - rel_cpu))
  [[ "${n_cpus}" -lt 0 ]] && n_cpus=0
  [[ "${n_ips}" -lt 0 ]] && n_ips=0
  [[ "${n_e2}" -lt 0 ]] && n_e2=0
  echo "${n_cpus} ${n_ips} ${n_e2}" > "${res_file}"
  rmdir "${mtx}" 2>/dev/null || true
}

build_region_runner_script() {
  local dest="$1"
  local kind="$2"
  local slug="$3"
  local remote_dir="$4"
  local ckpt_dir="$5"
  local force_flag="$6"

  cat > "${dest}" <<RUNNER_EOF
#!/usr/bin/env bash
set -euo pipefail

WORK="/mnt/imagery-uhd"
mkdir -p "\${WORK}/src" "\${WORK}/work" "\${WORK}/dist" "\${WORK}/masks"
RCLONE_CFG="/root/rclone.conf"
RCLONE_UPLOAD_FLAGS="--drive-chunk-size 128M --retries 15 --low-level-retries 30 --retries-sleep 15s"
STAGE="init"
CKPT_PID=""

self_delete() {
  local rc=\$?
  if [[ -n "\${CKPT_PID}" ]]; then
    kill "\${CKPT_PID}" >/dev/null 2>&1 || true
  fi
  local token proj zone inst del_http="000" del_ok=0
  token="\$(curl -sS --max-time 10 -H 'Metadata-Flavor: Google' 'http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token' | python3 -c 'import sys,json; print(json.load(sys.stdin).get("access_token",""))' 2>/tmp/self_delete_tok.err || true)"
  proj="\$(curl -sS --max-time 10 -H 'Metadata-Flavor: Google' 'http://metadata.google.internal/computeMetadata/v1/project/project-id' 2>/dev/null || true)"
  zone="\$(curl -sS --max-time 10 -H 'Metadata-Flavor: Google' 'http://metadata.google.internal/computeMetadata/v1/instance/zone' 2>/dev/null | awk -F/ '{print \$NF}' || true)"
  inst="\$(curl -sS --max-time 10 -H 'Metadata-Flavor: Google' 'http://metadata.google.internal/computeMetadata/v1/instance/name' 2>/dev/null || true)"

  echo "[SELF_DELETE] kind=${kind} slug=${slug} rc=\${rc} stage=\${STAGE} proj=\${proj} zone=\${zone} inst=\${inst} token_len=\${#token}" | tee -a /tmp/region_build.log
  if [[ -f "\${RCLONE_CFG}" ]]; then
    printf '{"kind":"%s","region":"%s","rc":%d,"stage":"%s","token_len":%d}\n' "${kind}" "${slug}" "\${rc}" "\${STAGE}" "\${#token}" > /tmp/region_status.json
    rclone --config "\${RCLONE_CFG}" copy /tmp/region_status.json "${remote_dir}/" >/dev/null 2>&1 || true
    rclone --config "\${RCLONE_CFG}" copy /tmp/region_build.log "${remote_dir}/" >/dev/null 2>&1 || true
    if [[ "\${rc}" -ne 0 && -d "\${WORK}/work" ]]; then
      rclone --config "\${RCLONE_CFG}" copy "\${WORK}/work" "${ckpt_dir}/" \
        --include "chunks_*/*.tar" --include "build_result_*.json" \
        --drive-chunk-size 128M --retries 5 --low-level-retries 10 >/dev/null 2>&1 || true
    fi
  fi

  if [[ -n "\${token}" && -n "\${proj}" && -n "\${zone}" && -n "\${inst}" ]]; then
    del_http="\$(curl -sS --max-time 20 -o /tmp/self_delete_resp.txt -w "%{http_code}" -X DELETE \
      -H "Authorization: Bearer \${token}" \
      "https://compute.googleapis.com/compute/v1/projects/\${proj}/zones/\${zone}/instances/\${inst}" || echo "000")"
    echo "[SELF_DELETE] DELETE HTTP \${del_http}" | tee -a /tmp/region_build.log
    if [[ "\${del_http}" == "200" || "\${del_http}" == "204" ]]; then
      del_ok=1
    fi
  fi

  if [[ -f "\${RCLONE_CFG}" ]]; then
    rclone --config "\${RCLONE_CFG}" copy /tmp/region_build.log "${remote_dir}/" >/dev/null 2>&1 || true
  fi
  rm -f "\${RCLONE_CFG}"

  if [[ "\${del_ok}" -ne 1 ]]; then
    echo "[SELF_DELETE] Falling back to shutdown -h now" | tee -a /tmp/region_build.log
    shutdown -h now || poweroff -f || true
  fi
  exit "\${rc}"
}
trap self_delete EXIT

on_preempt() {
  echo "[RUNNER] Preemption signal during stage=\${STAGE}; flushing checkpoints..."
  if [[ -f "\${RCLONE_CFG}" && -d "\${WORK}/work" ]]; then
    rclone --config "\${RCLONE_CFG}" copy "\${WORK}/work" "${ckpt_dir}/" \
      --include "chunks_*/*.tar" --include "build_result_*.json" \
      --drive-chunk-size 128M --retries 5 --low-level-retries 10 >/dev/null 2>&1 || true
  fi
  exit 143
}
trap on_preempt TERM INT

if [[ ! -f "\${RCLONE_CFG}" ]]; then
  echo "[RUNNER] ERROR: Missing \${RCLONE_CFG}; failing fast."
  exit 1
fi

STAGE="deps"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3-venv python3-pip gdal-bin libgdal-dev rclone curl jq tar >/dev/null
tar -xzf /tmp/terrazim_src.tar.gz -C "\${WORK}/src"
python3 -m venv "\${WORK}/venv"
"\${WORK}/venv/bin/pip" install --quiet --upgrade pip
"\${WORK}/venv/bin/pip" install --quiet -e "\${WORK}/src"

if [[ "${force_flag}" -eq 0 ]]; then
  STAGE="pull_checkpoints"
  rclone --config "\${RCLONE_CFG}" copy "${ckpt_dir}/" "\${WORK}/work/" \
    --include "chunks_*/*.tar" --include "build_result_*.json" --transfers 8 >/dev/null 2>&1 || true
fi

sync_checkpoints() {
  while true; do
    sleep 180
    if [[ -f "\${RCLONE_CFG}" && -d "\${WORK}/work" ]]; then
      rclone --config "\${RCLONE_CFG}" copy "\${WORK}/work" "${ckpt_dir}/" \
        --include "chunks_*/*.tar" --include "build_result_*.json" \
        --drive-chunk-size 128M --retries 5 --low-level-retries 10 --transfers 2 >/dev/null 2>&1 || true
      rclone --config "\${RCLONE_CFG}" copy /tmp/region_build.log "${remote_dir}/" >/dev/null 2>&1 || true
    fi
  done
}
sync_checkpoints &
CKPT_PID=\$!

STAGE="build_region"
"\${WORK}/venv/bin/terrazim" build-imagery-uhd-region \
  --kind "${kind}" \
  --region "${slug}" \
  --format "${TILE_FORMAT}" \
  ${TAPER_FLAG} \
  --webp-quality "${WEBP_QUALITY}" \
  --mask-cache-dir "\${WORK}/masks" \
  --work-dir "\${WORK}/work" \
  --dist-dir "\${WORK}/dist" \
  --max-workers "${MAX_WORKERS}" \
  --prefetch-workers "${PREFETCH_WORKERS}" \
  --version-tag "${VERSION_TAG}" \
  --skip-existing

kill "\${CKPT_PID}" >/dev/null 2>&1 || true
CKPT_PID=""

STAGE="upload"
rclone --config "\${RCLONE_CFG}" copy "\${WORK}/dist/" "${remote_dir}/" \
  --include "*.zim.idx" \${RCLONE_UPLOAD_FLAGS}
rclone --config "\${RCLONE_CFG}" copy "\${WORK}/dist/" "${remote_dir}/" \
  --include "*.zim" --include "manifest.json" \${RCLONE_UPLOAD_FLAGS}
rclone --config "\${RCLONE_CFG}" copy "\${WORK}/work/" "${remote_dir}/" \
  --include "build_result_*.json" --drive-chunk-size 128M --retries 5 || true
rclone --config "\${RCLONE_CFG}" purge "${ckpt_dir}" >/dev/null 2>&1 || true
STAGE="done"
echo "[RUNNER] REGION COMPLETE ${kind}-${slug}"
RUNNER_EOF
}

run_single_region_job() {
  local kind="$1"
  local slug="$2"
  local job_id="${kind}-${slug}"
  local remote_dir="${RELEASE_DIR%/}/${job_id}"
  local ckpt_dir="${RELEASE_DIR%/}/checkpoints/${job_id}"
  local safe_id="${job_id//[^a-zA-Z0-9-]/-}"

  if [[ "${FORCE_REBUILD}" -eq 0 ]] && remote_has_complete_region "${remote_dir}"; then
    log "SKIP ${job_id}: already complete at ${remote_dir}/"
    echo "skipped" > "${STATE_DIR}/${job_id}.status"
    return 0
  fi

  local runner_script="${WORKDIR}/run_${job_id}.sh"
  build_region_runner_script "${runner_script}" "${kind}" "${slug}" "${remote_dir}" "${ckpt_dir}" "${FORCE_REBUILD}"

  local attempt=0
  while [[ "${attempt}" -le "${MAX_RETRIES}" ]]; do
    attempt=$((attempt + 1))
    local vm_name="" chosen_zone="" chosen_region="" chosen_cpu=4 chosen_e2=0
    for zone in "${CANDIDATE_ZONES[@]}"; do
      validate_us_zone "${zone}"
      local reg
      reg="$(zone_to_region "${zone}")"
      for mtype in "${MACHINE_ORDER[@]}"; do
        local need_cpu need_e2=0
        need_cpu="$(vcpus_for_machine "${mtype}")"
        if is_e2_machine "${mtype}"; then
          need_e2=1
        fi
        if ! acquire_region_quota "${reg}" "${need_cpu}" "${need_e2}"; then
          continue
        fi
        local cand="nsm-img-uhd-${safe_id:0:32}-${RANDOM}-$(date -u +%s)"
        cand="$(printf '%s' "${cand}" | tr '[:upper:]' '[:lower:]')"
        cand="${cand:0:62}"
        cand="${cand%-}"
        log "[${job_id}] attempt ${attempt}/${MAX_RETRIES}: trying ${cand} (${mtype} @ ${zone})..."
        if gcloud compute instances create "${cand}" \
          --project="${PROJECT_ID}" \
          --zone="${zone}" \
          --machine-type="${mtype}" \
          --provisioning-model=SPOT \
          --instance-termination-action=DELETE \
          --max-run-duration="${MAX_RUN_DURATION}" \
          --boot-disk-size="${BOOT_DISK_GB}GB" \
          --boot-disk-type=pd-balanced \
          --image-family=debian-12 \
          --image-project=debian-cloud \
          --scopes=cloud-platform >/dev/null 2>&1; then
          vm_name="${cand}"
          chosen_zone="${zone}"
          chosen_region="${reg}"
          chosen_cpu="${need_cpu}"
          chosen_e2="${need_e2}"
          break 2
        else
          release_region_quota "${reg}" "${need_cpu}" "${need_e2}"
        fi
      done
    done

    if [[ -z "${vm_name}" ]]; then
      log "[${job_id}] No US Spot capacity/quota available on attempt ${attempt}; sleeping 60s..."
      sleep 60
      continue
    fi

    local ssh_ok=0
    for s_try in $(seq 1 18); do
      if gcloud compute ssh "${vm_name}" --zone="${chosen_zone}" --project="${PROJECT_ID}" --ssh-flag=-T --command="echo SSH_READY" >/dev/null 2>&1; then
        ssh_ok=1
        break
      fi
      sleep 5
    done
    if [[ "${ssh_ok}" -ne 1 ]]; then
      log "[${job_id}] SSH failed on ${vm_name}; deleting and retrying..."
      gcloud compute instances delete "${vm_name}" --zone="${chosen_zone}" --project="${PROJECT_ID}" --quiet >/dev/null 2>&1 || true
      release_region_quota "${chosen_region}" "${chosen_cpu}" "${chosen_e2}"
      continue
    fi

    if ! gcloud compute scp "${TARBALL}" "${runner_script}" "${vm_name}:/tmp/" \
      --zone="${chosen_zone}" --project="${PROJECT_ID}" >/dev/null || \
       ! gcloud compute scp "${RCLONE_CONF_LOCAL}" "${vm_name}:/tmp/region_rclone.conf" \
      --zone="${chosen_zone}" --project="${PROJECT_ID}" >/dev/null; then
      log "[${job_id}] SCP failed on ${vm_name}; deleting and retrying..."
      gcloud compute instances delete "${vm_name}" --zone="${chosen_zone}" --project="${PROJECT_ID}" --quiet >/dev/null 2>&1 || true
      release_region_quota "${chosen_region}" "${chosen_cpu}" "${chosen_e2}"
      continue
    fi

    local rname="$(basename "${runner_script}")"
    local launch_cmd="sudo install -m 600 -o root -g root /tmp/region_rclone.conf /root/rclone.conf && rm -f /tmp/region_rclone.conf && chmod +x /tmp/${rname} && sudo systemd-run --unit=imagery-uhd-region --description='ImageryZIM UHD ${job_id}' /bin/bash -c 'bash /tmp/${rname} > /tmp/region_build.log 2>&1'"
    if ! gcloud compute ssh "${vm_name}" --zone="${chosen_zone}" --project="${PROJECT_ID}" --ssh-flag=-T --command="${launch_cmd}" >/dev/null; then
      log "[${job_id}] Remote systemd-run launch failed on ${vm_name}; deleting and retrying..."
      gcloud compute instances delete "${vm_name}" --zone="${chosen_zone}" --project="${PROJECT_ID}" --quiet >/dev/null 2>&1 || true
      release_region_quota "${chosen_region}" "${chosen_cpu}" "${chosen_e2}"
      continue
    fi
    log "[${job_id}] Detached systemd-run imagery-uhd-region on ${vm_name} (${chosen_zone})"

    # Wait until VM self-deletes or terminates
    while true; do
      sleep 60
      local st_out
      st_out="$(gcloud compute instances describe "${vm_name}" --zone="${chosen_zone}" --project="${PROJECT_ID}" --format="value(status)" 2>&1 || true)"
      if echo "${st_out}" | grep -qE "was not found|HTTPError 404"; then
        break
      fi
      if [[ "${st_out}" == "TERMINATED" || "${st_out}" == "STOPPED" ]]; then
        gcloud compute instances delete "${vm_name}" --zone="${chosen_zone}" --project="${PROJECT_ID}" --quiet >/dev/null 2>&1 || true
        break
      fi
    done
    release_region_quota "${chosen_region}" "${chosen_cpu}" "${chosen_e2}"

    if remote_has_complete_region "${remote_dir}"; then
      log "SUCCESS ${job_id}: verified at ${remote_dir}/"
      echo "ok" > "${STATE_DIR}/${job_id}.status"
      return 0
    fi
    log "[${job_id}] VM exited without complete remote artifacts (likely preemption); retrying..."
  done

  err "FAILED ${job_id}: exceeded MAX_RETRIES=${MAX_RETRIES}."
  echo "failed" > "${STATE_DIR}/${job_id}.status"
  return 1
}

# Dispatch jobs up to MAX_PARALLEL concurrently with staggered launch jitter.
# Write job list to a regular file (avoids bash 3.2 process-substitution EOF bugs)
# and count active jobs via `kill -0` on recorded PIDs (portable across bash 3.2/5).
JOBS_TSV="${WORKDIR}/jobs.tsv"
"${PYTHON_BIN}" -c 'import json,sys
for j in json.loads(sys.argv[1]):
    print(j["kind"] + "\t" + j["slug"])' "${JOBS_JSON}" > "${JOBS_TSV}"

count_active_pids() {
  local cnt=0
  local p
  for p in "${ACTIVE_PIDS[@]+"${ACTIVE_PIDS[@]}"}"; do
    if kill -0 "${p}" 2>/dev/null; then
      cnt=$((cnt + 1))
    fi
  done
  echo "${cnt}"
}

PIDS=()
ACTIVE_PIDS=()
LAUNCH_IDX=0
while IFS=$'\t' read -r j_kind j_slug; do
  [[ -z "${j_kind}" || -z "${j_slug}" ]] && continue
  while [[ "$(count_active_pids)" -ge "${MAX_PARALLEL}" ]]; do
    sleep 5
  done
  if [[ "${LAUNCH_IDX}" -gt 0 && "${STAGGER_SECONDS}" -gt 0 ]]; then
    sleep "${STAGGER_SECONDS}"
  fi
  LAUNCH_IDX=$((LAUNCH_IDX + 1))
  log "DISPATCH [${LAUNCH_IDX}/${JOB_COUNT}] ${j_kind}-${j_slug} (active=$(count_active_pids)/${MAX_PARALLEL})"
  run_single_region_job "${j_kind}" "${j_slug}" < /dev/null &
  _jpid=$!
  PIDS+=("${_jpid}")
  ACTIVE_PIDS+=("${_jpid}")
done < "${JOBS_TSV}"

FAILED=0
for pid in "${PIDS[@]}"; do
  if ! wait "${pid}"; then
    FAILED=$((FAILED + 1))
  fi
done

# Final surviving nsm-img-uhd-* VM audit (NEVER touch marinezim-build-*!)
log "Running final surviving nsm-img-uhd-* VM audit..."
SURVIVORS="$(gcloud compute instances list --project="${PROJECT_ID}" --filter="name~'^nsm-img-uhd-'" --format="value(name,zone,status)" 2>/dev/null || true)"
if [[ -n "${SURVIVORS}" ]]; then
  log "WARNING: Surviving nsm-img-uhd-* VMs detected:"
  echo "${SURVIVORS}" >&2
else
  log "Audit CLEAN: 0 surviving nsm-img-uhd-* VMs (marinezim-build-* untouched)."
fi

if [[ "${FAILED}" -ne 0 ]]; then
  err "Fleet finished with ${FAILED} failed region job(s)."
  exit 1
fi
log "Fleet COMPLETE: all ${JOB_COUNT} region job(s) finished cleanly."
