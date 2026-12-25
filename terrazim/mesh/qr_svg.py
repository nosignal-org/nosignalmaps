"""Zero-dependency ISO/IEC 18004 QR Code SVG encoder (Byte mode, ECC Level L, Versions 1–15)."""

from __future__ import annotations

import base64
import json
import zlib
from typing import Any

_QR_SPECS_L: tuple[tuple[int, int, int, int, int, int, int, tuple[int, ...]], ...] = (
    # (version, size, ec_per_block, blocks_g1, data_per_b1, blocks_g2, data_per_b2, align_centers)
    (1,  21, 7,  1, 19,  0, 0,  ()),
    (2,  25, 10, 1, 34,  0, 0,  (6, 18)),
    (3,  29, 15, 1, 55,  0, 0,  (6, 22)),
    (4,  33, 20, 1, 80,  0, 0,  (6, 26)),
    (5,  37, 26, 1, 108, 0, 0,  (6, 30)),
    (6,  41, 18, 2, 68,  0, 0,  (6, 34)),
    (7,  45, 20, 2, 78,  0, 0,  (6, 22, 38)),
    (8,  49, 24, 2, 97,  0, 0,  (6, 24, 42)),
    (9,  53, 30, 2, 116, 0, 0,  (6, 26, 46)),
    (10, 57, 18, 2, 68,  2, 69, (6, 28, 50)),
    (11, 61, 20, 4, 81,  0, 0,  (6, 30, 54)),
    (12, 65, 24, 2, 92,  2, 93, (6, 32, 58)),
    (13, 69, 26, 4, 107, 0, 0,  (6, 34, 62)),
    (14, 73, 30, 3, 115, 1, 116, (6, 26, 46, 66)),
    (15, 77, 22, 5, 87,  1, 88, (6, 26, 48, 70)),
)

_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    return 0 if (a == 0 or b == 0) else _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_encode(data: bytes, ec_count: int) -> bytes:
    poly = [1]
    for i in range(ec_count):
        nxt = [0] * (len(poly) + 1)
        root = _GF_EXP[i]
        for j, coeff in enumerate(poly):
            nxt[j] ^= coeff
            nxt[j + 1] ^= _gf_mul(coeff, root)
        poly = nxt
    res = [0] * ec_count
    for byte in data:
        factor = byte ^ res[0]
        res = res[1:] + [0]
        if factor != 0:
            for j in range(ec_count):
                res[j] ^= _gf_mul(poly[j + 1], factor)
    return bytes(res)


def _format_bits(mask: int) -> int:
    data = (0b01 << 3) | (mask & 0x7)
    rem = data << 10
    for bit in range(14, 9, -1):
        if (rem >> bit) & 1:
            rem ^= 0x537 << (bit - 10)
    return ((data << 10) | rem) ^ 0x5412


def _version_bits(version: int) -> int:
    rem = version << 12
    for bit in range(17, 11, -1):
        if (rem >> bit) & 1:
            rem ^= 0x1F25 << (bit - 12)
    return (version << 12) | rem


def _place_finder(mat: list[int], size: int, r0: int, c0: int) -> None:
    for dr in range(-1, 8):
        for dc in range(-1, 8):
            r, c = r0 + dr, c0 + dc
            if 0 <= r < size and 0 <= c < size:
                in_outer = 0 <= dr <= 6 and 0 <= dc <= 6
                dark = in_outer and (dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4))
                mat[r * size + c] = 2 if dark else -2


def _place_alignment(mat: list[int], size: int, r0: int, c0: int) -> None:
    for dr in range(-2, 3):
        for dc in range(-2, 3):
            dark = abs(dr) == 2 or abs(dc) == 2 or (dr == 0 and dc == 0)
            mat[(r0 + dr) * size + (c0 + dc)] = 2 if dark else -2


def encode_qr_matrix(text: str) -> tuple[int, list[list[bool]]]:
    payload = text.encode("utf-8")
    spec = None
    for s in _QR_SPECS_L:
        cap_cw = s[3] * s[4] + s[5] * s[6]
        header_bits = 12 if s[0] <= 9 else 20
        if (header_bits + len(payload) * 8 + 7) // 8 <= cap_cw:
            spec = s
            break
    if spec is None:
        raise ValueError(f"QR payload too large ({len(payload)} bytes; max ~520 bytes)")

    version, size, ec_per_block, b_g1, d_b1, b_g2, d_b2, align = spec
    total_data_cw = b_g1 * d_b1 + b_g2 * d_b2

    bits: list[int] = []

    def push(val: int, length: int) -> None:
        for i in range(length - 1, -1, -1):
            bits.append((val >> i) & 1)

    push(0b0100, 4)
    push(len(payload), 8 if version <= 9 else 16)
    for b in payload:
        push(b, 8)
    total_bits = total_data_cw * 8
    push(0, min(4, total_bits - len(bits)))
    while len(bits) % 8 != 0:
        bits.append(0)
    pad_idx = 0
    while len(bits) < total_bits:
        push(0xEC if pad_idx % 2 == 0 else 0x11, 8)
        pad_idx += 1

    data_cw = bytes(int("".join(str(bits[i + k]) for k in range(8)), 2) for i in range(0, total_bits, 8))

    blocks: list[bytes] = []
    ec_blocks: list[bytes] = []
    cur = 0
    for _ in range(b_g1):
        sl = data_cw[cur : cur + d_b1]
        cur += d_b1
        blocks.append(sl)
        ec_blocks.append(_rs_encode(sl, ec_per_block))
    for _ in range(b_g2):
        sl = data_cw[cur : cur + d_b2]
        cur += d_b2
        blocks.append(sl)
        ec_blocks.append(_rs_encode(sl, ec_per_block))

    interleaved: list[int] = []
    for i in range(max(d_b1, d_b2)):
        for blk in blocks:
            if i < len(blk):
                interleaved.append(blk[i])
    for i in range(ec_per_block):
        for ec in ec_blocks:
            if i < len(ec):
                interleaved.append(ec[i])

    mat = [0] * (size * size)
    _place_finder(mat, size, 0, 0)
    _place_finder(mat, size, 0, size - 7)
    _place_finder(mat, size, size - 7, 0)
    for i in range(8, size - 8):
        v = 2 if i % 2 == 0 else -2
        if mat[6 * size + i] == 0:
            mat[6 * size + i] = v
        if mat[i * size + 6] == 0:
            mat[i * size + 6] = v
    for r in align:
        for c in align:
            if mat[r * size + c] == 0:
                _place_alignment(mat, size, r, c)
    mat[(4 * version + 9) * size + 8] = 2
    for i in range(9):
        if mat[8 * size + i] == 0:
            mat[8 * size + i] = -2
        if mat[i * size + 8] == 0:
            mat[i * size + 8] = -2
    for i in range(8):
        if mat[8 * size + (size - 1 - i)] == 0:
            mat[8 * size + (size - 1 - i)] = -2
        if mat[(size - 1 - i) * size + 8] == 0:
            mat[(size - 1 - i) * size + 8] = -2
    if version >= 7:
        vbits = _version_bits(version)
        for i in range(18):
            bit = 2 if ((vbits >> i) & 1) else -2
            a, b = divmod(i, 3)
            mat[a * size + (size - 11 + b)] = bit
            mat[(size - 11 + b) * size + a] = bit

    bit_idx = 0
    total_payload_bits = len(interleaved) * 8
    up = True
    col = size - 1
    while col >= 1:
        if col == 6:
            col -= 1
        for step in range(size):
            row = (size - 1 - step) if up else step
            for c in (col, col - 1):
                if mat[row * size + c] != 0:
                    continue
                val = False
                if bit_idx < total_payload_bits:
                    val = bool((interleaved[bit_idx >> 3] >> (7 - (bit_idx & 7))) & 1)
                bit_idx += 1
                mat[row * size + c] = 1 if val else -1
        up = not up
        col -= 2

    best_grid: list[list[bool]] = []
    best_score = 10**9
    for mask_id in range(4):
        masked = list(mat)
        for r in range(size):
            for c in range(size):
                cur_v = masked[r * size + c]
                if cur_v in (1, -1):
                    flip = (
                        (r + c) % 2 == 0
                        if mask_id == 0
                        else r % 2 == 0
                        if mask_id == 1
                        else c % 3 == 0
                        if mask_id == 2
                        else (r + c) % 3 == 0
                    )
                    if flip:
                        masked[r * size + c] = -cur_v
        fmt = _format_bits(mask_id)
        for i in range(6):
            v = 2 if ((fmt >> i) & 1) else -2
            masked[8 * size + i] = v
            masked[(size - 1 - i) * size + 8] = v
        b6 = 2 if ((fmt >> 6) & 1) else -2
        masked[8 * size + 7] = b6
        masked[(size - 7) * size + 8] = b6
        masked[8 * size + 8] = 2 if ((fmt >> 7) & 1) else -2
        masked[7 * size + 8] = 2 if ((fmt >> 8) & 1) else -2
        for i in range(9, 15):
            v = 2 if ((fmt >> i) & 1) else -2
            masked[(14 - i) * size + 8] = v
            masked[8 * size + (size - 15 + i)] = v
        grid = [[masked[r * size + c] > 0 for c in range(size)] for r in range(size)]
        dark = sum(sum(1 for cell in row if cell) for row in grid)
        score = abs((dark * 100) // (size * size) - 50)
        if score < best_score:
            best_score = score
            best_grid = grid
    return version, best_grid


def encode_qr_svg(text: str, *, size_px: int = 240, margin: int = 4) -> tuple[int, str]:
    version, mat = encode_qr_matrix(text)
    n = len(mat)
    vb = n + margin * 2
    rects = [
        f'<rect x="{c + margin}" y="{r + margin}" width="1" height="1"/>'
        for r, row in enumerate(mat)
        for c, dark in enumerate(row)
        if dark
    ]
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size_px}" height="{size_px}" '
        f'viewBox="0 0 {vb} {vb}" shape-rendering="crispEdges" role="img" aria-label="NoSignalMesh QR Code">'
        f'<rect width="{vb}" height="{vb}" fill="#ffffff"/>'
        f'<g fill="#0a0e12">{"".join(rects)}</g></svg>'
    )
    return version, svg


def build_mission_qr_uri(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    compressed = zlib.compress(raw, level=9)
    b64 = base64.urlsafe_b64encode(compressed).decode("ascii").rstrip("=")
    return f"nosignalmaps://m?v=1&d={b64}"
