#!/usr/bin/env bash
# ==============================================================================
# TerraZIM ESA WorldCover RF Clutter / Topo Landcover Remote Builder
#
# Syncs pyproject.toml, deploy/builder/Dockerfile.builder, and terrazim/ to a
# remote x86_64 Docker host, builds `terrazim-builder`, downloads ESA WorldCover
# 2021 COGs once into a shared cache, and builds `rf_clutter_<region>.zim` (+ .idx)
# across a full wave using all CPU threads.
#
# Usage:
#   ./scripts/build_rf_clutter_remote.sh [WAVE] [MIN_ZOOM] [MAX_ZOOM] [PARALLEL_REGIONS] [WORKERS_PER_REGION] [HOST]
# Defaults:
#   WAVE=north-america
#   MIN_ZOOM=6
#   MAX_ZOOM=13
#   PARALLEL_REGIONS=4
#   WORKERS_PER_REGION=8
#   HOST=${TERRA_BUILDER_HOST:-user@builder.example.org}
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

WAVE="${1:-north-america}"
MIN_ZOOM="${2:-6}"
MAX_ZOOM="${3:-13}"
PARALLEL_REGIONS="${4:-4}"
WORKERS_PER_REGION="${5:-8}"
REMOTE_HOST="${6:-${TERRA_BUILDER_HOST:-user@builder.example.org}}"

REMOTE_BASE="${TERRA_BUILDER_BASE:-/mnt/runner-work/terrazim-builder}"
CACHE_DIR="${TERRA_WORLDCOVER_CACHE:-/mnt/runner-work/nosignal-builds/worldcover-cache}"
OUT_DIR="${TERRA_RF_CLUTTER_OUT:-/mnt/runner-work/nosignal-builds/2026-12/rf-clutter}"
IMAGE_NAME="terrazim-builder"

echo ">>> Wave              : ${WAVE} (z${MIN_ZOOM}-z${MAX_ZOOM})"
echo ">>> Parallelism       : ${PARALLEL_REGIONS} regions x ${WORKERS_PER_REGION} workers"
echo ">>> Remote host       : ${REMOTE_HOST}"
echo ">>> Remote cache dir  : ${CACHE_DIR}"
echo ">>> Remote output dir : ${OUT_DIR}"

ssh -o BatchMode=yes -o ConnectTimeout=10 "${REMOTE_HOST}" \
  "mkdir -p '${REMOTE_BASE}/deploy/builder' '${CACHE_DIR}' '${OUT_DIR}'"

rsync -az "${REPO_ROOT}/pyproject.toml" "${REMOTE_HOST}:${REMOTE_BASE}/pyproject.toml"
rsync -az "${REPO_ROOT}/deploy/builder/Dockerfile.builder" "${REMOTE_HOST}:${REMOTE_BASE}/deploy/builder/Dockerfile.builder"
rsync -az --delete --exclude='__pycache__' --exclude='*.pyc' \
  "${REPO_ROOT}/terrazim/" "${REMOTE_HOST}:${REMOTE_BASE}/terrazim/"

ssh -o BatchMode=yes -o ConnectTimeout=10 "${REMOTE_HOST}" bash -s -- \
  "${REMOTE_BASE}" "${IMAGE_NAME}" "${CACHE_DIR}" "${OUT_DIR}" \
  "${WAVE}" "${MIN_ZOOM}" "${MAX_ZOOM}" "${PARALLEL_REGIONS}" "${WORKERS_PER_REGION}" <<'EOF'
set -euo pipefail

REMOTE_BASE="$1"
IMAGE_NAME="$2"
CACHE_DIR="$3"
OUT_DIR="$4"
WAVE="$5"
MIN_ZOOM="$6"
MAX_ZOOM="$7"
PARALLEL_REGIONS="$8"
WORKERS_PER_REGION="$9"

if docker info >/dev/null 2>&1; then
  DOCKER="docker"
elif sudo -n docker info >/dev/null 2>&1; then
  DOCKER="sudo docker"
else
  DOCKER="sudo docker"
fi

echo ">>> Building ${IMAGE_NAME} Docker image on $(hostname)..."
${DOCKER} build \
  -f "${REMOTE_BASE}/deploy/builder/Dockerfile.builder" \
  -t "${IMAGE_NAME}" \
  "${REMOTE_BASE}"

echo ">>> Running build-rf-clutter-wave (${WAVE}, z${MIN_ZOOM}-z${MAX_ZOOM})..."
${DOCKER} run --rm \
  --name "terrazim-rf-clutter-${WAVE}" \
  -u "$(id -u):$(id -g)" \
  -v "${CACHE_DIR}:/cache" \
  -v "${OUT_DIR}:/out" \
  -e GDAL_CACHEMAX=256 \
  -e OMP_NUM_THREADS=1 \
  -e GDAL_NUM_THREADS=1 \
  -e OPENBLAS_NUM_THREADS=1 \
  "${IMAGE_NAME}" \
  terrazim build-rf-clutter-wave \
    --wave "${WAVE}" \
    --min-zoom "${MIN_ZOOM}" \
    --max-zoom "${MAX_ZOOM}" \
    --parallel-regions "${PARALLEL_REGIONS}" \
    --workers-per-region "${WORKERS_PER_REGION}" \
    --download-workers 24 \
    --cache-dir /cache \
    --out-dir /out \
    --skip-existing \
    --summary-json "/out/${WAVE//-/_}_rf_clutter_summary.json"
EOF
