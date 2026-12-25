#!/usr/bin/env bash
set -euo pipefail

export PATH="${HOME}/.cargo/bin:${PATH}"

if [[ -z "${ANDROID_HOME:-}" ]]; then
  if [[ -d "${HOME}/Library/Android/sdk" ]]; then
    export ANDROID_HOME="${HOME}/Library/Android/sdk"
  elif [[ -d "/opt/homebrew/share/android-commandlinetools" ]]; then
    export ANDROID_HOME="/opt/homebrew/share/android-commandlinetools"
  fi
fi

if [[ -z "${ANDROID_NDK_HOME:-}" && -n "${ANDROID_HOME:-}" && -d "${ANDROID_HOME}/ndk" ]]; then
  latest_ndk="$(find "${ANDROID_HOME}/ndk" -mindepth 1 -maxdepth 1 -type d 2>/dev/null | sort -V | tail -n 1 || true)"
  if [[ -n "${latest_ndk}" ]]; then
    export ANDROID_NDK_HOME="${latest_ndk}"
  fi
fi

# Build script for NoSignalMesh UniFFI mobile bindings (iOS XCFramework + Android .so/Kotlin).
# Supports:
#   --check          Verify toolchain, crate config, and installed rustup targets (exits 0).
#   --ios            Build aarch64-apple-ios + aarch64-apple-ios-sim, Swift bindings, and XCFramework.
#   --sync-ios       (With --ios) Copy NoSignalMeshFFI.xcframework into
#                    apps/mobile-companion/ios/NoSignalNative/Frameworks/ and write
#                    #if canImport(NoSignalMeshFFI)-wrapped NoSignalMesh.generated.swift into
#                    apps/mobile-companion/ios/NoSignalNative/Sources/NoSignalCapacitorPlugin/.
#   --android        Build lean arm64-v8a libopenmapzim_iroh.so (--no-default-features --features mobile)
#                    with 16 KB ELF alignment, stripped symbols, and Kotlin bindings.
#   --all-abis       (With --android) Also compile x86_64-linux-android alongside arm64-v8a.
#   --sync-android   (With --android) Copy libopenmapzim_iroh.so + Kotlin bindings into
#                    apps/mobile-companion/android/app/src/main/.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
CRATE_DIR="${REPO_ROOT}/rust/openmapzim-iroh"
OUT_DIR="${REPO_ROOT}/build/mobile-uniffi"

ALL_ABIS=0
SYNC_ANDROID=0
SYNC_IOS=0

usage() {
  cat <<'EOF'
Usage: build_mobile_uniffi.sh [--check | --ios [--sync-ios] | --android [--all-abis] [--sync-android]]

Options:
  --check          Check cargo, uniffi configuration, and optional iOS/Android targets.
  --ios            Build iOS static libraries, Swift bindings, and XCFramework.
  --sync-ios       With --ios, copy XCFramework + #if canImport-wrapped Swift bindings into apps/mobile-companion/ios/NoSignalNative/.
  --android        Build Android arm64-v8a mobile .so (16 KB aligned, stripped) and Kotlin bindings.
  --all-abis       With --android, also build x86_64-linux-android.
  --sync-android   With --android, copy .so and Kotlin bindings into apps/mobile-companion/android/.
  -h, --help       Show this help message.
EOF
}

has_workspace_bindgen() {
  [[ -f "${CRATE_DIR}/src/bin/uniffi_bindgen.rs" ]] && grep -Eq '^name[[:space:]]*=[[:space:]]*"uniffi-bindgen"' "${CRATE_DIR}/Cargo.toml"
}

find_ndk_tool() {
  local tool="$1"
  if [[ -n "${ANDROID_NDK_HOME:-}" ]]; then
    for host_tag in darwin-x86_64 darwin-arm64 linux-x86_64; do
      local candidate="${ANDROID_NDK_HOME}/toolchains/llvm/prebuilt/${host_tag}/bin/${tool}"
      if [[ -x "${candidate}" ]]; then
        echo "${candidate}"
        return 0
      fi
    done
  fi
  if command -v "${tool}" >/dev/null 2>&1; then
    command -v "${tool}"
    return 0
  fi
  return 1
}

verify_16kb_elf_alignment() {
  local so_path="$1"
  local readelf_bin
  if ! readelf_bin="$(find_ndk_tool llvm-readelf)"; then
    echo "WARN: llvm-readelf not found; skipping 16 KB ELF LOAD alignment check." >&2
    return 0
  fi
  echo "=== Verifying 16 KB ELF PT_LOAD alignment (${so_path}) ==="
  local load_lines
  load_lines="$("${readelf_bin}" -l "${so_path}" | awk '$1 == "LOAD"')"
  if [[ -z "${load_lines}" ]]; then
    echo "ERROR: no PT_LOAD segments found in ${so_path}" >&2
    exit 1
  fi
  echo "${load_lines}"
  while IFS= read -r line; do
    local align_hex
    align_hex="$(awk '{print $NF}' <<<"${line}")"
    local align_dec=$((align_hex))
    if (( align_dec < 16384 )); then
      echo "ERROR: PT_LOAD segment alignment ${align_hex} (${align_dec}) < 16384 (0x4000) in ${so_path}" >&2
      exit 1
    fi
  done <<<"${load_lines}"
  echo "16 KB ELF alignment verified (all PT_LOAD segments >= 0x4000)."
}

check_env() {
  echo "=== NoSignalMesh Mobile UniFFI Readiness Check ==="
  local cargo_ok="missing"
  local rustc_ok="missing"
  local uniffi_dep="missing"
  local rustup_ok="missing"
  local ios_arm64="missing"
  local ios_sim="missing"
  local android_arm64="missing"
  local android_x64="missing"
  local xcode_ok="missing"
  local ndk_ok="missing"
  local bindgen_ok="missing"

  if command -v cargo >/dev/null 2>&1; then
    cargo_ok="$(cargo --version)"
  else
    echo "ERROR: cargo is required but not found in PATH." >&2
    exit 1
  fi
  if command -v rustc >/dev/null 2>&1; then
    rustc_ok="$(rustc --version)"
  fi

  if grep -Eq '^uniffi[[:space:]]*=' "${CRATE_DIR}/Cargo.toml"; then
    uniffi_dep="$(grep -E '^uniffi[[:space:]]*=' "${CRATE_DIR}/Cargo.toml" | head -n 1)"
  else
    echo "ERROR: uniffi dependency missing from ${CRATE_DIR}/Cargo.toml." >&2
    exit 1
  fi

  if command -v rustup >/dev/null 2>&1; then
    rustup_ok="$(rustup --version 2>/dev/null | head -n 1)"
    local installed
    installed="$(rustup target list --installed 2>/dev/null || true)"
    grep -qx 'aarch64-apple-ios' <<<"${installed}" && ios_arm64="installed"
    grep -qx 'aarch64-apple-ios-sim' <<<"${installed}" && ios_sim="installed"
    grep -qx 'aarch64-linux-android' <<<"${installed}" && android_arm64="installed"
    grep -qx 'x86_64-linux-android' <<<"${installed}" && android_x64="installed"
  fi

  command -v xcodebuild >/dev/null 2>&1 && xcode_ok="available"
  if cargo ndk --version >/dev/null 2>&1; then
    ndk_ok="$(cargo ndk --version 2>/dev/null | head -n 1)"
  fi
  if has_workspace_bindgen; then
    bindgen_ok="workspace binary (src/bin/uniffi_bindgen.rs, --features bindgen)"
  elif command -v uniffi-bindgen >/dev/null 2>&1; then
    bindgen_ok="PATH ($(command -v uniffi-bindgen))"
  fi

  echo "Crate:                   ${CRATE_DIR}"
  echo "cargo:                   ${cargo_ok} ($(command -v cargo))"
  echo "rustc:                   ${rustc_ok} ($(command -v rustc || echo missing))"
  echo "uniffi:                  ${uniffi_dep}"
  echo "rustup:                  ${rustup_ok}"
  echo "uniffi-bindgen:          ${bindgen_ok}"
  echo "iOS target (device):     aarch64-apple-ios (${ios_arm64})"
  echo "iOS target (sim):        aarch64-apple-ios-sim (${ios_sim})"
  echo "xcodebuild:              ${xcode_ok}"
  echo "Android target (arm64):  aarch64-linux-android (${android_arm64})"
  echo "Android target (x86_64): x86_64-linux-android (${android_x64})"
  echo "cargo-ndk:               ${ndk_ok}"
  echo "ANDROID_HOME:            ${ANDROID_HOME:-unset}"
  echo "ANDROID_NDK_HOME:        ${ANDROID_NDK_HOME:-unset}"
  echo "Readiness check complete."
}

generate_bindings() {
  local lang="$1"
  local lib_path="$2"
  local out_path="$3"
  rm -rf "${out_path}"
  mkdir -p "${out_path}"

  # Release mobile .so files are built with `strip = "symbols"` for small APK size, which
  # strips ELF `.symtab` that `uniffi-bindgen` reads. Try the target library first, and if
  # stripped, extract identical UniFFI metadata from the host mobile cdylib (same crate/features).
  local metadata_lib="${lib_path}"
  local bindgen_cmd=()
  if has_workspace_bindgen; then
    bindgen_cmd=(cargo run --no-default-features --features "mobile,bindgen" --bin uniffi-bindgen --)
  elif command -v uniffi-bindgen >/dev/null 2>&1; then
    bindgen_cmd=(uniffi-bindgen)
  else
    echo "INFO: uniffi-bindgen CLI not installed; install matching uniffi-bindgen to emit ${lang} bindings." >&2
    return 1
  fi

  if (cd "${CRATE_DIR}" && "${bindgen_cmd[@]}" generate --no-format --library "${metadata_lib}" --language "${lang}" --out-dir "${out_path}" 2>/dev/null); then
    return 0
  fi

  echo "INFO: ${lib_path} is symbol-stripped; extracting UniFFI metadata from host mobile cdylib..."
  (cd "${CRATE_DIR}" && cargo build --lib --no-default-features --features mobile)
  local host_ext="so"
  if [[ "$(uname -s)" == "Darwin" ]]; then
    host_ext="dylib"
  fi
  metadata_lib="${CRATE_DIR}/target/debug/libopenmapzim_iroh.${host_ext}"
  (cd "${CRATE_DIR}" && "${bindgen_cmd[@]}" generate --no-format --library "${metadata_lib}" --language "${lang}" --out-dir "${out_path}")
}

build_ios() {
  echo "=== Building NoSignalMesh iOS XCFramework ==="
  for target in aarch64-apple-ios aarch64-apple-ios-sim; do
    if ! rustup target list --installed | grep -qx "${target}"; then
      echo "ERROR: missing rustup target ${target}. Run: rustup target add ${target}" >&2
      exit 1
    fi
  done
  command -v xcodebuild >/dev/null 2>&1 || {
    echo "ERROR: xcodebuild is required to create the XCFramework." >&2
    exit 1
  }

  local remap_rustflags="${RUSTFLAGS:-}"
  remap_rustflags="${remap_rustflags} --remap-path-prefix=${HOME}/.cargo=/cargo --remap-path-prefix=${REPO_ROOT}=/workspace --remap-path-prefix=${HOME}=/home/builder"
  (cd "${CRATE_DIR}" && RUSTFLAGS="${remap_rustflags}" cargo build --release --lib --no-default-features --features mobile --target aarch64-apple-ios)
  (cd "${CRATE_DIR}" && RUSTFLAGS="${remap_rustflags}" cargo build --release --lib --no-default-features --features mobile --target aarch64-apple-ios-sim)

  local dev_lib="${CRATE_DIR}/target/aarch64-apple-ios/release/libopenmapzim_iroh.a"
  local sim_lib="${CRATE_DIR}/target/aarch64-apple-ios-sim/release/libopenmapzim_iroh.a"
  local swift_out="${OUT_DIR}/ios/swift"
  local headers_dir="${OUT_DIR}/ios/headers"
  local xcfw_out="${OUT_DIR}/ios/NoSignalMeshFFI.xcframework"

  rm -rf "${xcfw_out}" "${swift_out}" "${headers_dir}"
  generate_bindings swift "${dev_lib}" "${swift_out}"
  mkdir -p "${headers_dir}"
  cp "${swift_out}/NoSignalMeshFFI.h" "${headers_dir}/NoSignalMeshFFI.h"
  cp "${swift_out}/NoSignalMeshFFI.modulemap" "${headers_dir}/module.modulemap"

  xcodebuild -create-xcframework \
    -library "${dev_lib}" -headers "${headers_dir}" \
    -library "${sim_lib}" -headers "${headers_dir}" \
    -output "${xcfw_out}"

  if (( SYNC_IOS == 1 )); then
    local ios_pkg="${REPO_ROOT}/apps/mobile-companion/ios/NoSignalNative"
    local ios_fw_dir="${ios_pkg}/Frameworks"
    local ios_plugin_dir="${ios_pkg}/Sources/NoSignalCapacitorPlugin"
    local swift_src="${swift_out}/NoSignalMesh.swift"
    if [[ ! -f "${swift_src}" ]]; then
      swift_src="$(find "${swift_out}" -maxdepth 1 -type f -name '*.swift' | head -n 1 || true)"
    fi
    if [[ -z "${swift_src}" || ! -f "${swift_src}" ]]; then
      echo "ERROR: generated Swift binding not found under ${swift_out}" >&2
      exit 1
    fi

    mkdir -p "${ios_fw_dir}" "${ios_plugin_dir}"
    rm -rf "${ios_fw_dir}/NoSignalMeshFFI.xcframework"
    cp -R "${xcfw_out}" "${ios_fw_dir}/NoSignalMeshFFI.xcframework"

    local wrapped_swift="${ios_plugin_dir}/NoSignalMesh.generated.swift"
    {
      printf '%s\n' "// Generated by scripts/build_mobile_uniffi.sh --ios --sync-ios; wrapped for conditional iOS compilation."
      printf '%s\n' "#if canImport(NoSignalMeshFFI)"
      cat "${swift_src}"
      printf '\n%s\n' "#endif"
    } > "${wrapped_swift}"

    echo "Synced NoSignalMeshFFI.xcframework -> ${ios_fw_dir}/NoSignalMeshFFI.xcframework"
    echo "Synced wrapped Swift bindings      -> ${wrapped_swift}"
  fi

  echo "iOS XCFramework written to: ${xcfw_out}"
  echo "Swift bindings written to:  ${swift_out}"
}

build_android() {
  echo "=== Building NoSignalMesh Android JNI Libraries (mobile profile, 16 KB aligned) ==="
  local targets=("aarch64-linux-android")
  local ndk_abi_args=("-t" "arm64-v8a")
  local abis=("arm64-v8a")
  if (( ALL_ABIS == 1 )); then
    targets+=("x86_64-linux-android")
    ndk_abi_args+=("-t" "x86_64")
    abis+=("x86_64")
  fi

  for target in "${targets[@]}"; do
    if ! rustup target list --installed | grep -qx "${target}"; then
      echo "ERROR: missing rustup target ${target}. Run: rustup target add ${target}" >&2
      exit 1
    fi
  done

  local jni_stage="${OUT_DIR}/android/.jniLibs_stage"
  local jni_out="${OUT_DIR}/android/jniLibs"
  local kt_out="${OUT_DIR}/android/kotlin"
  rm -rf "${jni_stage}" "${jni_out}" "${kt_out}"
  mkdir -p "${jni_stage}" "${jni_out}" "${kt_out}"

  local page_rustflags="${RUSTFLAGS:-}"
  if [[ "${page_rustflags}" != *"max-page-size=16384"* ]]; then
    page_rustflags="${page_rustflags} -C link-arg=-Wl,-z,max-page-size=16384"
  fi
  if [[ "${page_rustflags}" != *"--remap-path-prefix="* ]]; then
    page_rustflags="${page_rustflags} --remap-path-prefix=${HOME}/.cargo=/cargo --remap-path-prefix=${REPO_ROOT}=/workspace --remap-path-prefix=${HOME}=/home/builder"
  fi

  if cargo ndk --version >/dev/null 2>&1; then
    (
      cd "${CRATE_DIR}"
      RUSTFLAGS="${page_rustflags}" cargo ndk "${ndk_abi_args[@]}" -P 26 -o "${jni_stage}" \
        build --release --lib --no-default-features --features mobile
    )
  else
    echo "INFO: cargo-ndk not found; falling back to cargo build --target."
    for i in "${!targets[@]}"; do
      local t="${targets[$i]}"
      local abi="${abis[$i]}"
      (
        cd "${CRATE_DIR}"
        RUSTFLAGS="${page_rustflags}" cargo build --release --lib --no-default-features --features mobile --target "${t}"
      )
      mkdir -p "${jni_stage}/${abi}"
      cp "${CRATE_DIR}/target/${t}/release/libopenmapzim_iroh.so" "${jni_stage}/${abi}/"
    done
  fi

  local strip_bin=""
  strip_bin="$(find_ndk_tool llvm-strip || true)"

  # Copy ONLY libopenmapzim_iroh.so (zero stray libiroh*.so / libirpc*.so) and strip unneeded symbols.
  for abi in "${abis[@]}"; do
    local src_so="${jni_stage}/${abi}/libopenmapzim_iroh.so"
    if [[ ! -f "${src_so}" ]]; then
      echo "ERROR: expected ${src_so} after build, not found." >&2
      exit 1
    fi
    mkdir -p "${jni_out}/${abi}"
    cp "${src_so}" "${jni_out}/${abi}/libopenmapzim_iroh.so"
    if [[ -n "${strip_bin}" ]]; then
      "${strip_bin}" --strip-unneeded "${jni_out}/${abi}/libopenmapzim_iroh.so"
    fi
  done
  rm -rf "${jni_stage}"

  local arm64_so="${jni_out}/arm64-v8a/libopenmapzim_iroh.so"
  verify_16kb_elf_alignment "${arm64_so}"
  ls -lh "${arm64_so}"

  generate_bindings kotlin "${arm64_so}" "${kt_out}"

  if (( SYNC_ANDROID == 1 )); then
    local app_main="${REPO_ROOT}/apps/mobile-companion/android/app/src/main"
    mkdir -p "${app_main}/jniLibs/arm64-v8a" "${app_main}/java/org/nosignalmesh/ffi"
    rm -f "${app_main}/jniLibs/arm64-v8a/"libiroh*.so "${app_main}/jniLibs/arm64-v8a/"libirpc*.so
    cp "${arm64_so}" "${app_main}/jniLibs/arm64-v8a/libopenmapzim_iroh.so"
    cp -R "${kt_out}/org/nosignalmesh/ffi/." "${app_main}/java/org/nosignalmesh/ffi/"
    echo "Synced libopenmapzim_iroh.so and Kotlin bindings into ${app_main}"
  fi

  echo "Android jniLibs written to: ${jni_out}"
  echo "Kotlin bindings written to: ${kt_out}"
}

MODE=""
while (( $# > 0 )); do
  case "$1" in
    --check|--ios|--android)
      MODE="$1"
      ;;
    --all-abis)
      ALL_ABIS=1
      ;;
    --sync-android)
      SYNC_ANDROID=1
      ;;
    --sync-ios)
      SYNC_IOS=1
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
  shift
done

MODE="${MODE:---check}"
case "${MODE}" in
  --check)
    check_env
    ;;
  --ios)
    build_ios
    ;;
  --android)
    build_android
    ;;
esac
