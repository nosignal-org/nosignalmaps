#ifndef NSM_ZSTD_SHIM_H
#define NSM_ZSTD_SHIM_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/**
 * Sentinel values returned by nsm_zstd_frame_content_size().
 */
#define NSM_ZSTD_CONTENTSIZE_UNKNOWN ((uint64_t)(0ULL - 1ULL))
#define NSM_ZSTD_CONTENTSIZE_ERROR   ((uint64_t)(0ULL - 2ULL))

/**
 * Returns the decompressed frame content size if encoded in the Zstd header,
 * NSM_ZSTD_CONTENTSIZE_UNKNOWN if absent, or NSM_ZSTD_CONTENTSIZE_ERROR on invalid input.
 */
uint64_t nsm_zstd_frame_content_size(const void* src, size_t src_size);

/**
 * Decompresses a Zstd frame into caller-allocated dst (capacity dst_capacity).
 * Returns decompressed byte count on success, or SIZE_MAX on error.
 */
size_t nsm_zstd_decompress(
    void* dst,
    size_t dst_capacity,
    const void* src,
    size_t src_size
);

/**
 * Streaming bounded decompression for Zstd frames whose header omits content size
 * (NSM_ZSTD_CONTENTSIZE_UNKNOWN). Allocates a buffer up to max_out_bytes and writes
 * pointer + byte count to *out_buf / *out_size. Caller must free(*out_buf) via
 * nsm_zstd_free().
 *
 * Returns 0 on success, non-zero on error or if output exceeds max_out_bytes.
 */
int nsm_zstd_decompress_bounded(
    const void* src,
    size_t src_size,
    size_t max_out_bytes,
    uint8_t** out_buf,
    size_t* out_size
);

void nsm_zstd_free(void* ptr);

#ifdef __cplusplus
}
#endif

#endif /* NSM_ZSTD_SHIM_H */
