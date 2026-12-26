#!/usr/bin/env bash
# ==============================================================================
# TerraZIM Google Drive -> NAS Staging/Downloads & Optional Cloudflare R2 Sync
#
# Pulls completed `*.zim` and `*.zim.idx` artifacts from an rclone remote (such
# as Google Drive) into a staging directory, atomically publishes only complete
# non-empty `<name>.zim` + `<name>.zim.idx` pairs flat into a downloads
# directory via same-filesystem hardlinks (copy fallback on cross-device), and
# optionally mirrors complete pairs to Cloudflare R2 using env-provided S3
# credentials (keeping secrets out of CLI arguments and `ps` output).
#
# Usage:
#   ./scripts/sync_drive_to_nas_and_r2.sh \
#     --staging-dir /path/to/_drive_staging/2026-12 \
#     --downloads-dir /path/to/downloads \
#     [options]
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
SOURCE="gdrive:TerraZIM/releases/2026-12"
STAGING_DIR=""
DOWNLOADS_DIR=""
R2_BUCKET="nosignalmesh-seed-private"
R2_PREFIX="packs/maps/terrain/2026-12"
LAYER="terrain"
VERSION_TAG="$(date -u +%Y-%m)"
ALLOW_NO_IDX=0
SYNC_MANIFESTS=1
SYNC_OUTBOARDS=1
REQUIRE_OUTBOARD_EXPLICIT=0
AUTO_GENERATE_OUTBOARD=0
ALLOW_MISSING_OUTBOARD=0
BAO_CHUNK_GROUP_BYTES=16384
PYTHON_BIN="${TERRAZIM_PYTHON:-}"
PUSH_R2=0
TRANSFERS=4
PULL_BWLIMIT=""
R2_BWLIMIT=""
R2_SHARD=""
R2_SHARD_INDEX=-1
R2_SHARD_TOTAL=0
DRY_RUN=0
WATCH_SECONDS=0
RCLONE_CONFIG=""

log() {
  printf '[%s] %s\n' "$(date -u +'%Y-%m-%dT%H:%M:%SZ')" "$*"
}

warn() {
  printf '[%s] WARN: %s\n' "$(date -u +'%Y-%m-%dT%H:%M:%SZ')" "$*" >&2
}

err() {
  printf '[%s] ERROR: %s\n' "$(date -u +'%Y-%m-%dT%H:%M:%SZ')" "$*" >&2
}

usage() {
  cat <<EOF
Usage: $(basename "$0") [options]

Sync completed TerraZIM release packs (*.zim + *.zim.idx) from an rclone
remote into local staging, atomically publish verified pairs into a downloads
directory via hardlinks, and optionally mirror completed pairs to Cloudflare R2.

Required options:
  --staging-dir <path>      Local staging directory for rclone downloads
  --downloads-dir <path>    Flat target directory for complete published pairs

Optional flags:
  --source <remote_dir>     rclone source path (default: ${SOURCE})
  --r2-bucket <name>        Cloudflare R2 bucket name (default: ${R2_BUCKET})
  --r2-prefix <prefix>      Explicit Cloudflare R2 key prefix (default: ${R2_PREFIX})
  --layer <name>            Layer prefix selector: terrain|terrain-uhd|marine|imagery|trails|lands|pois|ham|landcover|basemap|deltas|apps
                            (sets R2 prefix to packs/maps/<layer>/<version-tag> unless --r2-prefix is passed)
  --version-tag <YYYY-MM>   Release version tag for layer prefixes & manifests/<tag>/ (default: ${VERSION_TAG})
  --allow-no-idx            Allow publishing .zim packs without a companion .zim.idx (auto-enabled for viewer/ui/marine_charts)
  --require-outboard        Require verified sibling <pack>.outboard even for <= 16 KiB archives (always on for > 16 KiB)
  --auto-generate-outboard  Generate verified 16 KiB Bao <pack>.outboard when missing or stale before publishing/uploading
  --allow-missing-outboard  Bypass mandatory sibling <pack>.outboard preflight on > 16 KiB archives (NOT recommended)
  --python <path>           Python interpreter used for terrazim.mesh.outboard_verify (default: repo .venv or python3)
  --push-r2                 Upload completed pairs from staging to Cloudflare R2
                            (requires CLOUDFLARE_ACCOUNT_ID,
                            CLOUDFLARE_R2_ACCESS_KEY_ID, and
                            CLOUDFLARE_R2_SECRET_ACCESS_KEY in environment)
  --transfers <N>           rclone concurrent transfers (default: ${TRANSFERS})
  --pull-bwlimit <spec>     rclone --bwlimit for remote pulls (e.g. 45M or "06:00,60M 00:00,off")
  --r2-bwlimit <spec>       rclone --bwlimit for R2 uploads (e.g. "06:00,120M 00:00,off")
  --r2-shard <idx>/<total>  Deterministically upload only pairs where cksum(basename) % total == idx
  --dry-run                 Log planned actions without downloading/linking/uploading
  --watch <seconds>         Loop continuously, sleeping <seconds> between cycles
  --rclone-config <path>    Explicit rclone config file passed via --config
  -h, --help                Show this help and exit
EOF
}

require_arg() {
  local opt="$1"
  local remaining="$2"
  if [[ "$remaining" -lt 2 ]]; then
    err "Missing value for option: ${opt}"
    exit 2
  fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --source)
      require_arg "$1" "$#"
      SOURCE="$2"
      shift 2
      ;;
    --staging-dir)
      require_arg "$1" "$#"
      STAGING_DIR="$2"
      shift 2
      ;;
    --downloads-dir)
      require_arg "$1" "$#"
      DOWNLOADS_DIR="$2"
      shift 2
      ;;
    --r2-bucket)
      require_arg "$1" "$#"
      R2_BUCKET="$2"
      shift 2
      ;;
    --r2-prefix)
      require_arg "$1" "$#"
      R2_PREFIX="$2"
      R2_PREFIX_EXPLICIT=1
      shift 2
      ;;
    --layer)
      require_arg "$1" "$#"
      LAYER="$2"
      shift 2
      ;;
    --version-tag)
      require_arg "$1" "$#"
      VERSION_TAG="$2"
      shift 2
      ;;
    --allow-no-idx)
      ALLOW_NO_IDX=1
      shift
      ;;
    --require-outboard)
      REQUIRE_OUTBOARD_EXPLICIT=1
      shift
      ;;
    --auto-generate-outboard)
      AUTO_GENERATE_OUTBOARD=1
      shift
      ;;
    --allow-missing-outboard)
      ALLOW_MISSING_OUTBOARD=1
      shift
      ;;
    --python)
      require_arg "$1" "$#"
      PYTHON_BIN="$2"
      shift 2
      ;;
    --push-r2)
      PUSH_R2=1
      shift
      ;;
    --transfers)
      require_arg "$1" "$#"
      TRANSFERS="$2"
      shift 2
      ;;
    --pull-bwlimit)
      require_arg "$1" "$#"
      PULL_BWLIMIT="$2"
      shift 2
      ;;
    --r2-bwlimit)
      require_arg "$1" "$#"
      R2_BWLIMIT="$2"
      shift 2
      ;;
    --r2-shard)
      require_arg "$1" "$#"
      R2_SHARD="$2"
      shift 2
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --watch)
      require_arg "$1" "$#"
      WATCH_SECONDS="$2"
      shift 2
      ;;
    --rclone-config)
      require_arg "$1" "$#"
      RCLONE_CONFIG="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      err "Unknown option: $1"
      usage >&2
      exit 2
      ;;
  esac
done

if [[ -z "${STAGING_DIR}" ]]; then
  err "--staging-dir is required"
  usage >&2
  exit 2
fi

if [[ -z "${DOWNLOADS_DIR}" ]]; then
  err "--downloads-dir is required"
  usage >&2
  exit 2
fi

if ! [[ "${TRANSFERS}" =~ ^[1-9][0-9]*$ ]]; then
  err "--transfers must be a positive integer (got: ${TRANSFERS})"
  exit 2
fi

if ! [[ "${WATCH_SECONDS}" =~ ^[0-9]+$ ]]; then
  err "--watch must be a non-negative integer in seconds (got: ${WATCH_SECONDS})"
  exit 2
fi

if [[ "${R2_PREFIX_EXPLICIT:-0}" -ne 1 ]]; then
  case "${LAYER}" in
    terrain|terrain-uhd|marine|imagery|trails|lands|pois|ham|landcover|basemap|deltas)
      R2_PREFIX="packs/maps/${LAYER}/${VERSION_TAG}"
      ;;
    apps)
      R2_PREFIX="packs/apps/${VERSION_TAG}"
      ;;
    *)
      err "Unknown --layer '${LAYER}' (expected terrain|terrain-uhd|marine|imagery|trails|lands|pois|ham|landcover|basemap|deltas|apps)"
      exit 2
      ;;
  esac
fi

is_idx_optional_pack() {
  local base="$1"
  if [[ "${ALLOW_NO_IDX}" -eq 1 ]]; then
    return 0
  fi
  case "${base}" in
    openmapzim_viewer*.zim|nosignal_viewer*.zim|nosignal_ui_*.zim|nosignal_marine_charts_*.zim|ham_callsigns_*.zim|*.zimdiff)
      return 0
      ;;
    *)
      return 1
      ;;
  esac
}

if [[ -n "${R2_SHARD}" ]]; then
  if ! [[ "${R2_SHARD}" =~ ^([0-9]+)/([1-9][0-9]*)$ ]]; then
    err "--r2-shard must match <index>/<total> with total >= 1 (got: ${R2_SHARD})"
    exit 2
  fi
  R2_SHARD_INDEX=$((10#${BASH_REMATCH[1]}))
  R2_SHARD_TOTAL=$((10#${BASH_REMATCH[2]}))
  if [[ "${R2_SHARD_INDEX}" -ge "${R2_SHARD_TOTAL}" ]]; then
    err "--r2-shard index (${R2_SHARD_INDEX}) must be < total (${R2_SHARD_TOTAL})"
    exit 2
  fi
fi

if [[ "${DRY_RUN}" -eq 0 ]] && ! command -v rclone >/dev/null 2>&1; then
  err "rclone is not installed or not in PATH"
  exit 1
fi

check_r2_env() {
  local missing=()
  if [[ -z "${CLOUDFLARE_ACCOUNT_ID:-}" ]]; then
    missing+=("CLOUDFLARE_ACCOUNT_ID")
  fi
  if [[ -z "${CLOUDFLARE_R2_ACCESS_KEY_ID:-}" ]]; then
    missing+=("CLOUDFLARE_R2_ACCESS_KEY_ID")
  fi
  if [[ -z "${CLOUDFLARE_R2_SECRET_ACCESS_KEY:-}" ]]; then
    missing+=("CLOUDFLARE_R2_SECRET_ACCESS_KEY")
  fi

  if [[ "${#missing[@]}" -gt 0 ]]; then
    if [[ "${DRY_RUN}" -eq 1 ]]; then
      warn "--push-r2 dry-run: missing env vars: ${missing[*]}"
      return 0
    fi
    err "--push-r2 requires missing environment variable(s): ${missing[*]}"
    return 1
  fi
  return 0
}

# Pre-validate R2 credentials before entering sync/watch loops.
if [[ "${PUSH_R2}" -eq 1 ]]; then
  check_r2_env || exit 1
fi

if [[ -z "${PYTHON_BIN}" ]]; then
  if [[ -x "${REPO_ROOT}/.venv/bin/python" ]]; then
    PYTHON_BIN="${REPO_ROOT}/.venv/bin/python"
  else
    PYTHON_BIN="python3"
  fi
fi

file_size_bytes() {
  local path="$1"
  stat -c '%s' "$path" 2>/dev/null || stat -f '%z' "$path"
}

verify_outboard_pair() {
  local zim_path="$1"
  local ob_path="$2"
  PYTHONPATH="${REPO_ROOT}:${PYTHONPATH:-}" "${PYTHON_BIN}" -m terrazim.mesh.outboard_verify verify "${zim_path}" --outboard "${ob_path}" >/dev/null
}

generate_outboard_pair() {
  local zim_path="$1"
  local ob_path="$2"
  PYTHONPATH="${REPO_ROOT}:${PYTHONPATH:-}" "${PYTHON_BIN}" -m terrazim.mesh.outboard_verify generate "${zim_path}" --out "${ob_path}" >/dev/null
}

file_size_mtime() {
  local path="$1"
  stat -c '%s:%Y' "$path" 2>/dev/null || stat -f '%z:%m' "$path"
}

files_match() {
  local src="$1"
  local dst="$2"
  if [[ ! -f "$dst" ]]; then
    return 1
  fi
  # Fast path: identical device and inode (already hardlinked).
  if [[ "$src" -ef "$dst" ]]; then
    return 0
  fi
  local src_meta dst_meta
  src_meta="$(file_size_mtime "$src")"
  dst_meta="$(file_size_mtime "$dst")"
  [[ "$src_meta" == "$dst_meta" ]]
}

publish_one_file() {
  local src="$1"
  local base dst dst_tmp
  base="$(basename "$src")"
  dst="${DOWNLOADS_DIR}/${base}"

  if files_match "$src" "$dst"; then
    return 0
  fi

  if [[ "${DRY_RUN}" -eq 1 ]]; then
    log "[dry-run] publish ${src} -> ${dst} (hardlink with copy fallback)"
    return 0
  fi

  dst_tmp="${DOWNLOADS_DIR}/.${base}.tmp.$$"
  rm -f "$dst_tmp"

  if ln -f "$src" "$dst_tmp" 2>/dev/null; then
    if mv -f "$dst_tmp" "$dst"; then
      log "Hardlinked: ${base}"
      return 0
    fi
  else
    log "Hardlink unavailable for ${base}; falling back to copy"
    if cp -pf "$src" "$dst_tmp" && mv -f "$dst_tmp" "$dst"; then
      log "Copied: ${base}"
      return 0
    fi
  fi

  rm -f "$dst_tmp"
  err "Failed to publish ${src} -> ${dst}"
  return 1
}

build_r2_target() {
  local prefix="${R2_PREFIX#/}"
  prefix="${prefix%/}"
  if [[ -n "${prefix}" ]]; then
    printf 'r2:%s/%s' "${R2_BUCKET}" "${prefix}"
  else
    printf 'r2:%s' "${R2_BUCKET}"
  fi
}

should_include_in_r2_shard() {
  local base="$1"
  if [[ "${R2_SHARD_TOTAL}" -le 0 ]]; then
    return 0
  fi
  local crc
  crc="$(printf '%s' "${base}" | cksum | awk '{print $1}')"
  [[ $((crc % R2_SHARD_TOTAL)) -eq "${R2_SHARD_INDEX}" ]]
}

run_sync_cycle() {
  local pair_list=""
  local paired_count=0
  local r2_selected_count=0
  local skipped_count=0
  local published_errors=0
  local staging_root

  if [[ "${DRY_RUN}" -eq 0 ]]; then
    mkdir -p "${STAGING_DIR}" "${DOWNLOADS_DIR}"
  else
    log "[dry-run] would ensure directories exist: ${STAGING_DIR} ${DOWNLOADS_DIR}"
  fi

  # 1. Pull completed *.zim and *.zim.idx from remote into staging.
  local pull_cmd=(rclone copy)
  if [[ -n "${RCLONE_CONFIG}" ]]; then
    pull_cmd+=(--config "${RCLONE_CONFIG}")
  fi
  pull_cmd+=(
    --include '*.zim'
    --include '*.zim.idx'
    --include '*.outboard'
    --include '*.zimdiff'
    --include '*.hamdelta.json.gz'
    --include '*.poidelta.json.gz'
    --include 'catalog.json'
    --include 'deltas.json'
    --drive-chunk-size 128M
    --transfers "${TRANSFERS}"
  )
  if [[ -n "${PULL_BWLIMIT}" ]]; then
    pull_cmd+=(--bwlimit "${PULL_BWLIMIT}")
  fi
  pull_cmd+=(
    --retries 10
    --low-level-retries 20
    --retries-sleep 15s
    --stats 30s
    --stats-one-line
    --stats-log-level NOTICE
    "${SOURCE}"
    "${STAGING_DIR}"
  )

  if [[ "${DRY_RUN}" -eq 1 ]]; then
    log "[dry-run] would run: ${pull_cmd[*]}"
  else
    log "Syncing from ${SOURCE} -> ${STAGING_DIR} (transfers=${TRANSFERS})..."
    if ! "${pull_cmd[@]}"; then
      warn "rclone pull returned non-zero status; continuing to publish any complete pairs already staged"
    fi
  fi

  # 2. Scan staging for complete non-empty <file>.zim + <file>.zim.idx pairs.
  if [[ ! -d "${STAGING_DIR}" ]]; then
    log "Staging directory does not exist yet: ${STAGING_DIR}"
    return 0
  fi

  staging_root="${STAGING_DIR%/}"
  if [[ "${PUSH_R2}" -eq 1 && "${DRY_RUN}" -eq 0 ]]; then
    pair_list="$(mktemp)"
  fi

  while IFS= read -r -d '' zim_path; do
    local idx_path="${zim_path}.idx"
    local ob_path="${zim_path}.outboard"
    local zim_base
    zim_base="$(basename "${zim_path}")"
    local has_idx=0
    local has_ob=0
    local zim_size=0
    if [[ ! -s "${zim_path}" ]]; then
      skipped_count=$((skipped_count + 1))
      warn "Skipping empty/incomplete pair: ${zim_base}"
      continue
    fi
    zim_size="$(file_size_bytes "${zim_path}")"
    if [[ -f "${idx_path}" ]]; then
      if [[ ! -s "${idx_path}" ]]; then
        skipped_count=$((skipped_count + 1))
        warn "Skipping empty/incomplete pair: ${zim_base}"
        continue
      fi
      has_idx=1
    elif ! is_idx_optional_pack "${zim_base}"; then
      skipped_count=$((skipped_count + 1))
      log "Waiting for companion index: ${zim_base}.idx"
      continue
    fi

    # Enforce verified 16 KiB BLAKE3/Bao sibling .outboard for WebSeed anti-poisoning parity.
    local enforce_ob=0
    if [[ "${ALLOW_MISSING_OUTBOARD}" -eq 0 ]]; then
      if [[ "${zim_size}" -gt "${BAO_CHUNK_GROUP_BYTES}" || "${REQUIRE_OUTBOARD_EXPLICIT}" -eq 1 ]]; then
        enforce_ob=1
      fi
    fi

    if [[ "${enforce_ob}" -eq 1 ]]; then
      if [[ "${AUTO_GENERATE_OUTBOARD}" -eq 1 ]]; then
        if [[ -f "${ob_path}" ]] && verify_outboard_pair "${zim_path}" "${ob_path}" 2>/dev/null; then
          has_ob=1
        elif [[ "${DRY_RUN}" -eq 1 ]]; then
          log "[dry-run] would auto-generate verified 16 KiB Bao outboard: ${ob_path}"
          has_ob=1
        else
          if ! generate_outboard_pair "${zim_path}" "${ob_path}"; then
            err "Outboard generation failed for ${zim_base}; refusing to publish/upload without verified ${zim_base}.outboard"
            published_errors=$((published_errors + 1))
            continue
          fi
          if ! verify_outboard_pair "${zim_path}" "${ob_path}"; then
            err "Outboard post-generation verification failed for ${zim_base}; refusing to publish/upload"
            published_errors=$((published_errors + 1))
            continue
          fi
          log "Generated verified Bao outboard: ${zim_base}.outboard"
          has_ob=1
        fi
      else
        if ! verify_outboard_pair "${zim_path}" "${ob_path}"; then
          err "Outboard preflight FAILED for ${zim_base}: missing, truncated, or corrupted ${zim_base}.outboard (refusing to publish/upload)"
          published_errors=$((published_errors + 1))
          continue
        fi
        has_ob=1
      fi
    elif [[ "${SYNC_OUTBOARDS}" -eq 1 ]]; then
      if [[ "${AUTO_GENERATE_OUTBOARD}" -eq 1 && "${DRY_RUN}" -eq 0 && ! -f "${ob_path}" ]]; then
        if generate_outboard_pair "${zim_path}" "${ob_path}"; then
          log "Generated verified Bao outboard: ${zim_base}.outboard"
          has_ob=1
        else
          err "Outboard generation failed for ${zim_base}"
          published_errors=$((published_errors + 1))
          continue
        fi
      elif [[ -f "${ob_path}" ]]; then
        has_ob=1
      fi
    fi

    paired_count=$((paired_count + 1))

    # Publish index and sibling .outboard BEFORE .zim so the .zim never appears without its metadata/proofs.
    if [[ "${has_idx}" -eq 1 ]]; then
      if ! publish_one_file "${idx_path}"; then
        published_errors=$((published_errors + 1))
        continue
      fi
    fi
    if [[ "${SYNC_OUTBOARDS}" -eq 1 && "${has_ob}" -eq 1 ]]; then
      if [[ "${DRY_RUN}" -eq 1 && ! -f "${ob_path}" ]]; then
        log "[dry-run] publish ${ob_path} -> ${DOWNLOADS_DIR}/${zim_base}.outboard (auto-generated)"
      elif ! publish_one_file "${ob_path}"; then
        err "Failed publishing required sibling outboard: ${ob_path}"
        published_errors=$((published_errors + 1))
        continue
      fi
    fi
    if ! publish_one_file "${zim_path}"; then
      published_errors=$((published_errors + 1))
      continue
    fi

    if [[ "${PUSH_R2}" -eq 1 ]]; then
      if should_include_in_r2_shard "${zim_base}"; then
        r2_selected_count=$((r2_selected_count + 1))
        local rel_zim="${zim_path#"${staging_root}/"}"
        local rel_idx="${idx_path#"${staging_root}/"}"
        local rel_ob="${ob_path#"${staging_root}/"}"
        if [[ "${DRY_RUN}" -eq 1 ]]; then
          local r2_plan_target
          r2_plan_target="$(build_r2_target)"
          log "[dry-run] R2 upload plan: ${r2_plan_target}/${rel_zim}"
          if [[ "${SYNC_OUTBOARDS}" -eq 1 && "${has_ob}" -eq 1 ]]; then
            log "[dry-run] R2 upload plan: ${r2_plan_target}/${rel_ob}"
          fi
        elif [[ -n "${pair_list}" ]]; then
          printf '%s\n' "${rel_zim}" >> "${pair_list}"
          if [[ "${has_idx}" -eq 1 ]]; then
            printf '%s\n' "${rel_idx}" >> "${pair_list}"
          fi
          if [[ "${SYNC_OUTBOARDS}" -eq 1 && "${has_ob}" -eq 1 ]]; then
            printf '%s\n' "${rel_ob}" >> "${pair_list}"
          fi
        fi
      fi
    fi
  done < <(find "${STAGING_DIR}" -type f -name '*.zim' ! -name '*.partial*' -print0 | sort -z)

  # Stage any signed release manifests (catalog.json / deltas.json) and structured deltas for R2 manifests/<VERSION_TAG>/.
  local manifest_files=()
  if [[ "${SYNC_MANIFESTS}" -eq 1 ]]; then
    while IFS= read -r -d '' mpath; do
      if [[ -s "${mpath}" ]]; then
        manifest_files+=("${mpath}")
      fi
    done < <(find "${STAGING_DIR}" -type f \( -name 'catalog.json' -o -name 'deltas.json' \) -print0 | sort -z)
    if [[ "${#manifest_files[@]}" -gt 0 ]]; then
      log "Found ${#manifest_files[@]} signed manifest(s) for r2:${R2_BUCKET}/manifests/${VERSION_TAG}/"
    fi
  fi

  log "Pair scan complete: paired=${paired_count} r2_selected=${r2_selected_count} skipped=${skipped_count} errors=${published_errors}"

  # 3. Optional Cloudflare R2 upload of complete pairs only.
  if [[ "${PUSH_R2}" -eq 1 ]]; then
    local r2_target
    r2_target="$(build_r2_target)"

    if [[ "${r2_selected_count}" -eq 0 ]]; then
      log "No complete pairs selected for R2 (${r2_target}, shard=${R2_SHARD:-all})"
    elif [[ "${DRY_RUN}" -eq 1 ]]; then
      log "[dry-run] would upload ${r2_selected_count} of ${paired_count} complete pair(s) from ${STAGING_DIR} to ${r2_target} via RCLONE_CONFIG_R2_* env vars (transfers=${TRANSFERS}, r2_bwlimit=${R2_BWLIMIT:-off}, shard=${R2_SHARD:-all})"
    else
      log "Uploading ${r2_selected_count} of ${paired_count} complete pair(s) to Cloudflare R2 target ${r2_target} (r2_bwlimit=${R2_BWLIMIT:-off}, shard=${R2_SHARD:-all})..."
      # Keep secrets out of CLI arguments and `ps` by passing rclone S3 settings via env.
      local r2_cmd=(rclone copy)
      if [[ -n "${RCLONE_CONFIG}" ]]; then
        r2_cmd+=(--config "${RCLONE_CONFIG}")
      fi
      r2_cmd+=(
        --files-from "${pair_list}"
        --transfers "${TRANSFERS}"
      )
      if [[ -n "${R2_BWLIMIT}" ]]; then
        r2_cmd+=(--bwlimit "${R2_BWLIMIT}")
      fi
      r2_cmd+=(
        --retries 10
        --low-level-retries 20
        --retries-sleep 15s
        --stats 30s
        --stats-one-line
        --stats-log-level NOTICE
        "${STAGING_DIR}"
        "${r2_target}"
      )
      if ! env \
        RCLONE_CONFIG_R2_TYPE=s3 \
        RCLONE_CONFIG_R2_PROVIDER=Cloudflare \
        RCLONE_CONFIG_R2_ACCESS_KEY_ID="${CLOUDFLARE_R2_ACCESS_KEY_ID}" \
        RCLONE_CONFIG_R2_SECRET_ACCESS_KEY="${CLOUDFLARE_R2_SECRET_ACCESS_KEY}" \
        RCLONE_CONFIG_R2_ENDPOINT="https://${CLOUDFLARE_ACCOUNT_ID}.r2.cloudflarestorage.com" \
        RCLONE_CONFIG_R2_NO_CHECK_BUCKET=true \
        "${r2_cmd[@]}"; then
        warn "Cloudflare R2 upload returned non-zero status"
        published_errors=$((published_errors + 1))
      else
        log "Cloudflare R2 upload cycle complete"
      fi
    fi

    if [[ "${#manifest_files[@]}" -gt 0 ]]; then
      local r2_manifest_target="r2:${R2_BUCKET}/manifests/${VERSION_TAG}"
      if [[ "${DRY_RUN}" -eq 1 ]]; then
        log "[dry-run] would upload ${#manifest_files[@]} signed manifest(s) to ${r2_manifest_target}/"
      else
        for mpath in "${manifest_files[@]}"; do
          env \
            RCLONE_CONFIG_R2_TYPE=s3 \
            RCLONE_CONFIG_R2_PROVIDER=Cloudflare \
            RCLONE_CONFIG_R2_ACCESS_KEY_ID="${CLOUDFLARE_R2_ACCESS_KEY_ID}" \
            RCLONE_CONFIG_R2_SECRET_ACCESS_KEY="${CLOUDFLARE_R2_SECRET_ACCESS_KEY}" \
            RCLONE_CONFIG_R2_ENDPOINT="https://${CLOUDFLARE_ACCOUNT_ID}.r2.cloudflarestorage.com" \
            RCLONE_CONFIG_R2_NO_CHECK_BUCKET=true \
            rclone copy "${mpath}" "${r2_manifest_target}/" || published_errors=$((published_errors + 1))
        done
      fi
    fi

    if [[ -n "${pair_list}" ]]; then
      rm -f "${pair_list}"
    fi
  fi

  if [[ "${published_errors}" -gt 0 ]]; then
    return 1
  fi
  return 0
}

STOP_REQUESTED=0
SLEEP_PID=""
handle_signal() {
  STOP_REQUESTED=1
  if [[ -n "${SLEEP_PID}" ]]; then
    kill "${SLEEP_PID}" 2>/dev/null || true
  fi
  log "Shutdown signal received; exiting after current step."
}
trap handle_signal INT TERM

log "TerraZIM sync starting: source=${SOURCE} staging=${STAGING_DIR} downloads=${DOWNLOADS_DIR} transfers=${TRANSFERS} pull_bwlimit=${PULL_BWLIMIT:-off} r2_bwlimit=${R2_BWLIMIT:-off} r2_shard=${R2_SHARD:-all} watch=${WATCH_SECONDS}s push_r2=${PUSH_R2} dry_run=${DRY_RUN}"

LAST_CYCLE_RC=0
while true; do
  if ! run_sync_cycle; then
    LAST_CYCLE_RC=1
    warn "Sync cycle completed with errors"
  else
    LAST_CYCLE_RC=0
  fi

  if [[ "${WATCH_SECONDS}" -eq 0 || "${STOP_REQUESTED}" -eq 1 ]]; then
    break
  fi

  log "Sleeping ${WATCH_SECONDS}s before next sync cycle..."
  sleep "${WATCH_SECONDS}" &
  SLEEP_PID=$!
  wait "${SLEEP_PID}" 2>/dev/null || true
  SLEEP_PID=""
  if [[ "${STOP_REQUESTED}" -eq 1 ]]; then
    break
  fi
done

log "TerraZIM sync exited."
if [[ "${WATCH_SECONDS}" -eq 0 && "${LAST_CYCLE_RC}" -ne 0 ]]; then
  exit "${LAST_CYCLE_RC}"
fi
