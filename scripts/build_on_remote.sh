#!/usr/bin/env bash
# Scale TerraZIM sample builds (National Forest, County, or Full State) onto a
# remote x86_64 Docker/Python build host before optionally bursting to cloud Spot.
#
# Usage:
#   ./scripts/build_on_remote.sh [HOST] [REMOTE_DIR] [WORKERS] [REPO_URL]
# Example:
#   ./scripts/build_on_remote.sh user@builder.example.org ~/src/terrazim 16

set -euo pipefail

REMOTE_HOST="${1:-${TERRA_BUILDER_HOST:-user@builder.example.org}}"
REMOTE_DIR="${2:-~/src/terrazim}"
WORKERS="${3:-16}"
REPO_URL="${4:-${TERRA_REPO_URL:-https://github.com/your-org/terrazim.git}}"

echo ">>> Scaling TerraZIM sample build on ${REMOTE_HOST} (${REMOTE_DIR}, workers=${WORKERS})"

ssh -o BatchMode=yes -o ConnectTimeout=10 "${REMOTE_HOST}" bash -s -- "${REPO_URL}" "${REMOTE_DIR}" "${WORKERS}" <<'EOF'
set -euo pipefail
REPO_URL="$1"
REMOTE_DIR="$2"
WORKERS="$3"

mkdir -p "$(dirname "${REMOTE_DIR}")"
if [ -d "${REMOTE_DIR}/.git" ]; then
  git -C "${REMOTE_DIR}" fetch origin main
  git -C "${REMOTE_DIR}" checkout main
  git -C "${REMOTE_DIR}" pull --ff-only origin main
else
  git clone --branch main "${REPO_URL}" "${REMOTE_DIR}"
fi

cd "${REMOTE_DIR}"
if [ ! -d ".venv" ]; then
  uv venv
fi
uv pip install --python .venv/bin/python -e ".[dev]"

if [ -d "viewer" ] && command -v npm >/dev/null 2>&1; then
  (cd viewer && npm ci --no-audit --no-fund && npm run build)
fi

.venv/bin/terrazim fetch-pilot
.venv/bin/terrazim build-pilot --workers "${WORKERS}"
if [ -d "viewer/dist" ]; then
  mkdir -p dist/yosemite/data
  cp -R viewer/dist/* dist/yosemite/
  cp data/yosemite/backcountry_pois.geojson dist/yosemite/data/backcountry_pois.geojson
  .venv/bin/terrazim pack-zim --workers "${WORKERS}"
fi
.venv/bin/terrazim estimate-storage
.venv/bin/pytest tests/test_terrain_rgb.py tests/test_zim_and_pmtiles.py tests/test_storage_model.py -v
EOF
