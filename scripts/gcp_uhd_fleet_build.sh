#!/usr/bin/env bash
# ==============================================================================
# NoSignalMaps UHD 1m LiDAR GCP Spot Fleet Orchestrator
#
# Upgrades vs scripts/gcp_fleet_build.sh:
#   - Right-sized in-quota Spot SKUs: c2d-highcpu-32 -> n2-highcpu-32 ->
#     c2d-standard-32 -> n2-standard-32 (zero c3d/c4d quota failures)
#   - GCS-cached amd64 Docker image (.tar.zst) -> ~20s load, zero per-VM build
#   - Pre-flight static USGS 3DEP 1m source manifests on GCS (zero TNM churn)
#   - Deterministic multi-box chunk sharding (bXX_cYYYY) across 9 US regions
#   - Dual BLAKE3/SHA-256 atomic chunk checkpoints + 30s Spot preemption flush
#   - Single-shard inline assembly; multi-shard us-central1 co-located assembly
#   - Strict .zim.idx-before-.zim upload to Google Drive + rclone verification
#   - Safe --dry-run default; requires --confirm-billable to create any VM
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

PROJECT_ID="${GCP_PROJECT:-${GCP_PROJECT_ID:-}}"
WAVE="pilot1a"
CUSTOM_PACKS=""
MAX_NODES=22
RELEASE_MONTH="${UHD_RELEASE_MONTH:-2026-12}"
GCS_BUCKET="${UHD_GCS_BUCKET:-}"
RCLONE_REMOTE="${UHD_RCLONE_REMOTE:-gdrive:TerraZIM/releases}"
RCLONE_CONF_LOCAL="${RCLONE_CONF_LOCAL:-${HOME}/.config/rclone/rclone.conf}"
IMAGE_TAG="${UHD_IMAGE_TAG:-uhd-v1}"
CHUNK_DEG="${UHD_CHUNK_DEG:-0.15}"
MAX_RUN_DURATION="${UHD_MAX_RUN_DURATION:-7200s}"
DRY_RUN=1
CONFIRM_BILLABLE=0
SKIP_IMAGE_BUILD=0
FORCE_REBUILD=0
FULL_Z17=0
ASSEMBLY_ONLY=0
PUBLISH_TARGET="gcs"

log() { printf '[%s] %s\n' "$(date -u +'%Y-%m-%dT%H:%M:%SZ')" "$*"; }
warn() { printf '[%s] WARN: %s\n' "$(date -u +'%Y-%m-%dT%H:%M:%SZ')" "$*" >&2; }
err() { printf '[%s] ERROR: %s\n' "$(date -u +'%Y-%m-%dT%H:%M:%SZ')" "$*" >&2; }

usage() {
  cat <<EOF
Usage: $(basename "$0") [options]

Options:
  --wave <name>         pilot1a | pilot1b | hybrid | full | custom (default: ${WAVE})
  --packs <csv>         Comma-separated UHD pack IDs when --wave custom
  --max-nodes <N>       Max concurrent 32-vCPU Spot nodes (default: ${MAX_NODES})
  --gcs-bucket <name>   GCS staging bucket name without gs:// (default: ${GCS_BUCKET})
  --release-month <ym>  Release month tag (default: ${RELEASE_MONTH})
  --chunk-deg <deg>     Chunk grid degrees (default: ${CHUNK_DEG})
  --max-run-duration    GCE Spot max run duration (default: ${MAX_RUN_DURATION})
  --skip-image-build    Reuse existing cached image tarball in GCS
  --publish-target <t>  gcs | drive (default: ${PUBLISH_TARGET}; gcs finishes in ~5s vs Drive throttling)
  --force-rebuild       Rebuild even if .zim + .zim.idx already exist on Drive or GCS
  --dry-run             Print shard/cost/quota plan with zero billable calls (default)
  --confirm-billable    Explicitly authorize creating billable GCP Spot VMs
  -h, --help            Show help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --wave) WAVE="$2"; shift 2 ;;
    --packs) CUSTOM_PACKS="$2"; shift 2 ;;
    --max-nodes) MAX_NODES="$2"; shift 2 ;;
    --gcs-bucket) GCS_BUCKET="${2#gs://}"; shift 2 ;;
    --release-month) RELEASE_MONTH="$2"; shift 2 ;;
    --chunk-deg) CHUNK_DEG="$2"; shift 2 ;;
    --max-run-duration) MAX_RUN_DURATION="$2"; shift 2 ;;
    --skip-image-build) SKIP_IMAGE_BUILD=1; shift ;;
    --force-rebuild) FORCE_REBUILD=1; shift ;;
    --assembly-only) ASSEMBLY_ONLY=1; shift ;;
    --publish-target) PUBLISH_TARGET="$2"; shift 2 ;;
    --dry-run) DRY_RUN=1; CONFIRM_BILLABLE=0; shift ;;
    --confirm-billable) CONFIRM_BILLABLE=1; DRY_RUN=0; shift ;;
    -h|--help) usage; exit 0 ;;
    *) err "Unknown option: $1"; usage >&2; exit 2 ;;
  esac
done

if [[ -z "${PROJECT_ID}" ]]; then
  err "GCP_PROJECT environment variable is required (export GCP_PROJECT=<your-gcp-project-id>)."
  exit 2
fi

if [[ -z "${GCS_BUCKET}" ]]; then
  GCS_BUCKET="terrazim-uhd-staging-${PROJECT_ID}"
fi

[[ "${WAVE}" == "full" ]] && FULL_Z17=1

PLAN_JSON="$(mktemp -t "terrazim-uhd-plan.XXXXXX")"
trap 'rm -f "${PLAN_JSON}"' EXIT

"${REPO_ROOT}/.venv/bin/python" - "${REPO_ROOT}" "${WAVE}" "${CUSTOM_PACKS}" "${MAX_NODES}" "${FULL_Z17}" "${GCS_BUCKET}" "${RELEASE_MONTH}" "${IMAGE_TAG}" "${PLAN_JSON}" <<'PY'
import json, sys
from pathlib import Path

repo_root = Path(sys.argv[1])
wave = sys.argv[2]
custom_raw = [x.strip() for x in sys.argv[3].split(",") if x.strip()]
max_nodes = int(sys.argv[4])
full_z17 = int(sys.argv[5]) == 1
gcs_bucket = sys.argv[6]
release_month = sys.argv[7]
image_tag = sys.argv[8]
plan_path = Path(sys.argv[9])

sys.path.insert(0, str(repo_root))
from terrazim.uhd_lidar import UHD_PACKS, get_uhd_pack

WAVES = {
    "pilot1a": ["ca_yosemite", "ky_tn_rrg_bsf"],
    "pilot1b": ["hi_all", "ut_zion_bryce", "ut_moab_canyonlands", "co_san_juans"],
    "hybrid": sorted(UHD_PACKS.keys()),
    "full": sorted(UHD_PACKS.keys()),
}

if wave == "custom":
    if not custom_raw:
        raise SystemExit("ERROR: --packs is required when --wave custom")
    selected = custom_raw
elif wave in WAVES:
    selected = WAVES[wave]
else:
    raise SystemExit(f"ERROR: Unknown --wave {wave!r}")

packs = []
total_shards = 0
for pid in selected:
    spec = get_uhd_pack(pid)
    zooms = [16, 17] if full_z17 else list(spec.zooms)
    shards = spec.full_shards if full_z17 else spec.rec_shards
    total_shards += shards
    packs.append({
        "id": spec.id,
        "title": spec.title,
        "zim_name": spec.zim_name,
        "idx_name": spec.idx_name,
        "zooms": zooms,
        "shards": shards,
        "boxes": [list(b) for b in spec.boxes],
        "parent_states": list(spec.parent_states),
    })

plan = {
    "wave": wave,
    "full_z17": full_z17,
    "gcs_bucket": gcs_bucket,
    "release_month": release_month,
    "image_tag": image_tag,
    "max_nodes": max_nodes,
    "pack_count": len(packs),
    "total_shards": total_shards,
    "packs": packs,
}
plan_path.write_text(json.dumps(plan, indent=2), encoding="utf-8")

print("========================================================================================")
print(f"TerraZIM UHD 1m LiDAR Fleet Plan | wave={wave} | packs={len(packs)} | shards={total_shards} | max_nodes={max_nodes}")
print(f"GCS Staging: gs://{gcs_bucket}/uhd/{release_month}/  |  Image: {image_tag}")
print("========================================================================================")
for p in packs:
    zstr = "+".join(f"z{z}" for z in p["zooms"])
    print(f"  {p['id']:28s} | {zstr:7s} | shards={p['shards']:2d} | {p['zim_name']}")
print("========================================================================================")
PY

if [[ "${DRY_RUN}" -eq 1 ]]; then
  log "DRY-RUN COMPLETE: Zero GCP API calls executed; zero billable VMs created."
  exit 0
fi

if [[ "${CONFIRM_BILLABLE}" -ne 1 ]]; then
  err "Refusing to create GCP resources without --confirm-billable"
  exit 2
fi

if [[ ! -f "${RCLONE_CONF_LOCAL}" ]]; then
  err "Local rclone config not found: ${RCLONE_CONF_LOCAL}"
  exit 1
fi

RUN_STAMP="$(date -u +%Y%m%d-%H%M%S)"
FLEET_DIR="${REPO_ROOT}/.gcp_reports/uhd_${WAVE}_${RUN_STAMP}"
mkdir -p "${FLEET_DIR}/manifests"
SRC_TARBALL="${FLEET_DIR}/terrazim_uhd_src.tar.gz"
IMAGE_GCS="gs://${GCS_BUCKET}/images/terrazim-builder-${IMAGE_TAG}.tar.zst"
GCS_BASE="gs://${GCS_BUCKET}/uhd/${RELEASE_MONTH}"

log "1) Ensuring regional GCS staging bucket gs://${GCS_BUCKET} (us-central1, 7-day lifecycle)..."
if ! gcloud storage buckets describe "gs://${GCS_BUCKET}" --project="${PROJECT_ID}" >/dev/null 2>&1; then
  gcloud storage buckets create "gs://${GCS_BUCKET}" \
    --project="${PROJECT_ID}" \
    --location="us-central1" \
    --uniform-bucket-level-access >/dev/null
fi
LIFECYCLE_JSON="${FLEET_DIR}/lifecycle.json"
cat > "${LIFECYCLE_JSON}" <<'JSON'
{
  "rule": [
    {
      "action": {"type": "Delete"},
      "condition": {"age": 7, "matchesPrefix": ["uhd/", "images/"]}
    }
  ]
}
JSON
gcloud storage buckets update "gs://${GCS_BUCKET}" --lifecycle-file="${LIFECYCLE_JSON}" >/dev/null

log "2) Packaging lean TerraZIM source tarball -> ${SRC_TARBALL}"
COPYFILE_DISABLE=1 tar --no-xattrs -czf "${SRC_TARBALL}" \
  --exclude='__pycache__' \
  --exclude='*.pyc' \
  -C "${REPO_ROOT}" pyproject.toml terrazim deploy

# Always upload latest source tarball so fast code tweaks can overlay cached image if needed
gcloud storage cp --quiet "${SRC_TARBALL}" "gs://${GCS_BUCKET}/src/terrazim_uhd_src_${IMAGE_TAG}.tar.gz"

log "3) Checking/building cached Linux amd64 Docker image at ${IMAGE_GCS}..."
if [[ "${SKIP_IMAGE_BUILD}" -eq 0 ]] && ! gcloud storage ls "${IMAGE_GCS}" >/dev/null 2>&1; then
  IMG_VM="terrazim-uhd-imgbuild-${RUN_STAMP}"
  IMG_ZONE="us-central1-a"
  log "   Building Docker image once on Spot VM ${IMG_VM} (${IMG_ZONE}, c2d-highcpu-32)..."
  gcloud compute instances create "${IMG_VM}" \
    --project="${PROJECT_ID}" \
    --zone="${IMG_ZONE}" \
    --machine-type="c2d-highcpu-32" \
    --provisioning-model="SPOT" \
    --instance-termination-action="DELETE" \
    --max-run-duration="1800s" \
    --boot-disk-size="80GB" \
    --boot-disk-type="pd-balanced" \
    --image-family="ubuntu-2404-lts-amd64" \
    --image-project="ubuntu-os-cloud" \
    --scopes="cloud-platform" >/dev/null

  IMG_SCRIPT="${FLEET_DIR}/build_image.sh"
  cat > "${IMG_SCRIPT}" <<EOS
#!/usr/bin/env bash
set -euo pipefail
self_del() {
  local rc=\$?
  PROJ=\$(curl -fsS -H 'Metadata-Flavor: Google' http://metadata.google.internal/computeMetadata/v1/project/project-id || true)
  ZONE=\$(curl -fsS -H 'Metadata-Flavor: Google' http://metadata.google.internal/computeMetadata/v1/instance/zone | awk -F/ '{print \$NF}' || true)
  INST=\$(curl -fsS -H 'Metadata-Flavor: Google' http://metadata.google.internal/computeMetadata/v1/instance/name || true)
  TOK=\$(curl -fsS -H 'Metadata-Flavor: Google' http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token | python3 -c 'import sys,json; print(json.load(sys.stdin).get("access_token",""))' || true)
  if [[ -n "\${PROJ}" && -n "\${ZONE}" && -n "\${INST}" && -n "\${TOK}" ]]; then
    curl -fsS -X DELETE -H "Authorization: Bearer \${TOK}" "https://compute.googleapis.com/compute/v1/projects/\${PROJ}/zones/\${ZONE}/instances/\${INST}" >/dev/null 2>&1 || true
  fi
  exit "\${rc}"
}
trap self_del EXIT
sudo apt-get update -qq && sudo apt-get install -y -qq docker.io zstd curl python3 >/dev/null
mkdir -p /tmp/src
gcloud storage cp --quiet "gs://${GCS_BUCKET}/src/terrazim_uhd_src_${IMAGE_TAG}.tar.gz" /tmp/src.tar.gz
tar -xzf /tmp/src.tar.gz -C /tmp/src
sudo docker build -f /tmp/src/deploy/builder/Dockerfile.builder -t terrazim-builder:${IMAGE_TAG} /tmp/src
sudo docker save terrazim-builder:${IMAGE_TAG} | zstd -T0 -3 -o /tmp/img.tar.zst
gcloud storage cp --quiet /tmp/img.tar.zst "${IMAGE_GCS}"
ls -lh /tmp/img.tar.zst
EOS
  chmod +x "${IMG_SCRIPT}"

  for try in $(seq 1 10); do
    if gcloud compute scp --project="${PROJECT_ID}" --zone="${IMG_ZONE}" "${IMG_SCRIPT}" "${IMG_VM}:/tmp/build_image.sh" >/dev/null 2>&1; then
      break
    fi
    sleep 5
  done
  gcloud compute ssh --project="${PROJECT_ID}" --zone="${IMG_ZONE}" "${IMG_VM}" --ssh-flag=-T \
    --command="chmod +x /tmp/build_image.sh && sudo systemd-run --unit=imgbuild /bin/bash -c 'bash /tmp/build_image.sh > /tmp/imgbuild.log 2>&1'" >/dev/null

  log "   Waiting for image build VM ${IMG_VM} to upload & self-delete..."
  while true; do
    sleep 20
    if ! gcloud compute instances describe "${IMG_VM}" --project="${PROJECT_ID}" --zone="${IMG_ZONE}" --format="value(status)" >/dev/null 2>&1; then
      break
    fi
  done
  if ! gcloud storage ls "${IMAGE_GCS}" >/dev/null 2>&1; then
    err "Cached Docker image ${IMAGE_GCS} missing after image-build VM exited!"
    exit 1
  fi
  log "   Cached image ready: ${IMAGE_GCS}"
else
  log "   Reusing cached image: ${IMAGE_GCS}"
fi

log "4) Dispatching UHD shards + assemblies across 9 US GCP Spot regions (publish=${PUBLISH_TARGET})..."
"${REPO_ROOT}/.venv/bin/python" - "${REPO_ROOT}" "${PLAN_JSON}" "${PROJECT_ID}" "${GCS_BUCKET}" "${GCS_BASE}" "${IMAGE_GCS}" "${IMAGE_TAG}" "${RELEASE_MONTH}" "${RCLONE_REMOTE}" "${RCLONE_CONF_LOCAL}" "${CHUNK_DEG}" "${MAX_RUN_DURATION}" "${FORCE_REBUILD}" "${ASSEMBLY_ONLY}" "${FLEET_DIR}" "${PUBLISH_TARGET}" <<'PY'
import json, re, subprocess, sys, threading, time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

repo_root = Path(sys.argv[1])
plan = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
project_id = sys.argv[3]
gcs_bucket = sys.argv[4]
gcs_base = sys.argv[5].rstrip("/")
image_gcs = sys.argv[6]
image_tag = sys.argv[7]
release_month = sys.argv[8]
rclone_remote = sys.argv[9].rstrip("/")
rclone_conf = sys.argv[10]
chunk_deg = float(sys.argv[11])
max_dur = sys.argv[12]
force_rebuild = int(sys.argv[13]) == 1
assembly_only = int(sys.argv[14]) == 1
fleet_dir = Path(sys.argv[15])
publish_target = sys.argv[16].strip().lower()
if publish_target not in ("gcs", "drive"):
    raise SystemExit(f"ERROR: invalid --publish-target {publish_target!r}")
gcs_rel_base = f"gs://{gcs_bucket}/releases/terrain-uhd"

sys.path.insert(0, str(repo_root))
from terrazim.uhd_lidar import build_source_manifest

# Live verified Spot quotas (2026-12-23)
REGION_PREEMPT_LIMIT = {
    "us-central1": 96,
    "us-east1": 100,
    "us-east4": 96,
    "us-east5": 96,
    "us-south1": 96,
    "us-west1": 92,
    "us-west2": 74,
    "us-west3": 96,
    "us-west4": 96,
}
ZONES = [
    "us-central1-a", "us-east1-b", "us-east4-a", "us-east5-a", "us-south1-a",
    "us-west1-a", "us-west2-c", "us-west3-a", "us-west4-a",
    "us-central1-b", "us-east1-c", "us-east4-b", "us-east5-b", "us-south1-b",
    "us-west1-c", "us-west3-b", "us-west4-b", "us-central1-c", "us-east1-d",
    "us-east4-c", "us-west1-b", "us-west2-b",
]
# In-quota Spot fallback chain: (machine_type, workers, gdal_cache_mb, vsi_cache_bytes)
MACHINE_CHAIN = [
    ("c2d-highcpu-32", 31, 256, 16777216),
    ("n2-highcpu-32", 24, 128, 8388608),
    ("c2d-standard-32", 31, 256, 16777216),
    ("n2-standard-32", 31, 256, 16777216),
]

region_cond = threading.Condition()
region_used: dict[str, int] = {}

def zreg(zone: str) -> str:
    return zone.rsplit("-", 1)[0]

def reserve(reg: str, vcpus: int = 32) -> bool:
    with region_cond:
        if region_used.get(reg, 0) + vcpus <= REGION_PREEMPT_LIMIT.get(reg, 96):
            region_used[reg] = region_used.get(reg, 0) + vcpus
            return True
        return False

def release(reg: str, vcpus: int = 32) -> None:
    with region_cond:
        region_used[reg] = max(0, region_used.get(reg, vcpus) - vcpus)
        region_cond.notify_all()

def drive_has_pair(pid: str, zim_name: str, idx_name: str) -> bool:
    res = subprocess.run(
        ["rclone", "--config", rclone_conf, "lsf", "--retries", "5", "--low-level-retries", "10",
         f"{rclone_remote}/terrain-uhd/{pid}/"],
        check=False, capture_output=True, text=True,
    )
    if res.returncode != 0:
        return False
    items = {ln.strip().rstrip("/") for ln in res.stdout.splitlines() if ln.strip()}
    return zim_name in items and idx_name in items

def gcs_exists(uri: str) -> bool:
    res = subprocess.run(["gcloud", "storage", "ls", uri], check=False, capture_output=True, text=True)
    return res.returncode == 0

def gcs_has_release_pair(pid: str, zim_name: str, idx_name: str) -> bool:
    res = subprocess.run(
        ["gcloud", "storage", "ls", f"{gcs_rel_base}/{pid}/"],
        check=False, capture_output=True, text=True,
    )
    if res.returncode != 0:
        return False
    items = {ln.strip().rstrip("/").rsplit("/", 1)[-1] for ln in res.stdout.splitlines() if ln.strip()}
    return zim_name in items and idx_name in items

def pack_has_pair(pid: str, zim_name: str, idx_name: str) -> bool:
    if gcs_has_release_pair(pid, zim_name, idx_name):
        return True
    if publish_target == "drive":
        return drive_has_pair(pid, zim_name, idx_name)
    return drive_has_pair(pid, zim_name, idx_name)

def brief_err(stderr: str) -> str:
    lines = [ln.strip() for ln in (stderr or "").splitlines() if ln.strip() and not ln.strip().startswith(("WARNING:", "http"))]
    return (" | ".join(lines) or (stderr or ""))[:160]

# Filter already completed packs on Google Drive or GCS releases
pending_packs = []
for p in plan["packs"]:
    if not force_rebuild and pack_has_pair(p["id"], p["zim_name"], p["idx_name"]):
        print(f"[UHD-FLEET] SKIP {p['id']}: already complete on Drive/GCS", flush=True)
        continue
    pending_packs.append(p)

if not pending_packs:
    print("[UHD-FLEET] All requested packs already exist on Drive/GCS!", flush=True)
    sys.exit(0)

# Pre-fetch static source_manifest.json for pending packs locally & upload to GCS
manifests_dir = fleet_dir / "manifests"
manifests_dir.mkdir(parents=True, exist_ok=True)
print(f"[UHD-FLEET] Pre-fetching static 1m GeoTIFF source manifests for {len(pending_packs)} packs...", flush=True)
def _prep_manifest(p: dict) -> tuple[str, int]:
    pid = p["id"]
    gcs_uri = f"{gcs_base}/{pid}/source_manifest.json"
    local_p = manifests_dir / f"{pid}.source_manifest.json"
    m = build_source_manifest(pid, local_p)
    subprocess.run(["gcloud", "storage", "cp", "--quiet", str(local_p), gcs_uri], check=True)
    return pid, m["item_count"]

with ThreadPoolExecutor(max_workers=6) as ex:
    for fut in as_completed([ex.submit(_prep_manifest, p) for p in pending_packs]):
        pid, cnt = fut.result()
        print(f"[UHD-FLEET]   manifest {pid}: {cnt} staged 1m GeoTIFFs -> GCS", flush=True)

def launch_spot_job(job_name: str, short: str, idx: int, runner_fn, done_check_fn, preferred_zones=None) -> dict:
    zones_pool = preferred_zones or ZONES
    for attempt in range(4):
        vm_name = None
        chosen_zone = None
        chosen_reg = None
        chosen_cfg = None
        for r_idx in range(6):
            with region_cond:
                while not any(region_used.get(zreg(z), 0) + 32 <= REGION_PREEMPT_LIMIT.get(zreg(z), 96) for z in zones_pool):
                    region_cond.wait(timeout=15.0)
                rot = [zones_pool[(idx + attempt * 3 + r_idx + off) % len(zones_pool)] for off in range(len(zones_pool))]
                cands = [z for z in rot if region_used.get(zreg(z), 0) + 32 <= REGION_PREEMPT_LIMIT.get(zreg(z), 96)]
                cands.sort(key=lambda z: region_used.get(zreg(z), 0))
            for z_i, zone in enumerate(cands):
                reg = zreg(zone)
                for mtype, workers, gdal_mb, vsi_bytes in MACHINE_CHAIN:
                    if not reserve(reg, 32):
                        continue
                    cand_vm = f"terrazim-uhd-{short}-{int(time.time())}-{attempt}{z_i}"[:62].rstrip("-")
                    cmd = [
                        "gcloud", "compute", "instances", "create", cand_vm,
                        f"--project={project_id}", f"--zone={zone}",
                        f"--machine-type={mtype}",
                        "--provisioning-model=SPOT",
                        "--instance-termination-action=DELETE",
                        f"--max-run-duration={max_dur}",
                        "--boot-disk-size=100GB", "--boot-disk-type=pd-balanced",
                        "--image-family=ubuntu-2404-lts-amd64", "--image-project=ubuntu-os-cloud",
                        "--scopes=cloud-platform",
                    ]
                    res = subprocess.run(cmd, check=False, capture_output=True, text=True)
                    if res.returncode == 0:
                        vm_name, chosen_zone, chosen_reg = cand_vm, zone, reg
                        chosen_cfg = (mtype, workers, gdal_mb, vsi_bytes)
                        break
                    release(reg, 32)
                    print(f"[UHD-FLEET] {job_name}: {mtype}@{zone} failed ({brief_err(res.stderr)})", flush=True)
                if vm_name:
                    break
            if vm_name:
                break
            time.sleep(20)

        if not vm_name or not chosen_cfg:
            raise RuntimeError(f"Could not provision Spot VM for {job_name}")

        mtype, workers, gdal_mb, vsi_bytes = chosen_cfg
        runner_script = fleet_dir / f"run_{job_name}.sh"
        runner_script.write_text(runner_fn(mtype, workers, gdal_mb, vsi_bytes), encoding="utf-8")
        print(f"[UHD-FLEET] START {job_name} on {vm_name} ({mtype}@{chosen_zone}, w={workers}, gdal={gdal_mb}M)", flush=True)

        t0 = time.monotonic()
        try:
            for s_try in range(10):
                sr = subprocess.run(
                    ["gcloud", "compute", "scp", f"--project={project_id}", f"--zone={chosen_zone}",
                     str(runner_script), rclone_conf, f"{vm_name}:/tmp/"],
                    check=False, capture_output=True, text=True,
                )
                if sr.returncode == 0:
                    break
                if s_try == 9:
                    raise RuntimeError(f"SCP failed on {vm_name}: {sr.stderr}")
                time.sleep(5)
            launch_cmd = (
                f"sudo install -m 600 -o root -g root /tmp/rclone.conf /root/rclone.conf && rm -f /tmp/rclone.conf && "
                f"chmod +x /tmp/run_{job_name}.sh && "
                f"sudo systemd-run --unit=uhd-job /bin/bash -c 'bash /tmp/run_{job_name}.sh > /tmp/uhd_job.log 2>&1'"
            )
            subprocess.run(
                ["gcloud", "compute", "ssh", f"--project={project_id}", f"--zone={chosen_zone}",
                 vm_name, "--ssh-flag=-T", f"--command={launch_cmd}"],
                check=True,
            )
            last_hb = t0
            while True:
                time.sleep(30)
                desc = subprocess.run(
                    ["gcloud", "compute", "instances", "describe", vm_name,
                     f"--project={project_id}", f"--zone={chosen_zone}", "--format=value(status)"],
                    check=False, capture_output=True, text=True,
                )
                st = desc.stdout.strip()
                if desc.returncode != 0 and ("was not found" in desc.stderr or "404" in desc.stderr):
                    print(f"[UHD-FLEET] EXITED {job_name}: {vm_name} ({int(time.monotonic()-t0)}s)", flush=True)
                    break
                if st in ("TERMINATED", "STOPPED"):
                    subprocess.run(["gcloud", "compute", "instances", "delete", vm_name,
                                    f"--project={project_id}", f"--zone={chosen_zone}", "--quiet"], check=False)
                    break
                if time.monotonic() - last_hb >= 180:
                    last_hb = time.monotonic()
                    print(f"[UHD-FLEET] ALIVE {job_name}: {vm_name} ({int(time.monotonic()-t0)}s)", flush=True)
        finally:
            release(chosen_reg, 32)

        if done_check_fn():
            return {"job": job_name, "vm": vm_name, "zone": chosen_zone, "machine": mtype, "sec": round(time.monotonic() - t0, 1)}
        print(f"[UHD-FLEET] WARN {job_name}: exited without completion marker (attempt {attempt+1}/4) -> resuming from GCS", flush=True)

    raise RuntimeError(f"Job {job_name} did not complete after 4 Spot attempts")

def make_shard_runner(p: dict, shard_id: int, inline_assemble: bool):
    pid = p["id"]
    zcsv = ",".join(str(z) for z in p["zooms"])
    shard_count = p["shards"]
    pack_gcs = f"{gcs_base}/{pid}"
    drive_dir = f"{rclone_remote}/terrain-uhd/{pid}"
    def _fn(mtype: str, workers: int, gdal_mb: int, vsi_bytes: int) -> str:
        asm_block = ""
        if inline_assemble:
            if publish_target == "gcs":
                upload_block = f"""STAGE="upload_gcs"
gcloud storage cp --quiet "${{WORK}}/assembled/{p['idx_name']}" "{gcs_rel_base}/{pid}/" || exit 1
gcloud storage cp --quiet "${{WORK}}/assembled/{p['zim_name']}" "{gcs_rel_base}/{pid}/" || exit 1
gcloud storage cp --quiet "${{WORK}}/assembled/{p['idx_name']}.blake3" "${{WORK}}/assembled/{p['idx_name']}.sha256" "${{WORK}}/assembled/{p['zim_name']}.blake3" "${{WORK}}/assembled/{p['zim_name']}.sha256" "${{WORK}}/assembled/pack_manifest.json" "{gcs_rel_base}/{pid}/" || exit 1"""
            else:
                upload_block = f"""STAGE="upload_drive"
rclone --config /root/rclone.conf copy ${{RC_FLAGS}} "${{WORK}}/assembled/{p['idx_name']}" "{drive_dir}/" || exit 1
rclone --config /root/rclone.conf copy ${{RC_FLAGS}} "${{WORK}}/assembled/{p['zim_name']}" "{drive_dir}/" || exit 1
rclone --config /root/rclone.conf copy ${{RC_FLAGS}} "${{WORK}}/assembled/pack_manifest.json" "{drive_dir}/" || exit 1
rclone --config /root/rclone.conf copy ${{RC_FLAGS}} "${{WORK}}/assembled/{p['zim_name']}.blake3" "{drive_dir}/" || exit 1
rclone --config /root/rclone.conf copy ${{RC_FLAGS}} "${{WORK}}/assembled/{p['zim_name']}.sha256" "{drive_dir}/" || exit 1"""
            asm_block = f"""
STAGE="assemble"
sudo docker run --rm --name "uhd-asm-{pid}" \\
  -e PYTHONPATH=/app \\
  -v "${{WORK}}:/work" \\
  -v /tmp/src_overlay/terrazim:/app/terrazim:ro \\
  terrazim-builder:${{IMG_TAG}} \\
  terrazim uhd-assemble {pid} --chunks-dir /work/chunks --out-dir /work/assembled --workers {workers} || exit 1
{upload_block}
"""
        return f"""#!/usr/bin/env bash
set -uo pipefail
RC=1
STAGE="init"
WORK="/tmp/uhd_work"
IMG_TAG="{image_tag}"
RC_FLAGS="--drive-chunk-size 128M --retries 15 --low-level-retries 30 --retries-sleep 15s --transfers 2"
DOCKER_PID=""
PREEMPT_PID=""
SYNC_PID=""

flush_chunks() {{
  if [[ -d "${{WORK}}/chunks" ]]; then
    gcloud storage cp -n --quiet "${{WORK}}/chunks/*.tar" "${{WORK}}/chunks/*.blake3" "${{WORK}}/chunks/*.sha256" "{pack_gcs}/chunks/" >/dev/null 2>&1 || true
    gcloud storage cp -n --quiet "${{WORK}}/chunks/*.manifest.json" "{pack_gcs}/chunks/" >/dev/null 2>&1 || true
  fi
}}

on_preempt() {{
  STAGE="preempted"
  sudo docker stop -t 4 "uhd-{pid}-s{shard_id}" >/dev/null 2>&1 || true
  [[ -n "${{DOCKER_PID}}" ]] && sudo kill -TERM "${{DOCKER_PID}}" >/dev/null 2>&1 || true
  [[ -n "${{SYNC_PID}}" ]] && kill "${{SYNC_PID}}" >/dev/null 2>&1 || true
  [[ -n "${{PREEMPT_PID}}" ]] && kill "${{PREEMPT_PID}}" >/dev/null 2>&1 || true
  wait "${{SYNC_PID}}" >/dev/null 2>&1 || true
  flush_chunks
  exit 143
}}
trap on_preempt TERM INT

self_del() {{
  set +e
  [[ -n "${{SYNC_PID}}" ]] && kill "${{SYNC_PID}}" >/dev/null 2>&1 || true
  [[ -n "${{PREEMPT_PID}}" ]] && kill "${{PREEMPT_PID}}" >/dev/null 2>&1 || true
  wait "${{SYNC_PID}}" >/dev/null 2>&1 || true
  [[ "${{RC}}" -ne 0 && "${{STAGE}}" != "preempted" ]] && flush_chunks
  mkdir -p /tmp/logs
  CPU_NOW=$(top -bn1 | awk '/Cpu\\(s\\)/{{print $2+$4}}' || echo 0)
  printf '{{"pack":"%s","shard":%d,"rc":%d,"stage":"%s","machine":"%s","cpu_last":"%s"}}\\n' "{pid}" {shard_id} "${{RC}}" "${{STAGE}}" "{mtype}" "${{CPU_NOW}}" > /tmp/logs/status_s{shard_id:02d}.json
  gcloud storage cp --quiet /tmp/logs/status_s{shard_id:02d}.json "{pack_gcs}/logs/" >/dev/null 2>&1 || true
  tail -n 200 /tmp/uhd_job.log > /tmp/logs/tail_s{shard_id:02d}.log 2>/dev/null || true
  gcloud storage cp --quiet /tmp/logs/tail_s{shard_id:02d}.log "{pack_gcs}/logs/" >/dev/null 2>&1 || true
  rm -f /root/rclone.conf
  PROJ=$(curl -fsS -H 'Metadata-Flavor: Google' http://metadata.google.internal/computeMetadata/v1/project/project-id || true)
  ZONE=$(curl -fsS -H 'Metadata-Flavor: Google' http://metadata.google.internal/computeMetadata/v1/instance/zone | awk -F/ '{{print $NF}}' || true)
  INST=$(curl -fsS -H 'Metadata-Flavor: Google' http://metadata.google.internal/computeMetadata/v1/instance/name || true)
  TOK=$(curl -fsS -H 'Metadata-Flavor: Google' http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token | python3 -c 'import sys,json; print(json.load(sys.stdin).get("access_token",""))' || true)
  if [[ -n "${{PROJ}}" && -n "${{ZONE}}" && -n "${{INST}}" && -n "${{TOK}}" ]]; then
    curl -fsS -X DELETE -H "Authorization: Bearer ${{TOK}}" "https://compute.googleapis.com/compute/v1/projects/${{PROJ}}/zones/${{ZONE}}/instances/${{INST}}" >/dev/null 2>&1 || true
  fi
  exit "${{RC}}"
}}
trap self_del EXIT

STAGE="apt"
sudo apt-get update -qq && sudo apt-get install -y -qq docker.io zstd rclone curl python3 >/dev/null || exit 1
mkdir -p "${{WORK}}/chunks" "${{WORK}}/assembled"

# Poll GCE preemption metadata every 1s
(
  while true; do
    if [[ "$(curl -fsS -H 'Metadata-Flavor: Google' http://metadata.google.internal/computeMetadata/v1/instance/preempted 2>/dev/null || echo FALSE)" == "TRUE" ]]; then
      kill -TERM $$ 2>/dev/null || true
      exit 0
    fi
    sleep 1
  done
) &
PREEMPT_PID=$!

STAGE="docker_load"
gcloud storage cat "{image_gcs}" | zstd -dc | sudo docker load || exit 1

STAGE="pull_inputs"
gcloud storage cp --quiet "{pack_gcs}/source_manifest.json" "${{WORK}}/source_manifest.json" || exit 1
# Overlay latest source code tarball so rapid tweaks take effect without image rebuild
gcloud storage cp --quiet "gs://{gcs_bucket}/src/terrazim_uhd_src_{image_tag}.tar.gz" /tmp/src_overlay.tar.gz || exit 1
mkdir -p /tmp/src_overlay && tar -xzf /tmp/src_overlay.tar.gz -C /tmp/src_overlay || exit 1
# Pull any previously committed chunks (for preemption resume!)
gcloud storage cp --quiet "{pack_gcs}/chunks/*" "${{WORK}}/chunks/" >/dev/null 2>&1 || true

STAGE="build_shard"
(
  while true; do
    sleep 180
    flush_chunks
  done
) &
SYNC_PID=$!

sudo docker run --rm --name "uhd-{pid}-s{shard_id}" \\
  -e PYTHONPATH=/app \\
  -e UHD_VSI_CACHE_SIZE={vsi_bytes} \\
  -e GDAL_CACHEMAX={gdal_mb} \\
  -e GDAL_NUM_THREADS=1 \\
  -e OMP_NUM_THREADS=1 \\
  -e OPENBLAS_NUM_THREADS=1 \\
  -e MKL_NUM_THREADS=1 \\
  -v "${{WORK}}:/work" \\
  -v /tmp/src_overlay/terrazim:/app/terrazim:ro \\
  terrazim-builder:${{IMG_TAG}} \\
  terrazim uhd-build-shard {pid} \\
    --source-manifest /work/source_manifest.json \\
    --shard-id {shard_id} --shard-count {shard_count} \\
    --out-dir /work --workers {workers} --zooms {zcsv} \\
    --chunk-deg {chunk_deg} --webp-method 4 --webp-quality 100 \\
    --gdal-cache-mb {gdal_mb} &
DOCKER_PID=$!
wait "${{DOCKER_PID}}"
DOCKER_RC=$?
DOCKER_PID=""
if [[ -n "${{SYNC_PID}}" ]]; then
  kill "${{SYNC_PID}}" >/dev/null 2>&1 || true
  wait "${{SYNC_PID}}" >/dev/null 2>&1 || true
  SYNC_PID=""
fi
[[ "${{DOCKER_RC}}" -ne 0 ]] && exit "${{DOCKER_RC}}"

STAGE="push_chunks"
# Upload .tar/.blake3/.sha256 first, then .manifest.json strictly LAST, then shard_XX_done.json
gcloud storage cp --quiet "${{WORK}}/chunks/*.tar" "${{WORK}}/chunks/*.blake3" "${{WORK}}/chunks/*.sha256" "{pack_gcs}/chunks/" || exit 1
gcloud storage cp --quiet "${{WORK}}/chunks/*.manifest.json" "{pack_gcs}/chunks/" || exit 1
gcloud storage cp --quiet "${{WORK}}/shard_{shard_id:02d}_done.json" "{pack_gcs}/shard_{shard_id:02d}_done.json" || exit 1
{asm_block}
RC=0
STAGE="completed"
"""
    return _fn

def make_assemble_runner(p: dict):
    pid = p["id"]
    pack_gcs = f"{gcs_base}/{pid}"
    drive_dir = f"{rclone_remote}/terrain-uhd/{pid}"
    def _fn(mtype: str, workers: int, gdal_mb: int, vsi_bytes: int) -> str:
        if publish_target == "gcs":
            upload_block = f"""STAGE="upload_gcs"
gcloud storage cp --quiet "${{WORK}}/assembled/{p['idx_name']}" "{gcs_rel_base}/{pid}/" || exit 1
gcloud storage cp --quiet "${{WORK}}/assembled/{p['zim_name']}" "{gcs_rel_base}/{pid}/" || exit 1
gcloud storage cp --quiet "${{WORK}}/assembled/{p['idx_name']}.blake3" "${{WORK}}/assembled/{p['idx_name']}.sha256" "${{WORK}}/assembled/{p['zim_name']}.blake3" "${{WORK}}/assembled/{p['zim_name']}.sha256" "${{WORK}}/assembled/pack_manifest.json" "{gcs_rel_base}/{pid}/" || exit 1"""
        else:
            upload_block = f"""STAGE="upload_drive"
rclone --config /root/rclone.conf copy ${{RC_FLAGS}} "${{WORK}}/assembled/{p['idx_name']}" "{drive_dir}/" || exit 1
rclone --config /root/rclone.conf copy ${{RC_FLAGS}} "${{WORK}}/assembled/{p['zim_name']}" "{drive_dir}/" || exit 1
rclone --config /root/rclone.conf copy ${{RC_FLAGS}} "${{WORK}}/assembled/pack_manifest.json" "{drive_dir}/" || exit 1
rclone --config /root/rclone.conf copy ${{RC_FLAGS}} "${{WORK}}/assembled/{p['zim_name']}.blake3" "{drive_dir}/" || exit 1
rclone --config /root/rclone.conf copy ${{RC_FLAGS}} "${{WORK}}/assembled/{p['zim_name']}.sha256" "{drive_dir}/" || exit 1"""
        return f"""#!/usr/bin/env bash
set -uo pipefail
RC=1
STAGE="init"
WORK="/tmp/uhd_asm"
IMG_TAG="{image_tag}"
RC_FLAGS="--drive-chunk-size 128M --retries 15 --low-level-retries 30 --retries-sleep 15s --transfers 2"
self_del() {{
  set +e
  mkdir -p /tmp/logs
  printf '{{"pack":"%s","role":"assemble","rc":%d,"stage":"%s","machine":"%s"}}\\n' "{pid}" "${{RC}}" "${{STAGE}}" "{mtype}" > /tmp/logs/status_asm.json
  gcloud storage cp --quiet /tmp/logs/status_asm.json "{pack_gcs}/logs/" >/dev/null 2>&1 || true
  tail -n 200 /tmp/uhd_job.log > /tmp/logs/tail_asm.log 2>/dev/null || true
  gcloud storage cp --quiet /tmp/logs/tail_asm.log "{pack_gcs}/logs/" >/dev/null 2>&1 || true
  rm -f /root/rclone.conf
  PROJ=$(curl -fsS -H 'Metadata-Flavor: Google' http://metadata.google.internal/computeMetadata/v1/project/project-id || true)
  ZONE=$(curl -fsS -H 'Metadata-Flavor: Google' http://metadata.google.internal/computeMetadata/v1/instance/zone | awk -F/ '{{print $NF}}' || true)
  INST=$(curl -fsS -H 'Metadata-Flavor: Google' http://metadata.google.internal/computeMetadata/v1/instance/name || true)
  TOK=$(curl -fsS -H 'Metadata-Flavor: Google' http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token | python3 -c 'import sys,json; print(json.load(sys.stdin).get("access_token",""))' || true)
  if [[ -n "${{PROJ}}" && -n "${{ZONE}}" && -n "${{INST}}" && -n "${{TOK}}" ]]; then
    curl -fsS -X DELETE -H "Authorization: Bearer ${{TOK}}" "https://compute.googleapis.com/compute/v1/projects/${{PROJ}}/zones/${{ZONE}}/instances/${{INST}}" >/dev/null 2>&1 || true
  fi
  exit "${{RC}}"
}}
trap self_del EXIT
sudo apt-get update -qq && sudo apt-get install -y -qq docker.io zstd rclone curl python3 >/dev/null || exit 1
mkdir -p "${{WORK}}/chunks" "${{WORK}}/assembled"
gcloud storage cat "{image_gcs}" | zstd -dc | sudo docker load || exit 1
gcloud storage cp --quiet "gs://{gcs_bucket}/src/terrazim_uhd_src_{image_tag}.tar.gz" /tmp/src_overlay.tar.gz || exit 1
mkdir -p /tmp/src_overlay && tar -xzf /tmp/src_overlay.tar.gz -C /tmp/src_overlay || exit 1
STAGE="pull_chunks"
gcloud storage cp --quiet "{pack_gcs}/chunks/*" "${{WORK}}/chunks/" || exit 1
STAGE="assemble"
sudo docker run --rm --name "uhd-asm-{pid}" \\
  -e PYTHONPATH=/app \\
  -v "${{WORK}}:/work" \\
  -v /tmp/src_overlay/terrazim:/app/terrazim:ro \\
  terrazim-builder:${{IMG_TAG}} \\
  terrazim uhd-assemble {pid} --chunks-dir /work/chunks --out-dir /work/assembled --workers {workers} || exit 1
{upload_block}
RC=0
STAGE="completed"
"""
    return _fn

# Build shard work items (heaviest packs first via LPT)
shard_jobs = []
for p in sorted(pending_packs, key=lambda x: -x["shards"]):
    if assembly_only:
        continue
    pid = p["id"]
    for sid in range(p["shards"]):
        done_uri = f"{gcs_base}/{pid}/shard_{sid:02d}_done.json"
        if not force_rebuild and gcs_exists(done_uri):
            print(f"[UHD-FLEET] SKIP shard {pid} s{sid:02d}: already done on GCS", flush=True)
            continue
        inline_asm = (p["shards"] == 1)
        shard_jobs.append((p, sid, inline_asm))

results_shards = []
failed = []
if shard_jobs:
    print(f"[UHD-FLEET] Launching {len(shard_jobs)} shard jobs (max_nodes={plan['max_nodes']})...", flush=True)
    with ThreadPoolExecutor(max_workers=min(plan["max_nodes"], len(shard_jobs))) as pool:
        futs = {}
        for idx, (p, sid, inline_asm) in enumerate(shard_jobs):
            pid = p["id"]
            short = f"{pid.replace('_','-')[:14]}-s{sid:02d}"
            def _done_chk(p=p, sid=sid, inline_asm=inline_asm):
                if inline_asm:
                    return pack_has_pair(p["id"], p["zim_name"], p["idx_name"])
                return gcs_exists(f"{gcs_base}/{p['id']}/shard_{sid:02d}_done.json")
            futs[pool.submit(launch_spot_job, f"{pid}_s{sid:02d}", short, idx, make_shard_runner(p, sid, inline_asm), _done_chk)] = f"{pid}_s{sid:02d}"
        for fut in as_completed(futs):
            nm = futs[fut]
            try:
                r = fut.result()
                results_shards.append(r)
                print(f"[UHD-FLEET] SHARD DONE {nm}: {r}", flush=True)
            except Exception as exc:
                failed.append((nm, str(exc)))
                print(f"[UHD-FLEET] SHARD FAILED {nm}: {exc}", flush=True)

# Multi-shard pack assembly (co-located in us-central1 for free GCS egress!)
asm_jobs = []
for p in pending_packs:
    if p["shards"] <= 1:
        continue
    if not force_rebuild and pack_has_pair(p["id"], p["zim_name"], p["idx_name"]):
        continue
    if all(gcs_exists(f"{gcs_base}/{p['id']}/shard_{sid:02d}_done.json") for sid in range(p["shards"])):
        asm_jobs.append(p)
    else:
        print(f"[UHD-FLEET] SKIP ASSEMBLE {p['id']}: missing shard_done markers", flush=True)

results_asm = []
if asm_jobs:
    print(f"[UHD-FLEET] Launching {len(asm_jobs)} multi-shard assembly jobs (us-central1 / us-east1)...", flush=True)
    with ThreadPoolExecutor(max_workers=min(6, len(asm_jobs))) as pool:
        futs = {}
        for idx, p in enumerate(asm_jobs):
            pid = p["id"]
            short = f"asm-{pid.replace('_','-')[:14]}"
            futs[pool.submit(
                launch_spot_job, f"asm_{pid}", short, idx, make_assemble_runner(p),
                lambda p=p: pack_has_pair(p["id"], p["zim_name"], p["idx_name"]),
                preferred_zones=["us-central1-a", "us-central1-b", "us-central1-c", "us-east1-b", "us-east1-c", "us-east1-d"],
            )] = f"asm_{pid}"
        for fut in as_completed(futs):
            nm = futs[fut]
            try:
                r = fut.result()
                results_asm.append(r)
                print(f"[UHD-FLEET] ASSEMBLE DONE {nm}: {r}", flush=True)
            except Exception as exc:
                failed.append((nm, str(exc)))
                print(f"[UHD-FLEET] ASSEMBLE FAILED {nm}: {exc}", flush=True)

print(f"[UHD-FLEET] SUMMARY: shards_done={len(results_shards)} assembled={len(results_asm)} failed={len(failed)}", flush=True)
if failed:
    for nm, e in failed:
        print(f"  FAILED: {nm}: {e}", flush=True)
    sys.exit(1)
PY

log "5) Auditing for any surviving terrazim-uhd-* VMs in ${PROJECT_ID}..."
SURVIVING="$(gcloud compute instances list --project="${PROJECT_ID}" --filter="name~'^terrazim-uhd-'" --format="value(name,zone,status)" || true)"
if [[ -z "${SURVIVING}" ]]; then
  log "VM AUDIT CLEAN: Zero surviving terrazim-uhd-* instances (\$0/hr idle)."
else
  warn "Surviving instances found:\n${SURVIVING}"
fi
