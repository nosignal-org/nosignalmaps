#!/usr/bin/env bash
set -euo pipefail

# Stage a prebuilt nosignalmesh-node binary into src-tauri/binaries/ with the
# exact target-triple suffix required by Tauri v2's `bundle.externalBin`.
#
# Usage:
#   ./scripts/stage_sidecar.sh [SOURCE_BINARY] [TARGET_TRIPLE]
#
# Examples:
#   ./scripts/stage_sidecar.sh
#   ./scripts/stage_sidecar.sh /path/to/nosignalmesh-node aarch64-apple-darwin
#   ./scripts/stage_sidecar.sh /path/to/nosignalmesh-node.exe x86_64-pc-windows-msvc

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
REPO_ROOT="$(cd "${APP_DIR}/../.." && pwd)"
DEST_DIR="${APP_DIR}/src-tauri/binaries"

TARGET_TRIPLE="${2:-$(rustc -vV | awk '/^host:/ { print $2 }')}"
if [[ -z "${TARGET_TRIPLE}" ]]; then
  echo "ERROR: could not determine Rust host target triple" >&2
  exit 1
fi

EXT=""
if [[ "${TARGET_TRIPLE}" == *"windows"* ]]; then
  EXT=".exe"
fi

SOURCE_BIN="${1:-}"
if [[ -z "${SOURCE_BIN}" ]]; then
  CANDIDATES=(
    "${REPO_ROOT}/rust/openmapzim-iroh/target/${TARGET_TRIPLE}/release/nosignalmesh-node${EXT}"
    "${REPO_ROOT}/rust/openmapzim-iroh/target/release/nosignalmesh-node${EXT}"
    "${REPO_ROOT}/rust/openmapzim-iroh/target/debug/nosignalmesh-node${EXT}"
  )
  for cand in "${CANDIDATES[@]}"; do
    if [[ -f "${cand}" ]]; then
      SOURCE_BIN="${cand}"
      break
    fi
  done
fi

if [[ -z "${SOURCE_BIN}" || ! -f "${SOURCE_BIN}" ]]; then
  echo "ERROR: nosignalmesh-node binary not found." >&2
  echo "Build it first:" >&2
  echo "  cargo build --manifest-path rust/openmapzim-iroh/Cargo.toml --release --no-default-features --features server --bin nosignalmesh-node" >&2
  exit 1
fi

mkdir -p "${DEST_DIR}"
DEST_BIN="${DEST_DIR}/nosignalmesh-node-${TARGET_TRIPLE}${EXT}"
cp -f "${SOURCE_BIN}" "${DEST_BIN}"
if [[ -z "${EXT}" ]]; then
  chmod +x "${DEST_BIN}"
fi

echo "Staged sidecar: ${DEST_BIN} ($(wc -c < "${DEST_BIN}" | tr -d ' ') bytes)"

# Also stage starter UI .zim packs + global world basemap (verified SHA-256) so first-launch Desktop never opens empty.
STARTER_DEST="${APP_DIR}/src-tauri/resources/starter-zims"
mkdir -p "${STARTER_DEST}"

WORLD_BASE_SHA256="34294a2e7599ba4bf86facfd8d9c2792cc4068088daba80b4b6814e6f830396d"
WORLD_BASE_URL="https://packs.nosignalmaps.com/packs/maps/basemap/2026-12/openmapzim_world_base.zim"
WORLD_BASE_IDX_URL="https://packs.nosignalmaps.com/packs/maps/basemap/2026-12/openmapzim_world_base.zim.idx"

verify_sha256() {
  local file="$1"
  local expected="$2"
  local actual=""
  if command -v sha256sum >/dev/null 2>&1; then
    actual="$(sha256sum "${file}" | awk '{print $1}')"
  elif command -v shasum >/dev/null 2>&1; then
    actual="$(shasum -a 256 "${file}" | awk '{print $1}')"
  else
    actual="$(python3 -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "${file}")"
  fi
  [[ "${actual}" == "${expected}" ]]
}

for starter in openmapzim_viewer.zim nosignal_ui_drive.zim nosignal_ui_ham.zim; do
  for cand in \
    "${REPO_ROOT}/dist/${starter}" \
    "${REPO_ROOT}/dist/ui/${starter}"
  do
    if [[ -f "${cand}" ]]; then
      cp -f "${cand}" "${STARTER_DEST}/${starter}"
      echo "Staged starter UI ZIM: ${STARTER_DEST}/${starter} ($(wc -c < "${STARTER_DEST}/${starter}" | tr -d ' ') bytes)"
      break
    fi
  done
done

# Stage openmapzim_world_base.zim (prefer verified local copy, fallback to HTTPS download + SHA-256 check)
WORLD_DEST="${STARTER_DEST}/openmapzim_world_base.zim"
WORLD_FOUND=0
for cand in \
  "${WORLD_DEST}" \
  "${REPO_ROOT}/dist/openmapzim_world_base.zim" \
  "${REPO_ROOT}/downloads/openmapzim_world_base.zim" \
  "${REPO_ROOT}/apps/mobile-companion/ios/App/App/BundledMaps/nosignal_basemap_world.zim"
do
  if [[ -f "${cand}" ]] && verify_sha256 "${cand}" "${WORLD_BASE_SHA256}"; then
    if [[ "${cand}" != "${WORLD_DEST}" ]]; then
      cp -f "${cand}" "${WORLD_DEST}"
    fi
    WORLD_FOUND=1
    break
  fi
done
if [[ "${WORLD_FOUND}" -eq 0 ]]; then
  echo "Downloading openmapzim_world_base.zim from ${WORLD_BASE_URL}..."
  curl -fsSL --retry 3 -o "${WORLD_DEST}.part" "${WORLD_BASE_URL}"
  if ! verify_sha256 "${WORLD_DEST}.part" "${WORLD_BASE_SHA256}"; then
    rm -f "${WORLD_DEST}.part"
    echo "ERROR: SHA-256 mismatch for openmapzim_world_base.zim (expected ${WORLD_BASE_SHA256})" >&2
    exit 1
  fi
  mv -f "${WORLD_DEST}.part" "${WORLD_DEST}"
fi
echo "Staged world basemap ZIM: ${WORLD_DEST} ($(wc -c < "${WORLD_DEST}" | tr -d ' ') bytes, SHA-256 verified)"

# Stage companion openmapzim_world_base.zim.idx
WORLD_IDX_DEST="${STARTER_DEST}/openmapzim_world_base.zim.idx"
WORLD_IDX_FOUND=0
for cand in \
  "${WORLD_IDX_DEST}" \
  "${REPO_ROOT}/dist/openmapzim_world_base.zim.idx" \
  "${REPO_ROOT}/downloads/openmapzim_world_base.zim.idx" \
  "${REPO_ROOT}/apps/mobile-companion/ios/App/App/BundledMaps/nosignal_basemap_world.zim.idx"
do
  if [[ -f "${cand}" ]]; then
    if [[ "${cand}" != "${WORLD_IDX_DEST}" ]]; then
      cp -f "${cand}" "${WORLD_IDX_DEST}"
    fi
    WORLD_IDX_FOUND=1
    break
  fi
done
if [[ "${WORLD_IDX_FOUND}" -eq 0 ]]; then
  echo "Downloading openmapzim_world_base.zim.idx from ${WORLD_BASE_IDX_URL}..."
  curl -fsSL --retry 3 -o "${WORLD_IDX_DEST}.part" "${WORLD_BASE_IDX_URL}"
  mv -f "${WORLD_IDX_DEST}.part" "${WORLD_IDX_DEST}"
fi
echo "Staged world basemap idx: ${WORLD_IDX_DEST} ($(wc -c < "${WORLD_IDX_DEST}" | tr -d ' ') bytes)"
