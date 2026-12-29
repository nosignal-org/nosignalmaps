#!/usr/bin/env bash
# Export a clean, standalone, open-source public release tree for `nosignal-org/nosignalmesh`
# and verify it passes the automated public-release hygiene gate.
#
# Usage:
#   ./scripts/export_public_nosignalmesh.sh [TARGET_DIR]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
TARGET_DIR="${1:-/tmp/nosignalmesh-public-export}"

rm -rf "${TARGET_DIR}"
mkdir -p "${TARGET_DIR}"

# 1. Rust nosignalmesh-node crate (standalone single binary + UniFFI lib)
mkdir -p "${TARGET_DIR}/rust/openmapzim-iroh"
rsync -a --delete \
  --exclude='.git' \
  --exclude='target/' \
  --exclude='.DS_Store' \
  "${REPO_ROOT}/rust/openmapzim-iroh/" "${TARGET_DIR}/rust/openmapzim-iroh/"

# Point exported crate homepage/repository URLs to standalone `nosignal-org/nosignalmesh`
python3 - "${TARGET_DIR}/rust/openmapzim-iroh/Cargo.toml" <<'PY'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
text = p.read_text(encoding="utf-8")
text = text.replace(
    'homepage = "https://github.com/nosignal-org/nosignalmaps"',
    'homepage = "https://github.com/nosignal-org/nosignalmesh"',
)
text = text.replace(
    'repository = "https://github.com/nosignal-org/nosignalmaps"',
    'repository = "https://github.com/nosignal-org/nosignalmesh"',
)
p.write_text(text, encoding="utf-8")
PY

# 2. Embedded ReUI console source (apps/nosignalmesh-ui/)
if [[ -d "${REPO_ROOT}/apps/nosignalmesh-ui" ]]; then
  mkdir -p "${TARGET_DIR}/apps/nosignalmesh-ui"
  rsync -a --delete \
    --exclude='.git' \
    --exclude='node_modules/' \
    --exclude='dist/' \
    --exclude='.DS_Store' \
    "${REPO_ROOT}/apps/nosignalmesh-ui/" "${TARGET_DIR}/apps/nosignalmesh-ui/"
fi

# 3. Dockerfiles & single-node / seeder Docker deployment bundle
mkdir -p "${TARGET_DIR}/deploy"
if [[ -f "${REPO_ROOT}/deploy/Dockerfile.nosignalmesh" ]]; then
  cp -p "${REPO_ROOT}/deploy/Dockerfile.nosignalmesh" "${TARGET_DIR}/Dockerfile"
  cp -p "${REPO_ROOT}/deploy/Dockerfile.nosignalmesh" "${TARGET_DIR}/deploy/Dockerfile.nosignalmesh"
fi
if [[ -f "${REPO_ROOT}/deploy/Dockerfile.iroh" ]]; then
  cp -p "${REPO_ROOT}/deploy/Dockerfile.iroh" "${TARGET_DIR}/deploy/Dockerfile.iroh"
fi
if [[ -d "${REPO_ROOT}/deploy/seeder-node" ]]; then
  mkdir -p "${TARGET_DIR}/deploy/seeder-node"
  rsync -a --delete \
    --exclude='*.env' \
    --exclude='.env*' \
    --exclude='.DS_Store' \
    --exclude='Dockerfile.openmapzim' \
    --exclude='Dockerfile.slicer' \
    --exclude='docker-compose.yml' \
    --exclude='nginx.conf' \
    "${REPO_ROOT}/deploy/seeder-node/" "${TARGET_DIR}/deploy/seeder-node/"
fi

# 4. Release workflow & cross-platform build script
for wf in nosignalmesh-release.yml nosignalmesh-docker.yml; do
  if [[ -f "${REPO_ROOT}/.github/workflows/${wf}" ]]; then
    mkdir -p "${TARGET_DIR}/.github/workflows"
    cp -p "${REPO_ROOT}/.github/workflows/${wf}" \
      "${TARGET_DIR}/.github/workflows/${wf}"
  fi
done
if [[ -f "${REPO_ROOT}/scripts/build_nosignalmesh_release.sh" ]]; then
  mkdir -p "${TARGET_DIR}/scripts"
  cp -p "${REPO_ROOT}/scripts/build_nosignalmesh_release.sh" \
    "${TARGET_DIR}/scripts/build_nosignalmesh_release.sh"
fi

# 5. Documentation
mkdir -p "${TARGET_DIR}/docs"
for doc in GETTING_STARTED.md DESKTOP_QUICKSTART.md NOSIGNALMESH_GUIDE.md NOSIGNALMESH_API_REFERENCE.md; do
  if [[ -f "${REPO_ROOT}/docs/${doc}" ]]; then
    cp -p "${REPO_ROOT}/docs/${doc}" "${TARGET_DIR}/docs/${doc}"
  fi
done
if [[ -f "${REPO_ROOT}/docs/images/quickstart/05-mesh-console-rpi.webp" ]]; then
  mkdir -p "${TARGET_DIR}/docs/images/quickstart"
  cp -p "${REPO_ROOT}/docs/images/quickstart/05-mesh-console-rpi.webp" \
    "${TARGET_DIR}/docs/images/quickstart/05-mesh-console-rpi.webp"
fi

# 6. Dual MIT OR Apache-2.0 licensing, notices, trademarks & contributing guide
cp -p "${REPO_ROOT}/rust/openmapzim-iroh/LICENSE-MIT" "${TARGET_DIR}/LICENSE-MIT"
cp -p "${REPO_ROOT}/rust/openmapzim-iroh/LICENSE-APACHE" "${TARGET_DIR}/LICENSE-APACHE"
cat > "${TARGET_DIR}/LICENSE" <<'EOF'
NoSignalMesh (`nosignalmesh-node`) is dual-licensed under either of:

- Apache License, Version 2.0 ([LICENSE-APACHE](LICENSE-APACHE) or http://www.apache.org/licenses/LICENSE-2.0)
- MIT License ([LICENSE-MIT](LICENSE-MIT) or http://opensource.org/licenses/MIT)

at your option.
EOF
cp -p "${REPO_ROOT}/rust/openmapzim-iroh/NOTICE" "${TARGET_DIR}/NOTICE"
cp -p "${REPO_ROOT}/TRADEMARKS.md" "${TARGET_DIR}/TRADEMARKS.md"
cp -p "${REPO_ROOT}/CONTRIBUTING.md" "${TARGET_DIR}/CONTRIBUTING.md"

# 7. Standalone README for github.com/nosignal-org/nosignalmesh
cat > "${TARGET_DIR}/README.md" <<'EOF'
# NoSignalMesh (`nosignalmesh-node`)

**NoSignalMesh** ([nosignalmesh.org](https://nosignalmesh.org), [github.com/nosignal-org/nosignalmesh](https://github.com/nosignal-org/nosignalmesh)) is a zero-dependency, single-binary Rust peer-to-peer node for distributing, verifying, seeding, and locally serving offline OpenZIM (`.zim` + `.zim.idx`) map and knowledge packs over **Iroh QUIC**, **16 KiB BLAKE3/BAO**, and local **HTTP `206` Range** / mDNS LAN discovery.

Paired with [NoSignalMaps](https://github.com/nosignal-org/nosignalmaps), `nosignalmesh-node` runs on macOS, Linux (x86_64, ARM64, ARMv7 static musl), Raspberry Pi, Windows, and Docker — and includes both an embedded local operator console (`/mesh/`) and native `/content/<archive_id>/` offline browser viewing.

## Quickstart (v0.1.4)

Download the prebuilt binary for your platform from [Releases](https://github.com/nosignal-org/nosignalmesh/releases/tag/v0.1.4) and verify its SHA-256 checksum, or build from source:

```bash
# Run with default local data directory (auto-opens http://127.0.0.1:8094/mesh/)
./nosignalmesh-node --zim-dir ~/zims --state-dir ~/.nosignalmesh

# Print CLI help & flags
./nosignalmesh-node --help

# Run prebuilt multi-arch Docker image from GHCR (amd64 / arm64 / armv7)
docker compose -f deploy/seeder-node/docker-compose.single.yml up -d

# Or build the container locally in ~3s from the latest static-musl release binary
docker build -t nosignalmesh-node:local .

# Build binary directly from source (requires Rust 1.85+)
cargo build --release --manifest-path rust/openmapzim-iroh/Cargo.toml --bin nosignalmesh-node
```

Once running:

1. Open **`http://127.0.0.1:8094/mesh/`** in your browser.
2. Pull `openmapzim_viewer.zim`, `openmapzim_world_base.zim`, and your state or `z16–z17` 1m UHD terrain / marine packs.
3. Click **Open Offline Map** to launch the 100% air-gapped 3D MapLibre viewer directly from `/content/openmapzim_viewer/index.html`.
4. To share packs with phones over local camp Wi-Fi, expose the read-only drop plane with `--drop-listen 0.0.0.0:8095` (advertised automatically over `_nosignalmesh._tcp.local.` mDNS).

## Repository Layout

- `rust/openmapzim-iroh/` — Rust `nosignalmesh-node` binary, Iroh QUIC/BAO swarm engine, pure-Rust OpenZIM reader (`/content/`, `/zim/`, `/ui/`), mDNS broadcaster, NoSignalDrop, and UniFFI mobile bindings.
- `apps/nosignalmesh-ui/` — React/TypeScript source for the embedded zero-CDN operator console (`rust/openmapzim-iroh/assets/webui.html`).
- `Dockerfile` / `deploy/Dockerfile.nosignalmesh` — Fast multi-arch Dockerfile packaging prebuilt static-musl `nosignalmesh-node` release binaries (`BINARY_SOURCE=release|local|source`).
- `deploy/seeder-node/` — Docker Compose deployment stack for always-on seeders and home servers (`docker-compose.single.yml` pulls `ghcr.io/nosignal-org/nosignalmesh-node`; add `docker-compose.build.yml` to build locally).
- `docs/` — [Desktop Quickstart](docs/DESKTOP_QUICKSTART.md), [Operator & Self-Hosting Guide](docs/NOSIGNALMESH_GUIDE.md), and [HTTP & QUIC API Reference](docs/NOSIGNALMESH_API_REFERENCE.md).

## Running Tests

```bash
cargo test --manifest-path rust/openmapzim-iroh/Cargo.toml -- --test-threads=4
```

## Licensing & Notices

Dual-licensed under **`MIT OR Apache-2.0`** — see [LICENSE](LICENSE), [LICENSE-MIT](LICENSE-MIT), [LICENSE-APACHE](LICENSE-APACHE), [NOTICE](NOTICE), and [TRADEMARKS.md](TRADEMARKS.md).
EOF

# 8. Minimal .gitignore for standalone repo
cat > "${TARGET_DIR}/.gitignore" <<'EOF'
rust/openmapzim-iroh/target/
apps/nosignalmesh-ui/node_modules/
apps/nosignalmesh-ui/dist/
*.env
.env*
.DS_Store
EOF

# 9. Verify exported public tree passes the hygiene gate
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

echo ">>> Verifying exported public NoSignalMesh tree at ${TARGET_DIR}..."
PRIVATE_HYGIENE_PATTERNS="${PRIV_PATTERNS}" \
  NOSIGNAL_HYGIENE_ROOT="${TARGET_DIR}" \
  TERRA_HYGIENE_ROOT="${TARGET_DIR}" \
  "${PYTEST_BIN}" "${REPO_ROOT}/tests/test_public_repo_hygiene.py" -v

echo ">>> CLEAN PUBLIC NOSIGNALMESH EXPORT READY: ${TARGET_DIR}"
