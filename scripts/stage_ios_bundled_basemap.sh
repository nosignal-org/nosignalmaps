#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
DEST_DIR="${REPO_ROOT}/apps/mobile-companion/ios/App/App/BundledMaps"
SRC_DIR=""

usage() {
  cat <<EOF
Usage: $(basename "$0") [--src <dir>] [--dest <dir>]

Stages the ~11.9 MB Offline World Base Map (.zim + .zim.idx) into the iOS app bundle
as BundledMaps/nosignal_basemap_world.zim{,.idx} so zero-signal launch works out of the box.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --src)
      SRC_DIR="$2"
      shift 2
      ;;
    --dest)
      DEST_DIR="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

CANDIDATES=()
if [[ -n "${SRC_DIR}" ]]; then
  CANDIDATES+=("${SRC_DIR}")
fi
CANDIDATES+=(
  "${REPO_ROOT}/dist"
  "${REPO_ROOT}/../terrazim/dist"
)

FOUND_ZIM=""
FOUND_IDX=""
for dir in "${CANDIDATES[@]}"; do
  for stem in nosignal_basemap_world openmapzim_world_base; do
    if [[ -s "${dir}/${stem}.zim" && -s "${dir}/${stem}.zim.idx" ]]; then
      FOUND_ZIM="${dir}/${stem}.zim"
      FOUND_IDX="${dir}/${stem}.zim.idx"
      break 2
    fi
  done
done

if [[ -z "${FOUND_ZIM}" || -z "${FOUND_IDX}" ]]; then
  echo "ERROR: Could not find world basemap (.zim + .zim.idx) in: ${CANDIDATES[*]}" >&2
  exit 1
fi

mkdir -p "${DEST_DIR}"
cp -f "${FOUND_ZIM}" "${DEST_DIR}/nosignal_basemap_world.zim"
cp -f "${FOUND_IDX}" "${DEST_DIR}/nosignal_basemap_world.zim.idx"

ls -lh "${DEST_DIR}/nosignal_basemap_world.zim" "${DEST_DIR}/nosignal_basemap_world.zim.idx"
echo "Staged Offline World Base Map into ${DEST_DIR}"
