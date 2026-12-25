#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

LIBZIM_VERSION="${LIBZIM_VERSION:-9.2.3}"
DEST_DIR="${REPO_ROOT}/apps/mobile-companion/ios/NoSignalNative/Frameworks/Libzim.xcframework"
ARCHIVE_URL="${LIBZIM_XCFRAMEWORK_URL:-https://download.kiwix.org/release/libzim/libzim_xcframework-${LIBZIM_VERSION}.tar.gz}"
EXPECTED_SHA256="${LIBZIM_XCFRAMEWORK_SHA256:-}"
VERIFY_ONLY=0

usage() {
  cat <<EOF
Usage: $(basename "$0") [options]

Stages and verifies Apple Libzim.xcframework for Day-1 iOS OpenZIM support.

Options:
  --version <ver>     libzim XCFramework version (default: ${LIBZIM_VERSION})
  --url <url>         Override download archive URL (.tar.gz or .zip)
  --sha256 <hex>      Optional SHA-256 digest to verify downloaded archive
  --dest <path>       Target Libzim.xcframework directory
  --verify-only       Verify existing staged Libzim.xcframework without downloading
  -h, --help          Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --version)
      LIBZIM_VERSION="$2"
      ARCHIVE_URL="https://download.kiwix.org/release/libzim/libzim_xcframework-${LIBZIM_VERSION}.tar.gz"
      shift 2
      ;;
    --url)
      ARCHIVE_URL="$2"
      shift 2
      ;;
    --sha256)
      EXPECTED_SHA256="$2"
      shift 2
      ;;
    --dest)
      DEST_DIR="$2"
      shift 2
      ;;
    --verify-only)
      VERIFY_ONLY=1
      shift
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

verify_xcframework() {
  local fw_dir="$1"
  if [[ ! -d "${fw_dir}" ]]; then
    echo "ERROR: Libzim.xcframework not found at ${fw_dir}" >&2
    return 1
  fi
  if [[ ! -f "${fw_dir}/Info.plist" ]]; then
    echo "ERROR: Missing Info.plist inside ${fw_dir}" >&2
    return 1
  fi
  local slice_count=0
  for slice in "${fw_dir}"/ios-*; do
    if [[ -d "${slice}" ]]; then
      slice_count=$((slice_count + 1))
    fi
  done
  if [[ "${slice_count}" -lt 1 ]]; then
    echo "ERROR: No iOS architecture slices found in ${fw_dir}" >&2
    return 1
  fi
  echo "Verified Libzim.xcframework at ${fw_dir} (${slice_count} iOS slice(s))."
}

if [[ "${VERIFY_ONLY}" -eq 1 ]]; then
  verify_xcframework "${DEST_DIR}"
  exit 0
fi

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "${TMP_DIR}"' EXIT

ARCHIVE_FILE="${TMP_DIR}/libzim_xcframework.tar.gz"
if [[ "${ARCHIVE_URL}" == *.zip ]]; then
  ARCHIVE_FILE="${TMP_DIR}/libzim_xcframework.zip"
fi

echo "Fetching Libzim.xcframework (${LIBZIM_VERSION}) from ${ARCHIVE_URL} ..."
curl -fsSL --retry 3 --connect-timeout 15 "${ARCHIVE_URL}" -o "${ARCHIVE_FILE}"

if [[ -n "${EXPECTED_SHA256}" ]]; then
  ACTUAL_SHA256="$(shasum -a 256 "${ARCHIVE_FILE}" | awk '{print $1}')"
  if [[ "${ACTUAL_SHA256}" != "${EXPECTED_SHA256}" ]]; then
    echo "ERROR: SHA-256 mismatch: expected ${EXPECTED_SHA256}, got ${ACTUAL_SHA256}" >&2
    exit 1
  fi
  echo "Verified archive SHA-256: ${ACTUAL_SHA256}"
fi

EXTRACT_DIR="${TMP_DIR}/extracted"
mkdir -p "${EXTRACT_DIR}"
if [[ "${ARCHIVE_FILE}" == *.zip ]]; then
  unzip -q "${ARCHIVE_FILE}" -d "${EXTRACT_DIR}"
else
  tar -xzf "${ARCHIVE_FILE}" -C "${EXTRACT_DIR}"
fi

FOUND_FW="$(find "${EXTRACT_DIR}" -maxdepth 4 -type d -name "Libzim.xcframework" | head -n 1)"
if [[ -z "${FOUND_FW}" ]]; then
  echo "ERROR: Could not locate Libzim.xcframework inside downloaded archive." >&2
  exit 1
fi

mkdir -p "$(dirname "${DEST_DIR}")"
rm -rf "${DEST_DIR}"
cp -R "${FOUND_FW}" "${DEST_DIR}"

verify_xcframework "${DEST_DIR}"
echo "Done. Next: cd $(dirname "${DEST_DIR}")/.. && swift build"
