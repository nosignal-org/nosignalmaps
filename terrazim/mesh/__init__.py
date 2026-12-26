"""TerraZIM / OpenMapZIM Iroh & BLAKE3 P2P mesh node core package."""

from __future__ import annotations

from typing import Any

from terrazim.mesh.blake3 import (
    CHUNK_SIZE_BYTES,
    Blake3Hasher,
    PureBlake3Hasher,
    blake3_digest,
    blake3_file,
    blake3_hex,
    chunk_count_for_size,
    hash_file_blake3_and_sha256,
    verify_chunk_range,
    verify_file_blake3,
)
from terrazim.mesh.inventory import (
    ArchiveInventory,
    build_iroh_ticket,
    load_or_create_node_key,
)
from terrazim.mesh.outboard_verify import (
    BAO_CHUNK_GROUP_BYTES,
    BAO_CHUNK_GROUP_LOG,
    OutboardVerificationError,
    build_preorder_outboard_bytes,
    build_webseed_upload_plan,
    default_outboard_path,
    expected_outboard_size,
    generate_outboard_file,
    preflight_directory,
    verify_archive_outboard_pair,
    verify_outboard_structure,
)
from terrazim.mesh.policy import (
    BWPROBE_HARD_MAX_BYTES,
    BWPROBE_HARD_MAX_DURATION_S,
    MeshConfig,
    PolicyConfig,
    PolicyEngine,
    PolicyValidationError,
    QuotasConfig,
    RateLimitsConfig,
    SchedulesConfig,
    ScheduleWindow,
    TokenBucket,
    atomic_write_json,
    is_lan_ip,
    is_request_lan_exempt,
    is_trusted_proxy_ip,
    parse_strict_json,
    resolve_effective_ip,
)

_NODE_EXPORTS = frozenset({
    "MAX_RANGE_LENGTH_BYTES",
    "MeshHTTPResponse",
    "MeshNodeService",
    "create_mesh_server",
    "main",
    "make_mesh_handler",
    "run_mesh_server",
    "send_mesh_cors_headers",
    "write_mesh_http_response",
})


def __getattr__(name: str) -> Any:
    if name in _NODE_EXPORTS:
        from terrazim.mesh import node

        return getattr(node, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "ArchiveInventory",
    "BAO_CHUNK_GROUP_BYTES",
    "BAO_CHUNK_GROUP_LOG",
    "BWPROBE_HARD_MAX_BYTES",
    "BWPROBE_HARD_MAX_DURATION_S",
    "Blake3Hasher",
    "CHUNK_SIZE_BYTES",
    "MAX_RANGE_LENGTH_BYTES",
    "MeshConfig",
    "MeshHTTPResponse",
    "MeshNodeService",
    "OutboardVerificationError",
    "PolicyConfig",
    "PolicyEngine",
    "PolicyValidationError",
    "PureBlake3Hasher",
    "QuotasConfig",
    "RateLimitsConfig",
    "ScheduleWindow",
    "SchedulesConfig",
    "TokenBucket",
    "atomic_write_json",
    "blake3_digest",
    "blake3_file",
    "blake3_hex",
    "build_iroh_ticket",
    "build_preorder_outboard_bytes",
    "build_webseed_upload_plan",
    "chunk_count_for_size",
    "create_mesh_server",
    "default_outboard_path",
    "expected_outboard_size",
    "generate_outboard_file",
    "hash_file_blake3_and_sha256",
    "is_lan_ip",
    "is_request_lan_exempt",
    "is_trusted_proxy_ip",
    "load_or_create_node_key",
    "main",
    "make_mesh_handler",
    "parse_strict_json",
    "preflight_directory",
    "resolve_effective_ip",
    "run_mesh_server",
    "send_mesh_cors_headers",
    "verify_archive_outboard_pair",
    "verify_chunk_range",
    "verify_file_blake3",
    "verify_outboard_structure",
    "write_mesh_http_response",
]
