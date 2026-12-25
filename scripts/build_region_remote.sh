#!/usr/bin/env bash
# ==============================================================================
# TerraZIM Multi-Region Docker Builder on a Remote x86_64 Host
#
# Syncs pyproject.toml, terrazim/, deploy/builder/Dockerfile.builder, and
# viewer/dist/ to /mnt/runner-work/terrazim-builder/ on the target host, builds the
# `terrazim-builder` Docker image, executes `terrazim build-region ... --pack-zim`
# against `/out`, and prints disk headroom, manifest.json summary, and sizes.
#
# Usage:
#   ./scripts/build_region_remote.sh [REGION_SLUG] [WORKERS] [SLOPE_THRESHOLD_DEG] [HOST]
# Defaults:
#   REGION_SLUG=us-nc-pisgah
#   WORKERS=16
#   SLOPE_THRESHOLD_DEG=0
#   HOST=${TERRA_BUILDER_HOST:-user@builder.example.org}
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

REGION_SLUG="${1:-us-nc-pisgah}"
WORKERS="${2:-16}"
SLOPE_DEG="${3:-0}"
REMOTE_HOST="${4:-${TERRA_BUILDER_HOST:-user@builder.example.org}}"

REMOTE_BASE="${TERRA_BUILDER_BASE:-/mnt/runner-work/terrazim-builder}"
IMAGE_NAME="terrazim-builder"
ZIM_FILENAME="terrazim_${REGION_SLUG//-/_}.zim"

if [[ ! -d "${REPO_ROOT}/viewer/dist" ]]; then
  echo "ERROR: ${REPO_ROOT}/viewer/dist not found. Build the viewer first (cd viewer && npm run build)." >&2
  exit 1
fi

echo ">>> Target region : ${REGION_SLUG}"
echo ">>> Workers       : ${WORKERS}"
echo ">>> Slope mask    : ${SLOPE_DEG} deg"
echo ">>> Remote host   : ${REMOTE_HOST} (${REMOTE_BASE})"

ssh -o BatchMode=yes -o ConnectTimeout=10 "${REMOTE_HOST}" \
  "mkdir -p '${REMOTE_BASE}/deploy/builder' '${REMOTE_BASE}/viewer/dist' '${REMOTE_BASE}/out/${REGION_SLUG}'"

rsync -az "${REPO_ROOT}/pyproject.toml" "${REMOTE_HOST}:${REMOTE_BASE}/pyproject.toml"
rsync -az "${REPO_ROOT}/deploy/builder/Dockerfile.builder" "${REMOTE_HOST}:${REMOTE_BASE}/deploy/builder/Dockerfile.builder"
rsync -az --delete --exclude='__pycache__' --exclude='*.pyc' \
  "${REPO_ROOT}/terrazim/" "${REMOTE_HOST}:${REMOTE_BASE}/terrazim/"
rsync -az --delete \
  "${REPO_ROOT}/viewer/dist/" "${REMOTE_HOST}:${REMOTE_BASE}/viewer/dist/"

ssh -o BatchMode=yes -o ConnectTimeout=10 "${REMOTE_HOST}" bash -s -- \
  "${REMOTE_BASE}" "${IMAGE_NAME}" "${REGION_SLUG}" "${WORKERS}" "${SLOPE_DEG}" "${ZIM_FILENAME}" <<'EOF'
set -euo pipefail

REMOTE_BASE="$1"
IMAGE_NAME="$2"
REGION_SLUG="$3"
WORKERS="$4"
SLOPE_DEG="$5"
ZIM_FILENAME="$6"

if docker info >/dev/null 2>&1; then
  DOCKER="docker"
elif sudo -n docker info >/dev/null 2>&1; then
  DOCKER="sudo docker"
else
  echo ">>> Passwordless docker unavailable; falling back to sudo docker"
  DOCKER="sudo docker"
fi

echo ">>> Disk headroom BEFORE build:"
df -h /

echo ">>> Building ${IMAGE_NAME} Docker image on $(hostname)..."
${DOCKER} build \
  -f "${REMOTE_BASE}/deploy/builder/Dockerfile.builder" \
  -t "${IMAGE_NAME}" \
  "${REMOTE_BASE}"

echo ">>> Running terrazim build-region for ${REGION_SLUG}..."
${DOCKER} run --rm \
  -v "${REMOTE_BASE}/out:/out" \
  -v "${REMOTE_BASE}/viewer/dist:/app/viewer_dist:ro" \
  -e GDAL_CACHEMAX=256 \
  "${IMAGE_NAME}" \
  terrazim build-region "$REGION_SLUG" \
    --workers "$WORKERS" \
    --selective-lidar-slope-deg "$SLOPE_DEG" \
    --viewer-dir /app/viewer_dist \
    --dist-dir /out/"$REGION_SLUG" \
    --zim-path /out/"${ZIM_FILENAME}" \
    --pack-zim

echo ">>> Disk headroom AFTER build:"
df -h /

echo ">>> Manifest summary (${REMOTE_BASE}/out/${REGION_SLUG}/manifest.json):"
python3 - "${REMOTE_BASE}/out/${REGION_SLUG}/manifest.json" <<'PY'
import json
import sys
from pathlib import Path

mpath = Path(sys.argv[1])
if not mpath.exists():
    print(f"WARN: manifest.json not found at {mpath}")
    sys.exit(0)

m = json.loads(mpath.read_text(encoding="utf-8"))
summary = {
    "region": m.get("region"),
    "bbox": m.get("bbox"),
    "area_km2": m.get("area_km2"),
    "elev_min_m": m.get("elev_min_m"),
    "elev_max_m": m.get("elev_max_m"),
    "wall_clock_seconds": m.get("wall_clock_seconds"),
    "tiles_per_second": m.get("tiles_per_second"),
    "peak_scratch_bytes": m.get("peak_scratch_bytes"),
    "chunks_processed": m.get("chunks_processed"),
    "sources": (m.get("sources") or {}).get("counts"),
    "tiers": {
        k: {
            "tile_count": v.get("tile_count"),
            "total_bytes": v.get("total_bytes"),
        }
        for k, v in (m.get("tiers") or {}).items()
    },
}
print(json.dumps(summary, indent=2))
PY

echo ">>> Output artifacts (.zim & .pmtiles):"
ls -lh "${REMOTE_BASE}/out/${ZIM_FILENAME}" 2>/dev/null || echo "WARN: missing ${REMOTE_BASE}/out/${ZIM_FILENAME}"
find "${REMOTE_BASE}/out/${REGION_SLUG}" -maxdepth 2 \( -name '*.pmtiles' -o -name '*.zim' \) -exec ls -lh {} + || true
EOF
