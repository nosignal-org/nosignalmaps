#include "zstd_shim.h"

#include <stdlib.h>
#include <string.h>

/* Forward declarations matching amalgamated zstddeclib.c (BSD-3-Clause, v1.5.6) */
typedef struct ZSTD_DCtx_s ZSTD_DCtx;
typedef struct ZSTD_inBuffer_s {
    const void* src;
    size_t size;
    size_t pos;
} ZSTD_inBuffer;
typedef struct ZSTD_outBuffer_s {
    void* dst;
    size_t size;
    size_t pos;
} ZSTD_outBuffer;

extern unsigned long long ZSTD_getFrameContentSize(const void* src, size_t srcSize);
extern size_t ZSTD_decompress(void* dst, size_t dstCapacity, const void* src, size_t compressedSize);
extern unsigned ZSTD_isError(size_t code);
extern ZSTD_DCtx* ZSTD_createDCtx(void);
extern size_t ZSTD_freeDCtx(ZSTD_DCtx* dctx);
extern size_t ZSTD_decompressStream(ZSTD_DCtx* zds, ZSTD_outBuffer* output, ZSTD_inBuffer* input);

uint64_t nsm_zstd_frame_content_size(const void* src, size_t src_size) {
    if (!src || src_size < 4) return NSM_ZSTD_CONTENTSIZE_ERROR;
    return (uint64_t)ZSTD_getFrameContentSize(src, src_size);
}

size_t nsm_zstd_decompress(
    void* dst,
    size_t dst_capacity,
    const void* src,
    size_t src_size
) {
    if (!dst || !src || src_size == 0) return SIZE_MAX;
    size_t res = ZSTD_decompress(dst, dst_capacity, src, src_size);
    if (ZSTD_isError(res)) return SIZE_MAX;
    return res;
}

int nsm_zstd_decompress_bounded(
    const void* src,
    size_t src_size,
    size_t max_out_bytes,
    uint8_t** out_buf,
    size_t* out_size
) {
    if (!src || src_size == 0 || max_out_bytes == 0 || !out_buf || !out_size) {
        return -1;
    }
    *out_buf = NULL;
    *out_size = 0;

    uint64_t known = nsm_zstd_frame_content_size(src, src_size);
    if (known == NSM_ZSTD_CONTENTSIZE_ERROR) {
        return -2;
    }
    if (known != NSM_ZSTD_CONTENTSIZE_UNKNOWN) {
        if (known > (uint64_t)max_out_bytes) {
            return -3; /* Exceeds safety cap */
        }
        size_t alloc_sz = known > 0 ? (size_t)known : 1;
        uint8_t* buf = (uint8_t*)malloc(alloc_sz);
        if (!buf) return -4;
        size_t dec = ZSTD_decompress(buf, (size_t)known, src, src_size);
        if (ZSTD_isError(dec)) {
            free(buf);
            return -5;
        }
        *out_buf = buf;
        *out_size = dec;
        return 0;
    }

    ZSTD_DCtx* dctx = ZSTD_createDCtx();
    if (!dctx) return -6;

    size_t cap = 65536;
    if (cap > max_out_bytes) cap = max_out_bytes;
    uint8_t* buf = (uint8_t*)malloc(cap);
    if (!buf) {
        ZSTD_freeDCtx(dctx);
        return -4;
    }

    ZSTD_inBuffer in_buf = { src, src_size, 0 };
    size_t total = 0;
    for (;;) {
        if (total == cap) {
            if (cap >= max_out_bytes) {
                free(buf);
                ZSTD_freeDCtx(dctx);
                return -3; /* Output exceeds safety cap */
            }
            size_t next_cap = cap < (max_out_bytes / 2) ? cap * 2 : max_out_bytes;
            uint8_t* grown = (uint8_t*)realloc(buf, next_cap);
            if (!grown) {
                free(buf);
                ZSTD_freeDCtx(dctx);
                return -4;
            }
            buf = grown;
            cap = next_cap;
        }
        ZSTD_outBuffer out_wrap = { buf + total, cap - total, 0 };
        size_t ret = ZSTD_decompressStream(dctx, &out_wrap, &in_buf);
        total += out_wrap.pos;
        if (ZSTD_isError(ret)) {
            free(buf);
            ZSTD_freeDCtx(dctx);
            return -5;
        }
        if (ret == 0 && in_buf.pos >= in_buf.size) {
            break;
        }
        if (out_wrap.pos == 0 && ret != 0) {
            /* Guard against stalled stream */
            if (cap >= max_out_bytes) {
                free(buf);
                ZSTD_freeDCtx(dctx);
                return -3;
            }
        }
    }

    ZSTD_freeDCtx(dctx);
    *out_buf = buf;
    *out_size = total;
    return 0;
}

void nsm_zstd_free(void* ptr) {
    free(ptr);
}
