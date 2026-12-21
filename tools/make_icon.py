"""Generates the Token Meter app icon (PNG + multi-size ICO) with the standard library only.

Shapes are drawn as signed distance fields with 1px anti-aliasing, so the output is
reproducible on any machine without Pillow. Usage:

    python tools/make_icon.py                 # writes assets/token_meter.png and .ico (variant A)
    python tools/make_icon.py --variant B --out /tmp/draft_b.png --size 512
"""

from __future__ import annotations

import argparse
import math
import struct
import zlib
from pathlib import Path

RGBA = tuple[float, float, float, float]

BG_TILE = (0x0F, 0x15, 0x20)
TILE_EDGE = (0x26, 0x3A, 0x55)
TRACK = (0x26, 0x30, 0x42)
SKY = (0x38, 0xBD, 0xF8)
GREEN = (0x4A, 0xDE, 0x80)
AMBER = (0xF5, 0x9E, 0x0B)
RED = (0xEF, 0x44, 0x44)
WHITE = (0xF1, 0xF5, 0xF9)
SCLERA = (0xE2, 0xE8, 0xF0)
PUPIL = (0x0B, 0x10, 0x18)


def _hex(c: tuple[int, int, int]) -> tuple[float, float, float]:
    return (c[0] / 255.0, c[1] / 255.0, c[2] / 255.0)


def _lerp(a: tuple[float, ...], b: tuple[float, ...], t: float) -> tuple[float, ...]:
    return tuple(x + (y - x) * t for x, y in zip(a, b))


def _ramp(t: float, stops: list[tuple[int, int, int]]) -> tuple[float, float, float]:
    t = max(0.0, min(1.0, t))
    seg = t * (len(stops) - 1)
    i = min(int(seg), len(stops) - 2)
    return _lerp(_hex(stops[i]), _hex(stops[i + 1]), seg - i)  # type: ignore[return-value]


def _aa(d: float, px: float) -> float:
    """Coverage from signed distance (negative inside), 1px smooth edge."""
    return max(0.0, min(1.0, 0.5 - d / px))


def sd_round_rect(x: float, y: float, hw: float, hh: float, r: float) -> float:
    qx, qy = abs(x) - hw + r, abs(y) - hh + r
    return math.hypot(max(qx, 0.0), max(qy, 0.0)) + min(max(qx, qy), 0.0) - r


def sd_circle(x: float, y: float, r: float) -> float:
    return math.hypot(x, y) - r


def sd_ellipse(x: float, y: float, a: float, b: float) -> float:
    # Good-enough ellipse distance for icon edges (scaled circle, corrected by gradient length)
    k0 = math.hypot(x / a, y / b)
    k1 = math.hypot(x / (a * a), y / (b * b))
    return k0 * (k0 - 1.0) / k1 if k1 > 1e-9 else -min(a, b)


def sd_segment(x: float, y: float, ax: float, ay: float, bx: float, by: float, r: float) -> float:
    px, py, dx, dy = x - ax, y - ay, bx - ax, by - ay
    h = max(0.0, min(1.0, (px * dx + py * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - dx * h, py - dy * h) - r


def sd_arc(x: float, y: float, r: float, half_w: float, a0: float, a1: float) -> float:
    """Arc band of radius r and half width, between math angles a0..a1 (radians, CCW, y up), round caps."""
    ang = math.atan2(-y, x)
    if ang < 0:
        ang += 2 * math.pi
    lo, hi = a0 % (2 * math.pi), a1 % (2 * math.pi)
    inside = (lo <= ang <= hi) if lo <= hi else (ang >= lo or ang <= hi)
    if inside:
        return abs(math.hypot(x, y) - r) - half_w
    ends = [(r * math.cos(a), -r * math.sin(a)) for a in (a0, a1)]
    return min(math.hypot(x - ex, y - ey) for ex, ey in ends) - half_w


def render(variant: str, size: int) -> list[list[RGBA]]:
    s = size / 256.0  # design grid is 256 x 256, origin at centre
    px = 1.0 / s  # one output pixel in design units
    rows: list[list[RGBA]] = []
    load = 0.62  # needle position used for the icon
    for j in range(size):
        y = (j + 0.5) / s - 128.0
        row: list[RGBA] = []
        for i in range(size):
            x = (i + 0.5) / s - 128.0
            col = (0.0, 0.0, 0.0)
            alpha = 0.0

            def over(c: tuple[float, ...], cov: float) -> None:
                nonlocal col, alpha
                if cov <= 0.0:
                    return
                out_a = cov + alpha * (1.0 - cov)
                if out_a <= 0.0:
                    return
                col = tuple(
                    (cc * cov + oc * alpha * (1.0 - cov)) / out_a for cc, oc in zip(c, col)
                )  # type: ignore[assignment]
                alpha = out_a

            if variant in ("A", "B"):
                # Rounded-square tile with a thin edge
                d_tile = sd_round_rect(x, y, 120, 120, 52)
                over(_hex(TILE_EDGE), _aa(d_tile, px))
                over(_hex(BG_TILE), _aa(d_tile + 5, px))
            else:
                d_tile = sd_circle(x, y, 122)
                over(_hex(TILE_EDGE), _aa(d_tile, px))
                over(_hex(BG_TILE), _aa(d_tile + 5, px))

            cy = 26.0 if variant != "C" else 18.0  # dial centre (y down)
            dy = y - cy
            r_dial = 84.0
            # Track (full semicircle) then coloured active arc (left -> needle)
            over(_hex(TRACK), _aa(sd_arc(x, dy, r_dial, 13, 0.0, math.pi), px))
            ang = math.atan2(-dy, x)
            if ang < 0:  # below the dial centre: round caps keep the colour of their end
                ang = math.pi if x < 0 else 0.0
            t = 1.0 - ang / math.pi
            stops = [SKY, GREEN, AMBER] if variant != "C" else [GREEN, AMBER, RED]
            a_needle = math.pi * (1.0 - load)
            over(_ramp(t / max(load, 1e-6), stops), _aa(sd_arc(x, dy, r_dial, 13, a_needle, math.pi), px))
            if variant == "C":
                # Tick marks at 20% / 50% like the bars
                for f in (0.2, 0.5, 0.8):
                    a = math.pi * (1.0 - f)
                    over(_hex(BG_TILE), _aa(sd_segment(x, dy, 70 * math.cos(a), -70 * math.sin(a), 98 * math.cos(a), -98 * math.sin(a), 2.2), px))

            # Needle
            nx, ny = 70 * math.cos(a_needle), -70 * math.sin(a_needle)
            over(_hex(WHITE), _aa(sd_segment(x, dy, 0, 0, nx, ny, 6.5), px))

            if variant == "A":
                # Eye as the needle hub
                d_eye = sd_ellipse(x, dy, 40, 27)
                over(_hex(PUPIL), _aa(d_eye - 5, px))
                over(_hex(SCLERA), _aa(d_eye, px))
                over(_hex(SKY), _aa(sd_circle(x - 4, dy, 17), px))
                over(_hex(PUPIL), _aa(sd_circle(x - 4, dy, 8.5), px))
                over(_hex(WHITE), _aa(sd_circle(x + 1, dy + 7, 4.5), px))
            elif variant == "B":
                # Plain hub + eye below the dial ("T-O-KEN" wordmark eye)
                over(_hex(SKY), _aa(sd_circle(x, dy, 14), px))
                d_eye = sd_ellipse(x, y - 78, 46, 22)
                over(_hex(SCLERA), _aa(d_eye, px))
                over(_hex(SKY), _aa(sd_circle(x - 6, y - 78, 15), px))
                over(_hex(PUPIL), _aa(sd_circle(x - 6, y - 78, 7.5), px))
                over(_hex(WHITE), _aa(sd_circle(x - 1, y - 84, 3.8), px))
            else:
                # Pupil hub: the needle grows out of a small eye
                over(_hex(SCLERA), _aa(sd_circle(x, dy, 22), px))
                over(_hex(GREEN), _aa(sd_circle(x - 3, dy, 13), px))
                over(_hex(PUPIL), _aa(sd_circle(x - 3, dy, 6.5), px))
            row.append((col[0], col[1], col[2], alpha))
        rows.append(row)
    return rows


def encode_png(rows: list[list[RGBA]]) -> bytes:
    h, w = len(rows), len(rows[0])
    raw = bytearray()
    for row in rows:
        raw.append(0)
        for r, g, b, a in row:
            raw += bytes((round(r * 255), round(g * 255), round(b * 255), round(a * 255)))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b"")


def encode_ico(pngs: dict[int, bytes]) -> bytes:
    """ICO container with PNG-compressed entries (supported since Windows Vista)."""
    sizes = sorted(pngs)
    header = struct.pack("<HHH", 0, 1, len(sizes))
    offset = 6 + 16 * len(sizes)
    entries, blobs = b"", b""
    for sz in sizes:
        data = pngs[sz]
        dim = 0 if sz >= 256 else sz
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
        blobs += data
    return header + entries + blobs


ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)
DEFAULT_VARIANT = "A"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--variant", default=DEFAULT_VARIANT, choices=("A", "B", "C"))
    ap.add_argument("--size", type=int, default=256)
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    if args.out:
        Path(args.out).write_bytes(encode_png(render(args.variant, args.size)))
        return
    assets = Path(__file__).resolve().parent.parent / "assets"
    assets.mkdir(exist_ok=True)
    pngs = {sz: encode_png(render(args.variant, sz)) for sz in ICO_SIZES}
    (assets / "token_meter.png").write_bytes(pngs[256])
    (assets / "token_meter.ico").write_bytes(encode_ico(pngs))
    print(f"wrote {assets / 'token_meter.png'} and {assets / 'token_meter.ico'}")


if __name__ == "__main__":
    main()
