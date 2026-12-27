"""Render unraid/arrjanitor.png (256x256) from the same shapes as arrjanitor.svg. Stdlib only.

python3 unraid/make_icon.py
"""

import math
import struct
import zlib
from pathlib import Path

SIZE, SS = 256, 4  # output size, supersampling per axis
BG, HANDLE, HEAD, BAND = (0x1F, 0x29, 0x37), (0xE5, 0xE7, 0xEB), (0x35, 0xC5, 0xF4), (0x0E, 0x74, 0x90)
ANG = math.radians(-25)  # inverse of the SVG rotate(25 128 128)


def in_rrect(x, y, x0, y0, w, h, r):
    cx, cy = min(max(x, x0 + r), x0 + w - r), min(max(y, y0 + r), y0 + h - r)
    return x0 <= x <= x0 + w and y0 <= y <= y0 + h and (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def in_head(x, y):  # trapezoid (70,150)-(150,150)-(172,224)-(48,224)
    if not 150 <= y <= 224:
        return False
    t = (y - 150) / 74
    return 70 - 22 * t <= x <= 150 + 22 * t


def color(x, y):
    if not in_rrect(x, y, 0, 0, 256, 256, 48):
        return None
    dx, dy = x - 128, y - 128
    rx = 128 + dx * math.cos(ANG) - dy * math.sin(ANG)
    ry = 128 + dx * math.sin(ANG) + dy * math.cos(ANG)
    if in_rrect(rx, ry, 66, 142, 88, 14, 4):
        return BAND
    if in_head(rx, ry):
        return HEAD
    if in_rrect(rx, ry, 122, 28, 12, 120, 6):
        return HANDLE
    return BG


def render() -> bytes:
    rows = bytearray()
    for py in range(SIZE):
        rows.append(0)
        for px in range(SIZE):
            acc, n = [0, 0, 0], 0
            for sy in range(SS):
                for sx in range(SS):
                    c = color(px + (sx + 0.5) / SS, py + (sy + 0.5) / SS)
                    if c:
                        n += 1
                        acc = [a + b for a, b in zip(acc, c, strict=True)]
            if n:
                rows += bytes(round(a / n) for a in acc) + bytes([round(255 * n / SS**2)])
            else:
                rows += b"\0\0\0\0"

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    ihdr = struct.pack(">IIBBBBB", SIZE, SIZE, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(rows), 9))
        + chunk(b"IEND", b"")
    )


if __name__ == "__main__":
    out = Path(__file__).with_name("arrjanitor.png")
    out.write_bytes(render())
    print(out)
