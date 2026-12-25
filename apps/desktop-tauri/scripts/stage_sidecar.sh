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
