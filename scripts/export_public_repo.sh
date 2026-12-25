#!/usr/bin/env bash
# Export a clean, open-source public release tree for `nosignal-org/nosignalmaps`
# using `git archive HEAD` (guaranteeing zero untracked/local build artifacts) while
# stripping internal operational docs, Forgejo workflows, and the standalone
# NoSignalMesh release workflow (which lives in `nosignal-org/nosignalmesh`), then
# verify the exported tree against the automated public-release hygiene test gate.
#
# Usage:
#   ./scripts/export_public_repo.sh [TARGET_DIR]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
TARGET_DIR="${1:-/tmp/nosignalmaps-public-export}"

rm -rf "${TARGET_DIR}"
mkdir -p "${TARGET_DIR}"

# Export strictly tracked files from HEAD so local build caches (viewer/dist*,
# Pods/, android/app/build/, desktop-tauri/src-tauri/{target,binaries}/,
# node_modules/, .venv/, *.env, etc.) can never leak into the public repo.
git -C "${REPO_ROOT}" archive --format=tar HEAD | tar -xf - -C "${TARGET_DIR}"

# Strip private operational files, internal diagrams, Forgejo-only workflows, and
# the standalone NoSignalMesh release workflow (prevents `v*` tag release collision
# with `.github/workflows/nosignalmaps-desktop-release.yml`).
rm -rf \
  "${TARGET_DIR}/okf" \
  "${TARGET_DIR}/.archify" \
  "${TARGET_DIR}/docs/BACKLOG.md" \
  "${TARGET_DIR}/.forgejo" \
  "${TARGET_DIR}/.github/workflows/nosignalmesh-release.yml"

PYTEST_BIN="${REPO_ROOT}/.venv/bin/pytest"
if [[ ! -x "${PYTEST_BIN}" ]]; then
  COMMON_GIT_DIR="$(git -C "${REPO_ROOT}" rev-parse --git-common-dir 2>/dev/null || true)"
  if [[ -n "${COMMON_GIT_DIR}" && -x "${COMMON_GIT_DIR}/../.venv/bin/pytest" ]]; then
    PYTEST_BIN="${COMMON_GIT_DIR}/../.venv/bin/pytest"
  else
    PYTEST_BIN="$(command -v pytest || echo pytest)"
  fi
fi

PRIV_PATTERNS="${REPO_ROOT}/okf/private_hygiene_patterns.json"
if [[ ! -f "${PRIV_PATTERNS}" ]]; then
  COMMON_GIT_DIR="$(git -C "${REPO_ROOT}" rev-parse --git-common-dir 2>/dev/null || true)"
  if [[ -n "${COMMON_GIT_DIR}" && -f "${COMMON_GIT_DIR}/../okf/private_hygiene_patterns.json" ]]; then
    PRIV_PATTERNS="${COMMON_GIT_DIR}/../okf/private_hygiene_patterns.json"
  else
    PRIV_PATTERNS=""
  fi
fi

echo ">>> Verifying exported public tree at ${TARGET_DIR}..."
PRIVATE_HYGIENE_PATTERNS="${PRIV_PATTERNS}" \
  NOSIGNAL_HYGIENE_ROOT="${TARGET_DIR}" \
  TERRA_HYGIENE_ROOT="${TARGET_DIR}" \
  "${PYTEST_BIN}" "${REPO_ROOT}/tests/test_public_repo_hygiene.py" -v

echo ">>> CLEAN PUBLIC EXPORT READY: ${TARGET_DIR}"
