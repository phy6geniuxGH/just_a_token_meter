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


def sd_lens(x: float, y: float, a: float, b: float) -> float:
    """Horizontal convex lens (vesica): intersection of two circles, half width a, half height b."""
    c = (a * a - b * b) / (2.0 * b)
    r = c + b
    return max(math.hypot(x, y - c) - r, math.hypot(x, y + c) - r)


def sd_punched_eye(x: float, y: float, a: float, b: float, hole: float) -> float:
    """Lens with a centred circular hole of radius `hole` cut out."""
    return max(sd_lens(x, y, a, b), -sd_circle(x, y, hole))


# Simple eye: lens 2a x 2b, pupil circle radius PUPIL_R, negative gap EYE_GAP around it
EYE_A, EYE_B, PUPIL_R, EYE_GAP = 50.0, 27.0, 13.0, 6.5


def sd_eyebrow(x: float, y: float, cy: float, radius: float, a_left: float, a_right: float,
               w_left: float, w_right: float) -> tuple[float, float]:
    """Tapered arc concentric with a circle centred at (0, cy) (y down).

    Returns (signed distance, u) where u runs 0 at the thin left end to 1 at the thick right end.
    Angles are math angles (CCW from +x, y up) with a_left > a_right.
    """
    ang = math.atan2(-(y - cy), x)
    u = (a_left - ang) / (a_left - a_right)
    if 0.0 <= u <= 1.0:
        hw = (w_left + (w_right - w_left) * u) / 2.0
        return abs(math.hypot(x, y - cy) - radius) - hw, u
    # Round cap on the thin left end, flat (radial) cut on the thick right end
    lx, ly = radius * math.cos(a_left), cy - radius * math.sin(a_left)
    d_left = math.hypot(x - lx, y - ly) - w_left / 2.0
    ca, sa = math.cos(a_right), -math.sin(a_right)
    r0, r1 = radius - w_right / 2.0, radius + w_right / 2.0
    d_right = sd_segment(x, y, r0 * ca, cy + r0 * sa, r1 * ca, cy + r1 * sa, 0.0)
    return (d_left, 0.0) if d_left < d_right else (d_right, 1.0)


def render_eye_brow(x: float, y: float, px: float) -> tuple[list[tuple[tuple[float, ...], float]], None]:
    """Final icon: round tile, simple punched eye, tapered gradient 'eyebrow' meter.

    The eyebrow is concentric with the lens' upper arc, thin and faint on the left, thick and
    opaque on the right (speed). Returns layers (colour, coverage) bottom to top.
    """
    layers: list[tuple[tuple[float, ...], float]] = []
    d_tile = sd_circle(x, y, 122)
    layers.append((_hex(TILE_EDGE), _aa(d_tile, px)))
    layers.append((_hex(BG_TILE), _aa(d_tile + 5, px)))
    k = 1.32  # design scale of the eye group
    ex, ey = x / k, y / k  # eye centred on the round tile
    gpx = px / k
    c = (EYE_A * EYE_A - EYE_B * EYE_B) / (2.0 * EYE_B)
    r_lens = c + EYE_B
    r_brow, a_l, a_r, w_l, w_r = r_lens + 30.0, math.radians(155), math.radians(28), 3.0, 17.0
    d_brow, u = sd_eyebrow(ex, ey, c, r_brow, a_l, a_r, w_l, w_r)
    col = _ramp(u, [SKY, GREEN, AMBER])
    a = 0.28 + 0.72 * u
    layers.append((col, _aa(d_brow, gpx) * a))
    # Meter hand: from just outside the eye (keeps the gap) towards the eyebrow at the icon load
    load = 0.62
    a_hand = a_l - load * (a_l - a_r)
    tip_r = r_brow - (w_l + (w_r - w_l) * load) / 2.0 - 3.0
    tx, ty = tip_r * math.cos(a_hand), c - tip_r * math.sin(a_hand)
    dist = math.hypot(tx, ty)
    dx, dy = tx / dist, ty / dist
    lo, hi = 0.0, dist
    for _ in range(24):
        mid = (lo + hi) / 2
        if sd_lens(mid * dx, mid * dy, EYE_A, EYE_B) < 0:
            lo = mid
        else:
            hi = mid
    s0 = hi + 4.0
    layers.append((_hex(WHITE), _aa(sd_segment(ex, ey, s0 * dx, s0 * dy, tx, ty, 3.8), gpx)))
    layers.append((_hex(SCLERA), _aa(sd_punched_eye(ex, ey, EYE_A, EYE_B, PUPIL_R + EYE_GAP), gpx)))
    layers.append((_hex(SKY), _aa(sd_circle(ex, ey, PUPIL_R), gpx)))
    return layers, None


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

            if variant == "F":
                for c_layer, cov in render_eye_brow(x, y, px)[0]:
                    over(c_layer, cov)
                row.append((col[0], col[1], col[2], alpha))
                continue
            if variant == "E":
                # Eye only: the simple punched eye centred on the tile
                d_tile = sd_round_rect(x, y, 120, 120, 52)
                over(_hex(TILE_EDGE), _aa(d_tile, px))
                over(_hex(BG_TILE), _aa(d_tile + 5, px))
                ex, ey, k = x, y, 1.9
                over(_hex(SCLERA), _aa(sd_punched_eye(ex / k, ey / k, EYE_A, EYE_B, PUPIL_R + EYE_GAP) * k, px))
                over(_hex(SKY), _aa(sd_circle(ex / k, ey / k, PUPIL_R) * k, px))
                row.append((col[0], col[1], col[2], alpha))
                continue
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

            # Needle (variant A starts it just outside the eye so the gap stays empty)
            nx, ny = 70 * math.cos(a_needle), -70 * math.sin(a_needle)
            n0 = 0.0
            if variant == "A":
                ca, sa = math.cos(a_needle), math.sin(a_needle)
                # distance from the centre to the lens edge along the needle, plus a small gap
                lo, hi = 0.0, EYE_A
                for _ in range(24):
                    mid = (lo + hi) / 2
                    if sd_lens(mid * ca, -mid * sa, EYE_A, EYE_B) < 0:
                        lo = mid
                    else:
                        hi = mid
                n0 = hi + EYE_GAP
            over(_hex(WHITE), _aa(sd_segment(x, dy, n0 * math.cos(a_needle), -n0 * math.sin(a_needle), nx, ny, 6.5), px))

            if variant == "A":
                # Simple eye as the needle hub: horizontal convex lens with the pupil punched out,
                # leaving a ring of negative space between the pupil and the lens.
                over(_hex(SCLERA), _aa(sd_punched_eye(x, dy, EYE_A, EYE_B, PUPIL_R + EYE_GAP), px))
                over(_hex(SKY), _aa(sd_circle(x, dy, PUPIL_R), px))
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
DEFAULT_VARIANT = "F"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--variant", default=DEFAULT_VARIANT, choices=("A", "B", "C", "E", "F"))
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
