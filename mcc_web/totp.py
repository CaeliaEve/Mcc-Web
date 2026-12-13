"""Pure-stdlib RFC 6238 TOTP 2FA, recovery codes, and ISO 18004 QR SVG encoder (V1-V8 ECC-L)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import struct
import time
from typing import Iterable, Optional
from urllib.parse import quote

_BASE32_STRIP_RE = re.compile(r"[\s\-]+")
_RECOVERY_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"


def generate_totp_secret(nbytes: int = 20) -> str:
    """Generate a 160-bit Base32 TOTP secret without padding."""
    if nbytes < 10:
        raise ValueError("TOTP secret must be at least 10 bytes")
    return base64.b32encode(secrets.token_bytes(nbytes)).decode("ascii").rstrip("=")


def _decode_base32_secret(secret: str) -> bytes:
    cleaned = _BASE32_STRIP_RE.sub("", str(secret or "")).upper()
    if not cleaned:
        raise ValueError("TOTP secret is empty")
    pad = (-len(cleaned)) % 8
    try:
        return base64.b32decode(cleaned + ("=" * pad), casefold=True)
    except Exception as exc:
        raise ValueError("Invalid Base32 TOTP secret") from exc


def totp_code(
    secret: str,
    *,
    for_time: Optional[float] = None,
    step: int = 30,
    digits: int = 6,
) -> str:
    """Compute an RFC 6238 TOTP code (HMAC-SHA1)."""
    if step <= 0:
        raise ValueError("TOTP step must be positive")
    if not 6 <= digits <= 8:
        raise ValueError("TOTP digits must be 6..8")
    key = _decode_base32_secret(secret)
    ts = time.time() if for_time is None else float(for_time)
    counter = int(ts // step)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % (10**digits)
    return f"{code_int:0{digits}d}"


def verify_totp(
    secret: str,
    code: str,
    *,
    for_time: Optional[float] = None,
    step: int = 30,
    digits: int = 6,
    skew: int = 1,
    last_verified_step: Optional[int] = None,
) -> tuple[bool, Optional[int]]:
    """Verify a TOTP code with +/-skew steps and strict anti-replay enforcement."""
    if not isinstance(code, str):
        return False, None
    cleaned = _BASE32_STRIP_RE.sub("", code)
    if not cleaned.isdigit() or len(cleaned) != digits:
        return False, None
    try:
        key = _decode_base32_secret(secret)
    except ValueError:
        return False, None
    ts = time.time() if for_time is None else float(for_time)
    base_counter = int(ts // step)
    for delta in range(-max(0, skew), max(0, skew) + 1):
        counter = base_counter + delta
        if counter < 0:
            continue
        if last_verified_step is not None and counter <= last_verified_step:
            continue
        msg = struct.pack(">Q", counter)
        digest = hmac.new(key, msg, hashlib.sha1).digest()
        offset = digest[-1] & 0x0F
        expected = f"{(struct.unpack('>I', digest[offset : offset + 4])[0] & 0x7FFFFFFF) % (10**digits):0{digits}d}"
        if hmac.compare_digest(cleaned, expected):
            return True, counter
    return False, None


def build_otpauth_uri(
    secret: str,
    account: str,
    *,
    issuer: str = "MCC-web",
    step: int = 30,
    digits: int = 6,
) -> str:
    clean_secret = _BASE32_STRIP_RE.sub("", secret).upper().rstrip("=")
    label = f"{quote(issuer, safe='')}:{quote(account or 'admin', safe='')}"
    return (
        f"otpauth://totp/{label}?secret={quote(clean_secret, safe='')}"
        f"&issuer={quote(issuer, safe='')}&algorithm=SHA1&digits={digits}&period={step}"
    )


def normalize_recovery_code(raw: str) -> str:
    return _BASE32_STRIP_RE.sub("", str(raw or "")).upper()


def generate_recovery_codes(count: int = 8) -> list[str]:
    """Generate human-readable one-time recovery codes (XXXX-XXXX)."""
    codes: list[str] = []
    for _ in range(count):
        left = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(4))
        right = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(4))
        codes.append(f"{left}-{right}")
    return codes


# ---------------------------------------------------------------------------
# Pure-Python ISO/IEC 18004 QR Code Encoder (Versions 1..8, ECC Level L, Byte)
# ---------------------------------------------------------------------------

# Per-version parameters for ECC Level L:
# version: (total_data_cw, ec_cw_per_block, num_blocks, alignment_centers)
_QR_V_PARAMS: dict[int, tuple[int, int, int, tuple[int, ...]]] = {
    1: (19, 7, 1, ()),
    2: (34, 10, 1, (6, 18)),
    3: (55, 15, 1, (6, 22)),
    4: (80, 20, 1, (6, 26)),
    5: (108, 26, 1, (6, 30)),
    6: (136, 18, 2, (6, 34)),
    7: (156, 20, 2, (6, 22, 38)),
    8: (194, 24, 2, (6, 24, 42)),
}

# Precomputed GF(256) log/exp tables with primitive polynomial 0x11D.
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
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        root = _GF_EXP[i]
        nxt = [0] * (len(poly) + 1)
        for j, coef in enumerate(poly):
            nxt[j] ^= coef
            nxt[j + 1] ^= _gf_mul(coef, root)
        poly = nxt
    return poly


def _rs_remainder(data: Iterable[int], ec_len: int) -> list[int]:
    gen = _rs_generator(ec_len)
    rem = [0] * ec_len
    for byte in data:
        factor = byte ^ rem[0]
        rem = rem[1:] + [0]
        if factor != 0:
            for j in range(ec_len):
                rem[j] ^= _gf_mul(gen[j + 1], factor)
    return rem


def _format_bits_ecc_l(mask: int) -> int:
    # ECC Level L indicator = 01 (bits 4..3), mask = 3 bits (2..0)
    data = (0b01 << 3) | (mask & 0x07)
    rem = data << 10
    for shift in range(4, -1, -1):
        if rem & (1 << (shift + 10)):
            rem ^= 0x537 << shift
    return ((data << 10) | rem) ^ 0x5412


def _version_bits(version: int) -> int:
    rem = version << 12
    for shift in range(5, -1, -1):
        if rem & (1 << (shift + 12)):
            rem ^= 0x1F25 << shift
    return (version << 12) | rem


def _select_qr_version(payload_len: int) -> int:
    for version in range(1, 9):
        total_data_cw = _QR_V_PARAMS[version][0]
        # Byte mode overhead: 4-bit mode + 8-bit length (V1..V9) = 12 bits -> max bytes = total_data_cw - 2
        if payload_len <= total_data_cw - 2:
            return version
    raise ValueError(f"QR payload too long ({payload_len} bytes; max 192 bytes for V8-L)")


def _encode_qr_codewords(payload: bytes, version: int) -> list[int]:
    total_data_cw, ec_cw_per_block, num_blocks, _ = _QR_V_PARAMS[version]
    bits: list[int] = []

    def push(val: int, width: int) -> None:
        for shift in range(width - 1, -1, -1):
            bits.append((val >> shift) & 1)

    push(0b0100, 4)  # Byte mode
    push(len(payload), 8)  # Character count (8 bits for V1..V9)
    for b in payload:
        push(b, 8)

    cap_bits = total_data_cw * 8
    term_len = min(4, cap_bits - len(bits))
    push(0, term_len)
    if len(bits) % 8:
        push(0, 8 - (len(bits) % 8))

    data_cw: list[int] = []
    for idx in range(0, len(bits), 8):
        val = 0
        for b in bits[idx : idx + 8]:
            val = (val << 1) | b
        data_cw.append(val)

    pad_bytes = (0xEC, 0x11)
    pad_idx = 0
    while len(data_cw) < total_data_cw:
        data_cw.append(pad_bytes[pad_idx & 1])
        pad_idx += 1

    # Split into RS blocks (all V1..V8 Level-L have equal-sized blocks!)
    block_size = total_data_cw // num_blocks
    data_blocks = [data_cw[i * block_size : (i + 1) * block_size] for i in range(num_blocks)]
    ec_blocks = [_rs_remainder(blk, ec_cw_per_block) for blk in data_blocks]

    final: list[int] = []
    for i in range(block_size):
        for blk in data_blocks:
            final.append(blk[i])
    for i in range(ec_cw_per_block):
        for ec in ec_blocks:
            final.append(ec[i])
    return final


def _mask_condition(mask: int, r: int, c: int) -> bool:
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask == 5:
        return ((r * c) % 2 + (r * c) % 3) == 0
    if mask == 6:
        return (((r * c) % 2 + (r * c) % 3) % 2) == 0
    return (((r + c) % 2 + (r * c) % 3) % 2) == 0


def _penalty_score(grid: list[list[int]]) -> int:
    size = len(grid)
    score = 0
    # Rule 1: 5+ consecutive same-color modules
    for r in range(size):
        run_c = grid[r][0]
        run_len = 1
        for c in range(1, size):
            if grid[r][c] == run_c:
                run_len += 1
            else:
                if run_len >= 5:
                    score += 3 + (run_len - 5)
                run_c = grid[r][c]
                run_len = 1
        if run_len >= 5:
            score += 3 + (run_len - 5)
    for c in range(size):
        run_c = grid[0][c]
        run_len = 1
        for r in range(1, size):
            if grid[r][c] == run_c:
                run_len += 1
            else:
                if run_len >= 5:
                    score += 3 + (run_len - 5)
                run_c = grid[r][c]
                run_len = 1
        if run_len >= 5:
            score += 3 + (run_len - 5)
    # Rule 2: 2x2 blocks
    for r in range(size - 1):
        row0 = grid[r]
        row1 = grid[r + 1]
        for c in range(size - 1):
            v = row0[c]
            if v == row0[c + 1] == row1[c] == row1[c + 1]:
                score += 3
    # Rule 3: finder-like patterns
    pat1 = (1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0)
    pat2 = (0, 0, 0, 0, 1, 0, 1, 1, 1, 0, 1)
    for r in range(size):
        row = tuple(grid[r])
        for c in range(size - 10):
            seg = row[c : c + 11]
            if seg == pat1 or seg == pat2:
                score += 40
    for c in range(size):
        col = tuple(grid[r][c] for r in range(size))
        for r in range(size - 10):
            seg = col[r : r + 11]
            if seg == pat1 or seg == pat2:
                score += 40
    # Rule 4: dark ratio balance
    dark = sum(sum(row) for row in grid)
    total = size * size
    k = abs(dark * 20 - total * 10) // total
    score += k * 10
    return score


def encode_qr_matrix(text: str) -> list[list[int]]:
    """Encode UTF-8 text into a QR matrix (0=light, 1=dark), auto-sizing V1..V8 ECC-L."""
    payload = text.encode("utf-8")
    version = _select_qr_version(len(payload))
    size = 17 + 4 * version
    codewords = _encode_qr_codewords(payload, version)
    _, _, _, align_centers = _QR_V_PARAMS[version]

    base = [[0] * size for _ in range(size)]
    func = [[False] * size for _ in range(size)]

    def set_func(r: int, c: int, val: int) -> None:
        if 0 <= r < size and 0 <= c < size:
            base[r][c] = val
            func[r][c] = True

    # Finder patterns + separators
    for fr, fc in ((0, 0), (0, size - 7), (size - 7, 0)):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = fr + dr, fc + dc
                if not (0 <= r < size and 0 <= c < size):
                    continue
                if dr in (-1, 7) or dc in (-1, 7):
                    set_func(r, c, 0)
                else:
                    border = dr in (0, 6) or dc in (0, 6)
                    center = 2 <= dr <= 4 and 2 <= dc <= 4
                    set_func(r, c, 1 if (border or center) else 0)

    # Alignment patterns
    for ar in align_centers:
        for ac in align_centers:
            if func[ar][ac]:
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    val = 1 if (max(abs(dr), abs(dc)) != 1) else 0
                    set_func(ar + dr, ac + dc, val)

    # Timing patterns
    for i in range(8, size - 8):
        if not func[6][i]:
            set_func(6, i, 1 - (i % 2))
        if not func[i][6]:
            set_func(i, 6, 1 - (i % 2))

    # Reserve format info areas & dark module
    for i in range(9):
        if i != 6:
            set_func(8, i, 0)
            set_func(i, 8, 0)
    for i in range(8):
        set_func(8, size - 1 - i, 0)
        set_func(size - 1 - i, 8, 0)
    set_func(size - 8, 8, 1)

    # Version info (V7+)
    if version >= 7:
        vbits = _version_bits(version)
        for i in range(18):
            bit = (vbits >> i) & 1
            r = i // 3
            c = size - 11 + (i % 3)
            set_func(r, c, bit)
            set_func(c, r, bit)

    # Place data bits in upward/downward 2-column zigzag
    bit_stream: list[int] = []
    for cw in codewords:
        for shift in range(7, -1, -1):
            bit_stream.append((cw >> shift) & 1)

    bit_idx = 0
    upward = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not func[r][c]:
                    base[r][c] = bit_stream[bit_idx] if bit_idx < len(bit_stream) else 0
                    bit_idx += 1
        upward = not upward
        col -= 2

    def apply_mask(mask: int) -> list[list[int]]:
        grid = [row[:] for row in base]
        for r in range(size):
            for c in range(size):
                if not func[r][c] and _mask_condition(mask, r, c):
                    grid[r][c] ^= 1
        fbits = _format_bits_ecc_l(mask)
        # Format copy 1 (top-left)
        tl_coords = [
            (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
            (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
        ]
        # Format copy 2 (bottom-left + top-right)
        br_coords = [
            (size - 1, 8), (size - 2, 8), (size - 3, 8), (size - 4, 8),
            (size - 5, 8), (size - 6, 8), (size - 7, 8),
            (8, size - 8), (8, size - 7), (8, size - 6), (8, size - 5),
            (8, size - 4), (8, size - 3), (8, size - 2), (8, size - 1),
        ]
        for i in range(15):
            bit = (fbits >> (14 - i)) & 1
            r1, c1 = tl_coords[i]
            r2, c2 = br_coords[i]
            grid[r1][c1] = bit
            grid[r2][c2] = bit
        return grid

    best_grid: Optional[list[list[int]]] = None
    best_score = 10**9
    for mask in range(8):
        candidate = apply_mask(mask)
        score = _penalty_score(candidate)
        if score < best_score:
            best_score = score
            best_grid = candidate
    assert best_grid is not None
    return best_grid


def render_qr_svg(text: str, *, module_size: int = 5, quiet_zone: int = 4) -> str:
    """Render a crisp pixel-sharp inline SVG QR code with zero external dependencies."""
    matrix = encode_qr_matrix(text)
    n = len(matrix)
    dim = (n + 2 * quiet_zone) * module_size
    rects: list[str] = []
    for r, row in enumerate(matrix):
        c = 0
        while c < n:
            if row[c]:
                start = c
                while c < n and row[c]:
                    c += 1
                x = (quiet_zone + start) * module_size
                y = (quiet_zone + r) * module_size
                w = (c - start) * module_size
                rects.append(f"M{x},{y}h{w}v{module_size}h-{w}z")
            else:
                c += 1
    path_d = "".join(rects)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {dim} {dim}" '
        f'width="{dim}" height="{dim}" role="img" aria-label="2FA QR Code" '
        f'shape-rendering="crispEdges">'
        f'<rect width="{dim}" height="{dim}" fill="#ffffff"/>'
        f'<path d="{path_d}" fill="#000000"/>'
        f"</svg>"
    )
