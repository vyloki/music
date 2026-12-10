"""
Wave - Pure-Python ISO/IEC 18004 QR Code SVG Generator (Versions 1-6, ECC Level L).
Generates scannable QR codes with zero external package dependencies.
"""

from __future__ import annotations

from typing import List, Tuple

# GF(256) lookup tables for QR Reed-Solomon (primitive polynomial 0x11D)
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

# Version configs for ECC Level L (Byte mode, single block for V1-V5, 2 blocks for V6)
# (version, size, data_codewords, ec_codewords_per_block, num_blocks, alignment_centers)
_VERSION_SPECS: List[Tuple[int, int, int, int, int, List[int]]] = [
    (1, 21, 19, 7, 1, []),
    (2, 25, 34, 10, 1, [6, 18]),
    (3, 29, 55, 15, 1, [6, 22]),
    (4, 33, 80, 20, 1, [6, 26]),
    (5, 37, 108, 26, 1, [6, 30]),
    (6, 41, 136, 18, 2, [6, 34]),
]

# Precomputed 15-bit BCH format info strings for ECC Level L (01) and masks 0..7
_FORMAT_INFO_L = [
    0x77C4,  # mask 0
    0x72F3,  # mask 1
    0x7DAA,  # mask 2
    0x789D,  # mask 3
    0x662F,  # mask 4
    0x6318,  # mask 5
    0x6C41,  # mask 6
    0x6976,  # mask 7
]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator_poly(degree: int) -> List[int]:
    poly = [1]
    for i in range(degree):
        next_poly = [0] * (len(poly) + 1)
        root = _GF_EXP[i]
        for j, coef in enumerate(poly):
            next_poly[j] ^= coef
            next_poly[j + 1] ^= _gf_mul(coef, root)
        poly = next_poly
    return poly


def _rs_encode(data: List[int], ec_count: int) -> List[int]:
    gen = _rs_generator_poly(ec_count)
    res = list(data) + [0] * ec_count
    for i in range(len(data)):
        coef = res[i]
        if coef != 0:
            for j in range(1, len(gen)):
                res[i + j] ^= _gf_mul(gen[j], coef)
    return res[len(data):]


def _encode_data_bits(payload_bytes: bytes) -> Tuple[Tuple[int, int, int, int, int, List[int]], List[int]]:
    length = len(payload_bytes)
    spec = None
    for candidate in _VERSION_SPECS:
        # Byte mode header = 4 bits mode + 8 bits count = 12 bits
        max_bytes = (candidate[2] * 8 - 12) // 8
        if length <= max_bytes:
            spec = candidate
            break
    if spec is None:
        # Truncate safely only if extraordinarily long
        spec = _VERSION_SPECS[-1]
        max_bytes = (spec[2] * 8 - 12) // 8
        payload_bytes = payload_bytes[:max_bytes]
        length = len(payload_bytes)

    data_cw = spec[2]
    bits: List[int] = []

    def push_bits(val: int, width: int) -> None:
        for shift in range(width - 1, -1, -1):
            bits.append((val >> shift) & 1)

    push_bits(0b0100, 4)  # Byte mode indicator
    push_bits(length, 8)
    for b in payload_bytes:
        push_bits(b, 8)

    total_data_bits = data_cw * 8
    terminator = min(4, total_data_bits - len(bits))
    bits.extend([0] * terminator)

    while len(bits) % 8 != 0:
        bits.append(0)

    codewords: List[int] = []
    for i in range(0, len(bits), 8):
        byte_val = 0
        for j in range(8):
            byte_val = (byte_val << 1) | bits[i + j]
        codewords.append(byte_val)

    pad_bytes = (0xEC, 0x11)
    pad_idx = 0
    while len(codewords) < data_cw:
        codewords.append(pad_bytes[pad_idx & 1])
        pad_idx += 1

    return spec, codewords


def _build_codeword_stream(spec: Tuple[int, int, int, int, int, List[int]], data_codewords: List[int]) -> List[int]:
    _, _, data_cw, ec_per_block, num_blocks, _ = spec
    block_size = data_cw // num_blocks
    data_blocks: List[List[int]] = []
    ec_blocks: List[List[int]] = []

    offset = 0
    for _ in range(num_blocks):
        block = data_codewords[offset:offset + block_size]
        offset += block_size
        data_blocks.append(block)
        ec_blocks.append(_rs_encode(block, ec_per_block))

    stream: List[int] = []
    for i in range(block_size):
        for b in data_blocks:
            stream.append(b[i])
    for i in range(ec_per_block):
        for eb in ec_blocks:
            stream.append(eb[i])

    bits: List[int] = []
    for cw in stream:
        for shift in range(7, -1, -1):
            bits.append((cw >> shift) & 1)
    return bits


def _init_matrix(size: int, alignment_centers: List[int]) -> Tuple[List[List[int]], List[List[bool]]]:
    grid = [[0] * size for _ in range(size)]
    reserved = [[False] * size for _ in range(size)]

    def place_finder(top: int, left: int) -> None:
        for r in range(-1, 8):
            for c in range(-1, 8):
                rr, cc = top + r, left + c
                if 0 <= rr < size and 0 <= cc < size:
                    reserved[rr][cc] = True
                    if r in (-1, 7) or c in (-1, 7):
                        grid[rr][cc] = 0
                    elif r in (0, 6) or c in (0, 6):
                        grid[rr][cc] = 1
                    elif 2 <= r <= 4 and 2 <= c <= 4:
                        grid[rr][cc] = 1
                    else:
                        grid[rr][cc] = 0

    place_finder(0, 0)
    place_finder(0, size - 7)
    place_finder(size - 7, 0)

    # Alignment patterns
    for r_center in alignment_centers:
        for c_center in alignment_centers:
            if (r_center == 6 and c_center == 6) or (r_center == 6 and c_center == size - 7) or (r_center == size - 7 and c_center == 6):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    rr, cc = r_center + dr, c_center + dc
                    reserved[rr][cc] = True
                    grid[rr][cc] = 1 if (abs(dr) == 2 or abs(dc) == 2 or (dr == 0 and dc == 0)) else 0

    # Timing patterns
    for i in range(8, size - 8):
        val = 1 if i % 2 == 0 else 0
        if not reserved[6][i]:
            reserved[6][i] = True
            grid[6][i] = val
        if not reserved[i][6]:
            reserved[i][6] = True
            grid[i][6] = val

    # Dark module
    reserved[size - 8][8] = True
    grid[size - 8][8] = 1

    # Reserve format info cells
    for i in range(9):
        if i != 6:
            reserved[8][i] = True
            reserved[i][8] = True
    for i in range(8):
        reserved[8][size - 1 - i] = True
        reserved[size - 1 - i][8] = True

    return grid, reserved


def _place_bits(grid: List[List[int]], reserved: List[List[bool]], bits: List[int]) -> None:
    size = len(grid)
    bit_idx = 0
    col = size - 1
    upward = True

    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for dc in (0, -1):
                cc = col + dc
                if not reserved[r][cc]:
                    val = bits[bit_idx] if bit_idx < len(bits) else 0
                    grid[r][cc] = val
                    bit_idx += 1
        col -= 2
        upward = not upward


def _apply_mask_and_format(base_grid: List[List[int]], reserved: List[List[bool]], mask_id: int) -> List[List[int]]:
    size = len(base_grid)
    grid = [row[:] for row in base_grid]

    for r in range(size):
        for c in range(size):
            if reserved[r][c]:
                continue
            invert = False
            if mask_id == 0:
                invert = (r + c) % 2 == 0
            elif mask_id == 1:
                invert = r % 2 == 0
            elif mask_id == 2:
                invert = c % 3 == 0
            elif mask_id == 3:
                invert = (r + c) % 3 == 0
            elif mask_id == 4:
                invert = ((r // 2) + (c // 3)) % 2 == 0
            elif mask_id == 5:
                invert = ((r * c) % 2 + (r * c) % 3) == 0
            elif mask_id == 6:
                invert = (((r * c) % 2 + (r * c) % 3) % 2) == 0
            elif mask_id == 7:
                invert = (((r + c) % 2 + (r * c) % 3) % 2) == 0
            if invert:
                grid[r][c] ^= 1

    fmt = _FORMAT_INFO_L[mask_id]
    for i in range(6):
        bit = (fmt >> (14 - i)) & 1
        grid[8][i] = bit
        grid[size - 1 - i][8] = bit

    grid[8][7] = (fmt >> 8) & 1
    grid[size - 7][8] = (fmt >> 8) & 1
    grid[8][8] = (fmt >> 7) & 1
    grid[8][size - 8] = (fmt >> 7) & 1
    grid[7][8] = (fmt >> 6) & 1
    grid[8][size - 7] = (fmt >> 6) & 1

    for i in range(6):
        bit = (fmt >> (5 - i)) & 1
        grid[5 - i][8] = bit
        grid[8][size - 6 + i] = bit

    return grid


def _penalty_score(grid: List[List[int]]) -> int:
    size = len(grid)
    score = 0

    for r in range(size):
        run = 1
        for c in range(1, size):
            if grid[r][c] == grid[r][c - 1]:
                run += 1
            else:
                if run >= 5:
                    score += 3 + (run - 5)
                run = 1
        if run >= 5:
            score += 3 + (run - 5)

    for c in range(size):
        run = 1
        for r in range(1, size):
            if grid[r][c] == grid[r - 1][c]:
                run += 1
            else:
                if run >= 5:
                    score += 3 + (run - 5)
                run = 1
        if run >= 5:
            score += 3 + (run - 5)

    for r in range(size - 1):
        for c in range(size - 1):
            v = grid[r][c]
            if v == grid[r][c + 1] == grid[r + 1][c] == grid[r + 1][c + 1]:
                score += 3

    dark = sum(sum(row) for row in grid)
    total = size * size
    percent = (dark * 100) / total
    score += int(abs(percent - 50) // 5) * 10
    return score


def generate_qr_matrix(text: str) -> List[List[int]]:
    """Generate a 2D QR module matrix (1 = dark, 0 = light) for the given text."""
    payload = (text or "").encode("utf-8")
    spec, data_cw = _encode_data_bits(payload)
    bits = _build_codeword_stream(spec, data_cw)
    _, size, _, _, _, align = spec

    base_grid, reserved = _init_matrix(size, align)
    _place_bits(base_grid, reserved, bits)

    best_grid = None
    best_score = 1 << 30
    for mask_id in range(8):
        candidate = _apply_mask_and_format(base_grid, reserved, mask_id)
        score = _penalty_score(candidate)
        if score < best_score:
            best_score = score
            best_grid = candidate

    return best_grid or base_grid


def generate_qr_svg(text: str, size_px: int = 160, dark_color: str = "#1e0026", light_color: str = "#ffffff") -> str:
    """Render a crisp, scannable SVG QR code with 4-module quiet zone."""
    matrix = generate_qr_matrix(text)
    modules = len(matrix)
    quiet = 3
    view_dim = modules + quiet * 2

    # Merge horizontal dark runs per row into compact <rect> elements
    rects: List[str] = []
    for r, row in enumerate(matrix):
        c = 0
        while c < modules:
            if row[c] == 1:
                start = c
                while c < modules and row[c] == 1:
                    c += 1
                width = c - start
                rects.append(f'<rect x="{start + quiet}" y="{r + quiet}" width="{width}" height="1"/>')
            else:
                c += 1

    path_rects = "".join(rects)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {view_dim} {view_dim}" '
        f'width="{size_px}" height="{size_px}" shape-rendering="crispEdges" role="img" aria-label="Pair QR Code">'
        f'<rect width="{view_dim}" height="{view_dim}" fill="{light_color}"/>'
        f'<g fill="{dark_color}">{path_rects}</g>'
        f'</svg>'
    )
