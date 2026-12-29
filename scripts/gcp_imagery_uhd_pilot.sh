#!/usr/bin/env bash
# ==============================================================================
# NoSignalMaps ImageryZIM UHD Coastal-vs-Land Single-VM GCP Spot Pilot
#
# Launches ONE ephemeral Spot VM (c2d-highcpu-32 or c4d-standard-16) in
# idle US regions (us-west2/3/4, us-south1) to run `terrazim build-imagery-uhd-pilot` for the
# FL Keys + Miami-Dade seam pilot and upload both disjoint ZIM packs, sidecar
# .zim.idx files, and pilot_qa_report.json to Google Drive via chunked rclone.
#
# STRICT COST GUARDRAIL:
#   Refuses to execute any `gcloud compute instances create` unless
#   --confirm-billable is explicitly supplied without --dry-run.
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

PROJECT_ID="${GCP_PROJECT_ID:-$(gcloud config get-value project 2>/dev/null || echo 'your-gcp-project-id')}"
REGION="fl-keys-miami-pilot"
TILE_FORMAT="webp"
TAPER_QUALITY=1
WEBP_QUALITY="72"
MAX_WORKERS="16"
MACHINE_TYPE="c2d-highcpu-32"
BOOT_DISK_GB="150"
MAX_RUN_DURATION="21600s"
VERSION_TAG="2026-12"
RCLONE_REMOTE="gdrive:TerraZIM/releases/2026-12-imagery-uhd-pilot/fl-keys-miami"
RCLONE_CKPT_REMOTE="gdrive:TerraZIM/checkpoints-imagery-uhd/2026-12/fl-keys-miami"
RCLONE_CONF_LOCAL="${HOME}/.config/rclone/rclone.conf"
DRY_RUN=0
CONFIRM_BILLABLE=0
FORCE_REBUILD=0

ZONES=("us-west2-a" "us-west3-a" "us-west4-a" "us-south1-a" "us-south1-b")
MACHINE_FALLBACKS=("c2d-highcpu-32" "c4d-standard-16")

usage() {
  cat <<EOF
Usage: $(basename "$0") [OPTIONS]

Options:
  --region <preset>              Pilot preset region (default: ${REGION})
  --format <webp|avif>           Tile encoding format (default: ${TILE_FORMAT})
  --taper-quality                Enable zoom quality tapering 80->72->65 (default: on)
  --no-taper-quality             Disable zoom quality tapering
  --webp-quality <N>             Base WebP quality (default: ${WEBP_QUALITY})
  --max-workers <N>              COG clip worker threads (default: ${MAX_WORKERS})
  --machine-type <type>          Spot machine type: e2-standard-8, n2d-standard-8, n2-standard-8, c2d-highcpu-32, or c4d-standard-16 (default: ${MACHINE_TYPE})
  --zones <z1,z2,...>            Comma-separated candidate GCP zones (default: ${ZONES[*]})
  --boot-disk-gb <N>             Boot disk size GB (default: ${BOOT_DISK_GB})
  --max-run-duration <dur>       Spot VM max run duration (default: ${MAX_RUN_DURATION})
  --version-tag <YYYY-MM>        Version tag embedded in output filenames (default: ${VERSION_TAG})
  --project <id>                 GCP project ID (default: dynamic GCP_PROJECT_ID / gcloud config)
  --rclone-remote <remote>       Upload destination (default: ${RCLONE_REMOTE})
  --rclone-ckpt-remote <remote>  Chunk tarball checkpoint destination (default: ${RCLONE_CKPT_REMOTE})
  --force-rebuild                Ignore prior remote checkpoints
  --dry-run                      Print JSON plan and exit 0 with ZERO cloud calls
  --confirm-billable             REQUIRED (without --dry-run) to launch a billable Spot VM
  -h, --help                     Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --region) REGION="${2:?Missing value for --region}"; shift 2 ;;
    --format) TILE_FORMAT="${2:?Missing value for --format}"; shift 2 ;;
    --taper-quality) TAPER_QUALITY=1; shift ;;
    --no-taper-quality) TAPER_QUALITY=0; shift ;;
    --webp-quality) WEBP_QUALITY="${2:?Missing value for --webp-quality}"; shift 2 ;;
    --max-workers) MAX_WORKERS="${2:?Missing value for --max-workers}"; shift 2 ;;
    --machine-type) MACHINE_TYPE="${2:?Missing value for --machine-type}"; shift 2 ;;
    --zones) IFS=',' read -r -a ZONES <<< "${2:?Missing value for --zones}"; shift 2 ;;
    --boot-disk-gb) BOOT_DISK_GB="${2:?Missing value for --boot-disk-gb}"; shift 2 ;;
    --max-run-duration) MAX_RUN_DURATION="${2:?Missing value for --max-run-duration}"; shift 2 ;;
    --version-tag) VERSION_TAG="${2:?Missing value for --version-tag}"; shift 2 ;;
    --project) PROJECT_ID="${2:?Missing value for --project}"; shift 2 ;;
    --rclone-remote) RCLONE_REMOTE="${2:?Missing value for --rclone-remote}"; shift 2 ;;
    --rclone-ckpt-remote) RCLONE_CKPT_REMOTE="${2:?Missing value for --rclone-ckpt-remote}"; shift 2 ;;
    --force-rebuild) FORCE_REBUILD=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    --confirm-billable) CONFIRM_BILLABLE=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "ERROR: Unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

case "${MACHINE_TYPE}" in
  e2-standard-8|n2d-standard-8|n2-standard-8|c2d-highcpu-32|c4d-standard-16) ;;
  *)
    echo "ERROR: Unsupported --machine-type '${MACHINE_TYPE}'. Use e2-standard-8, n2d-standard-8, n2-standard-8, c2d-highcpu-32, or c4d-standard-16." >&2
    exit 2
    ;;
esac

if [[ "${DRY_RUN}" -eq 0 && "${CONFIRM_BILLABLE}" -ne 1 ]]; then
  echo "ERROR: Live GCP Spot VM launch is billable and blocked by default." >&2
  echo "       Pass --dry-run for a zero-cloud-call plan, or --confirm-billable to launch." >&2
  exit 2
fi

log() { printf '[IMG-UHD-PILOT %s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }

# Build deterministic plan JSON with zero cloud calls
COASTAL_ZIM="nosignal_imagery_coastal_fl_keys_miami_pilot_${VERSION_TAG}.zim"
LAND_ZIM="nosignal_imagery_uhd_miami_dade_pilot_${VERSION_TAG}.zim"
TAPER_FLAG="--taper-quality"
[[ "${TAPER_QUALITY}" -eq 0 ]] && TAPER_FLAG="--no-taper-quality"

BOOT_DISK_TYPE="pd-balanced"
[[ "${MACHINE_TYPE}" == c4d-* ]] && BOOT_DISK_TYPE="hyperdisk-balanced"

ZONES_JSON="["
for _zi in "${!ZONES[@]}"; do
  [[ "${_zi}" -gt 0 ]] && ZONES_JSON+=", "
  ZONES_JSON+="\"${ZONES[$_zi]}\""
done
ZONES_JSON+="]"

PLAN_JSON="$(cat <<EOF
{
  "schema": "terrazim.imagery-uhd-pilot-plan.v1",
  "project_id": "${PROJECT_ID}",
  "region_preset": "${REGION}",
  "version_tag": "${VERSION_TAG}",
  "tile_format": "${TILE_FORMAT}",
  "taper_quality": $( [[ "${TAPER_QUALITY}" -eq 1 ]] && echo "true" || echo "false" ),
  "webp_quality": ${WEBP_QUALITY},
  "max_workers": ${MAX_WORKERS},
  "machine_type": "${MACHINE_TYPE}",
  "machine_fallbacks": ["${MACHINE_TYPE}", "$( [[ "${MACHINE_TYPE}" == "c2d-highcpu-32" ]] && echo "c4d-standard-16" || echo "c2d-highcpu-32" )"],
  "zones": ${ZONES_JSON},
  "boot_disk_gb": ${BOOT_DISK_GB},
  "boot_disk_type": "${BOOT_DISK_TYPE}",
  "max_run_duration": "${MAX_RUN_DURATION}",
  "rclone_remote": "${RCLONE_REMOTE}",
  "rclone_ckpt_remote": "${RCLONE_CKPT_REMOTE}",
  "rclone_config_remote_path": "/root/rclone.conf",
  "outputs": [
    "${COASTAL_ZIM}",
    "${COASTAL_ZIM}.idx",
    "${LAND_ZIM}",
    "${LAND_ZIM}.idx",
    "pilot_qa_report.json"
  ]
}
EOF
)"

echo "=== ImageryZIM UHD Coastal-vs-Land Single-VM Pilot Plan ==="
echo "  Project:        ${PROJECT_ID}"
echo "  Preset:         ${REGION} (${VERSION_TAG})"
echo "  Machine:        ${MACHINE_TYPE} (${BOOT_DISK_GB}GB ${BOOT_DISK_TYPE}, Spot)"
echo "  Zones:          ${ZONES[*]}"
echo "  Remote:         ${RCLONE_REMOTE}"
echo "  Outputs:        ${COASTAL_ZIM} + ${LAND_ZIM} + .zim.idx + pilot_qa_report.json"
echo "--- PLAN_JSON_BEGIN ---"
echo "${PLAN_JSON}"
echo "--- PLAN_JSON_END ---"

if [[ "${DRY_RUN}" -eq 1 ]]; then
  log "DRY RUN COMPLETE (zero cloud calls made)."
  exit 0
fi

# Live billable execution path (requires --confirm-billable)
WORKDIR="$(mktemp -d "${TMPDIR:-/tmp}/terrazim-uhd-pilot.XXXXXX")"
cleanup_local_only() { rm -rf "${WORKDIR}"; }
trap cleanup_local_only EXIT

TARBALL="${WORKDIR}/terrazim_src.tar.gz"
log "Packing lean source tarball from ${REPO_ROOT}..."
tar -czf "${TARBALL}" -C "${REPO_ROOT}" pyproject.toml terrazim

HAS_RCLONE=0
REQUIRE_UPLOAD=0
if [[ -f "${RCLONE_CONF_LOCAL}" ]]; then
  HAS_RCLONE=1
  REQUIRE_UPLOAD=1
else
  log "WARNING: Local ${RCLONE_CONF_LOCAL} not found; VM will build without remote upload."
fi

RUNNER_LOCAL="${WORKDIR}/run_uhd_pilot.sh"
cat > "${RUNNER_LOCAL}" <<RUNNER_EOF
#!/usr/bin/env bash
set -euo pipefail

WORK="/mnt/pilot"
mkdir -p "\${WORK}/src" "\${WORK}/work" "\${WORK}/dist"
RCLONE_CFG="/root/rclone.conf"
REQUIRE_UPLOAD="${REQUIRE_UPLOAD}"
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

  echo "[SELF_DELETE] rc=\${rc} stage=\${STAGE} proj=\${proj} zone=\${zone} inst=\${inst} token_len=\${#token}" | tee -a /tmp/pilot_build.log
  if [[ "\${REQUIRE_UPLOAD}" -eq 1 && -f "\${RCLONE_CFG}" ]]; then
    printf '{"region":"%s","rc":%d,"stage":"%s","token_len":%d}\n' "${REGION}" "\${rc}" "\${STAGE}" "\${#token}" > /tmp/pilot_status.json
    tail -n 200 /tmp/pilot_build.log > /tmp/pilot_tail.log 2>/dev/null || true
    rclone --config "\${RCLONE_CFG}" copy /tmp/pilot_status.json "${RCLONE_REMOTE}/" >/dev/null 2>&1 || true
    rclone --config "\${RCLONE_CFG}" copy /tmp/pilot_tail.log "${RCLONE_REMOTE}/" >/dev/null 2>&1 || true
    rclone --config "\${RCLONE_CFG}" copy /tmp/pilot_build.log "${RCLONE_REMOTE}/" >/dev/null 2>&1 || true
    if [[ "\${rc}" -ne 0 && -d "\${WORK}/work" ]]; then
      rclone --config "\${RCLONE_CFG}" copy "\${WORK}/work" "${RCLONE_CKPT_REMOTE}/" \
        --include "chunks_*/*.tar" --include "build_result_*.json" \
        --drive-chunk-size 128M --retries 5 --low-level-retries 10 >/dev/null 2>&1 || true
    fi
  fi

  if [[ -n "\${token}" && -n "\${proj}" && -n "\${zone}" && -n "\${inst}" ]]; then
    del_http="\$(curl -sS --max-time 20 -o /tmp/self_delete_resp.txt -w "%{http_code}" -X DELETE \
      -H "Authorization: Bearer \${token}" \
      "https://compute.googleapis.com/compute/v1/projects/\${proj}/zones/\${zone}/instances/\${inst}" || echo "000")"
    echo "[SELF_DELETE] DELETE HTTP \${del_http} resp=\$(head -c 300 /tmp/self_delete_resp.txt 2>/dev/null || true)" | tee -a /tmp/pilot_build.log
    if [[ "\${del_http}" == "200" || "\${del_http}" == "204" ]]; then
      del_ok=1
    fi
  else
    echo "[SELF_DELETE] Missing metadata/token (tok_err=\$(cat /tmp/self_delete_tok.err 2>/dev/null || true))" | tee -a /tmp/pilot_build.log
  fi

  if [[ "\${REQUIRE_UPLOAD}" -eq 1 && -f "\${RCLONE_CFG}" ]]; then
    rclone --config "\${RCLONE_CFG}" copy /tmp/pilot_build.log "${RCLONE_REMOTE}/" >/dev/null 2>&1 || true
    if [[ -f /tmp/self_delete_resp.txt ]]; then
      rclone --config "\${RCLONE_CFG}" copy /tmp/self_delete_resp.txt "${RCLONE_REMOTE}/" >/dev/null 2>&1 || true
    fi
  fi
  rm -f "\${RCLONE_CFG}"

  if [[ "\${del_ok}" -ne 1 ]]; then
    echo "[SELF_DELETE] Falling back to shutdown -h now (paired with --instance-termination-action=DELETE)" | tee -a /tmp/pilot_build.log
    shutdown -h now || poweroff -f || true
  fi
  exit "\${rc}"
}
trap self_delete EXIT

on_preempt() {
  echo "[RUNNER] Preemption signal caught during stage=\${STAGE}; flushing checkpoints..."
  if [[ "\${REQUIRE_UPLOAD}" -eq 1 && -f "\${RCLONE_CFG}" && -d "\${WORK}/work" ]]; then
    rclone --config "\${RCLONE_CFG}" copy "\${WORK}/work" "${RCLONE_CKPT_REMOTE}/" \
      --include "chunks_*/*.tar" --include "build_result_*.json" \
      --drive-chunk-size 128M --retries 5 --low-level-retries 10 >/dev/null 2>&1 || true
  fi
  exit 143
}
trap on_preempt TERM INT

if [[ "\${REQUIRE_UPLOAD}" -eq 1 && ! -f "\${RCLONE_CFG}" ]]; then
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

if [[ "${FORCE_REBUILD}" -eq 0 && "\${REQUIRE_UPLOAD}" -eq 1 ]]; then
  STAGE="pull_checkpoints"
  rclone --config "\${RCLONE_CFG}" copy "${RCLONE_CKPT_REMOTE}/" "\${WORK}/work/" \
    --include "chunks_*/*.tar" --include "build_result_*.json" --transfers 8 >/dev/null 2>&1 || true
fi

sync_checkpoints() {
  while true; do
    sleep 120
    if [[ "\${REQUIRE_UPLOAD}" -eq 1 && -f "\${RCLONE_CFG}" && -d "\${WORK}/work" ]]; then
      rclone --config "\${RCLONE_CFG}" copy "\${WORK}/work" "${RCLONE_CKPT_REMOTE}/" \
        --include "chunks_*/*.tar" --include "build_result_*.json" \
        --drive-chunk-size 128M --retries 5 --low-level-retries 10 --transfers 2 >/dev/null 2>&1 || true
      rclone --config "\${RCLONE_CFG}" copy /tmp/pilot_build.log "${RCLONE_REMOTE}/" >/dev/null 2>&1 || true
    fi
  done
}
sync_checkpoints &
CKPT_PID=\$!

STAGE="build_pilot"
"\${WORK}/venv/bin/terrazim" build-imagery-uhd-pilot \
  --region "${REGION}" \
  --format "${TILE_FORMAT}" \
  ${TAPER_FLAG} \
  --webp-quality "${WEBP_QUALITY}" \
  --work-dir "\${WORK}/work" \
  --dist-dir "\${WORK}/dist" \
  --max-workers "${MAX_WORKERS}" \
  --version-tag "${VERSION_TAG}" \
  --skip-existing

kill "\${CKPT_PID}" >/dev/null 2>&1 || true
CKPT_PID=""

if [[ "\${REQUIRE_UPLOAD}" -eq 1 ]]; then
  STAGE="upload"
  rclone --config "\${RCLONE_CFG}" copy "\${WORK}/dist/" "${RCLONE_REMOTE}/" \
    --include "*.zim" --include "*.zim.idx" --include "pilot_qa_report.json" \
    \${RCLONE_UPLOAD_FLAGS}
  rclone --config "\${RCLONE_CFG}" copy "\${WORK}/work/" "${RCLONE_REMOTE}/" \
    --include "build_result_*.json" --drive-chunk-size 128M --retries 5 || true
  rclone --config "\${RCLONE_CFG}" purge "${RCLONE_CKPT_REMOTE}" >/dev/null 2>&1 || true
fi
STAGE="done"
echo "[RUNNER] PILOT COMPLETE ${REGION}"
RUNNER_EOF

VM_NAME=""
CHOSEN_ZONE=""
ORDER=("${MACHINE_TYPE}")
for alt in "${MACHINE_FALLBACKS[@]}"; do
  [[ "${alt}" != "${MACHINE_TYPE}" ]] && ORDER+=("${alt}")
done

for zone in "${ZONES[@]}"; do
  for mtype in "${ORDER[@]}"; do
    dtype="pd-balanced"
    [[ "${mtype}" == c4d-* ]] && dtype="hyperdisk-balanced"
    cand="nsm-img-uhd-fl-${RANDOM}-$(date -u +%s)"
    log "Trying Spot VM ${cand} (${mtype} @ ${zone}, ${BOOT_DISK_GB}GB ${dtype})..."
    if gcloud compute instances create "${cand}" \
      --project="${PROJECT_ID}" \
      --zone="${zone}" \
      --machine-type="${mtype}" \
      --provisioning-model=SPOT \
      --instance-termination-action=DELETE \
      --max-run-duration="${MAX_RUN_DURATION}" \
      --boot-disk-size="${BOOT_DISK_GB}GB" \
      --boot-disk-type="${dtype}" \
      --image-family=debian-12 \
      --image-project=debian-cloud \
      --scopes=cloud-platform; then
      VM_NAME="${cand}"
      CHOSEN_ZONE="${zone}"
      break 2
    fi
  done
done

if [[ -z "${VM_NAME}" ]]; then
  log "ERROR: Failed to provision Spot VM in any candidate zone (${ZONES[*]})."
  exit 1
fi

log "Waiting for SSH on ${VM_NAME} (${CHOSEN_ZONE})..."
SSH_READY=0
for attempt in $(seq 1 18); do
  if gcloud compute ssh "${VM_NAME}" --zone="${CHOSEN_ZONE}" --project="${PROJECT_ID}" --ssh-flag=-T --command="echo SSH_READY" >/dev/null 2>&1; then
    SSH_READY=1
    log "SSH ready on attempt ${attempt}."
    break
  fi
  sleep 5
done
if [[ "${SSH_READY}" -ne 1 ]]; then
  log "ERROR: SSH never became ready on ${VM_NAME}; deleting VM to avoid orphan cost."
  gcloud compute instances delete "${VM_NAME}" --zone="${CHOSEN_ZONE}" --project="${PROJECT_ID}" --quiet || true
  exit 1
fi

log "Staging payload to ${VM_NAME} (${CHOSEN_ZONE})..."
gcloud compute scp "${TARBALL}" "${RUNNER_LOCAL}" "${VM_NAME}:/tmp/" \
  --zone="${CHOSEN_ZONE}" --project="${PROJECT_ID}"

if [[ "${HAS_RCLONE}" -eq 1 ]]; then
  gcloud compute scp "${RCLONE_CONF_LOCAL}" "${VM_NAME}:/tmp/pilot_rclone.conf" \
    --zone="${CHOSEN_ZONE}" --project="${PROJECT_ID}"
fi

LAUNCH_CMD="if [[ -f /tmp/pilot_rclone.conf ]]; then sudo install -m 600 -o root -g root /tmp/pilot_rclone.conf /root/rclone.conf && rm -f /tmp/pilot_rclone.conf; fi && chmod +x /tmp/run_uhd_pilot.sh && sudo systemd-run --unit=imagery-uhd-pilot --description='ImageryZIM UHD FL Pilot' /bin/bash -c 'bash /tmp/run_uhd_pilot.sh > /tmp/pilot_build.log 2>&1' && echo DETACHED_SYSTEMD=imagery-uhd-pilot"
gcloud compute ssh "${VM_NAME}" --zone="${CHOSEN_ZONE}" --project="${PROJECT_ID}" --ssh-flag=-T --command="${LAUNCH_CMD}"
log "Detached systemd-run unit=imagery-uhd-pilot running on ${VM_NAME} (${CHOSEN_ZONE})."

START_TS="$(date +%s)"
while true; do
  sleep 45
  ST_OUT="$(gcloud compute instances describe "${VM_NAME}" --zone="${CHOSEN_ZONE}" --project="${PROJECT_ID}" --format="value(status)" 2>&1 || true)"
  if echo "${ST_OUT}" | grep -qE "was not found|HTTPError 404"; then
    log "VM ${VM_NAME} exited and self-deleted after $(( $(date +%s) - START_TS ))s."
    break
  fi
  if [[ "${ST_OUT}" == "TERMINATED" || "${ST_OUT}" == "STOPPED" ]]; then
    log "Deleting stopped VM ${VM_NAME}..."
    gcloud compute instances delete "${VM_NAME}" --zone="${CHOSEN_ZONE}" --project="${PROJECT_ID}" --quiet || true
    break
  fi
  log "RUNNING ${VM_NAME} (${CHOSEN_ZONE}) status=${ST_OUT} elapsed=$(( $(date +%s) - START_TS ))s"
done

log "Pilot orchestration complete. Check ${RCLONE_REMOTE}/ for outputs."
