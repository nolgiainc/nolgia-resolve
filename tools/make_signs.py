#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""Draws the state signs of the NOLGIA window (NOL-2876) as 64 x 64 PNG pictures in nolgia_resolve/signs/.

Standard library only: each shape is drawn on a 256 x 256 grid, 16 samples are averaged into each pixel, and the
PNG is written with zlib and struct. The plugin ships the pictures (build.py puts them in the download) and shows
them at 13 px, because signs typed as text draw at the wrong size or as color emoji in DaVinci Resolve 21.1.1
(NOL-2876 stage 1, probe 1).

One shape and one color for each state, the same in the Resolve, Premiere and Final Cut plugins:

    working-0..3   a ring with one half filled, white #E6E6E6, a quarter turn apart (the window swaps them to turn)
    waiting        a diamond, amber #F2C14E (Waiting for you)
    finished       a check in a filled circle, green #7BD88F
    failed         a cross in a filled circle, red #FF7B72
    stopped        a square, gray #B4B4B4 (Stopped, Denied, Not answered in time, Answered)
    connected      two arrows, neutral gray (connection is not a state)
    paused         two bars, neutral gray
    settings-closed, settings-open   a small chevron for the Settings button (down, up)

    python3 tools/make_signs.py            # writes the pictures
    python3 tools/make_signs.py --check    # exits 1 when a shipped picture differs from what this draws
"""

import argparse
import math
import os
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(os.path.dirname(HERE), "nolgia_resolve", "signs")
GRID = 256   # the drawing grid
SIZE = 64    # the picture
SUB = GRID // SIZE

WHITE = "#E6E6E6"
AMBER = "#F2C14E"
GREEN = "#7BD88F"
RED = "#FF7B72"
GRAY = "#B4B4B4"
NEUTRAL = "#ABABAB"
DIM = "#7A7A80"        # Connecting: the arrows, dim
CHEVRON = "#C8C8C8"
DARK = "#14161C"   # the check and the cross on their filled circles


def rgb(color):
    color = color.lstrip("#")
    return tuple(int(color[i:i + 2], 16) for i in (0, 2, 4))


# ------------------------------------------------------------------ shapes: f(x, y) -> True inside, on the grid


def disc(cx, cy, r):
    return lambda x, y: (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def ring(cx, cy, outer, inner):
    return lambda x, y: inner * inner <= (x - cx) ** 2 + (y - cy) ** 2 <= outer * outer


def half_disc(cx, cy, r, start):
    """The half of a disc from angle `start` (degrees, clockwise from three o'clock, y down) for 180 degrees."""
    a = math.radians(start + 90.0)  # the middle of the half
    ux, uy = math.cos(a), math.sin(a)
    inside = disc(cx, cy, r)
    return lambda x, y: inside(x, y) and (x - cx) * ux + (y - cy) * uy >= 0


def stroke(points, width):
    """A line through the points, `width` thick, with round ends and joints."""
    half = width / 2.0
    segments = list(zip(points, points[1:]))

    def inside(x, y):
        for (ax, ay), (bx, by) in segments:
            dx, dy = bx - ax, by - ay
            t = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / float(dx * dx + dy * dy)))
            px, py = ax + t * dx - x, ay + t * dy - y
            if px * px + py * py <= half * half:
                return True
        return False
    return inside


def polygon(points):
    """Even-odd fill."""
    def inside(x, y):
        hit = False
        n = len(points)
        for i in range(n):
            (ax, ay), (bx, by) = points[i], points[(i + 1) % n]
            if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / float(by - ay):
                hit = not hit
        return hit
    return inside


def rounded_rect(x0, y0, x1, y1, r):
    def inside(x, y):
        if not (x0 <= x <= x1 and y0 <= y <= y1):
            return False
        cx = min(max(x, x0 + r), x1 - r)
        cy = min(max(y, y0 + r), y1 - r)
        return (x - cx) ** 2 + (y - cy) ** 2 <= r * r
    return inside


def union(*shapes):
    return lambda x, y: any(s(x, y) for s in shapes)


# ------------------------------------------------------------------ the signs: layers, bottom first


def signs():
    """{name: [(shape, color), ...]}, the layers of each picture, bottom first."""
    c = GRID / 2.0
    out = {}
    for k, start in enumerate((90, 180, 270, 0)):  # left half filled, then top, right, bottom: clockwise
        out["working-%d" % k] = [(union(ring(c, c, 100, 78), half_disc(c, c, 100, start)), WHITE)]
    out["waiting"] = [(polygon([(c, 20), (GRID - 20, c), (c, GRID - 20), (20, c)]), AMBER)]
    out["finished"] = [(disc(c, c, 112), GREEN), (stroke([(72, 132), (112, 172), (186, 92)], 26), DARK)]
    out["failed"] = [(disc(c, c, 112), RED),
                     (union(stroke([(86, 86), (170, 170)], 26), stroke([(170, 86), (86, 170)], 26)), DARK)]
    out["stopped"] = [(rounded_rect(44, 44, GRID - 44, GRID - 44, 18), GRAY)]
    # A question the person answered: settled by them, so gray, a check with no circle.
    out["answered"] = [(stroke([(56, 136), (106, 186), (200, 82)], 30), GRAY)]
    arrows = union(stroke([(40, 96), (200, 96)], 20), polygon([(216, 96), (170, 56), (170, 136)]),
                   stroke([(56, 164), (216, 164)], 20), polygon([(40, 164), (86, 124), (86, 204)]))
    out["connected"] = [(arrows, NEUTRAL)]
    out["connecting"] = [(arrows, DIM)]  # the arrows, dim: not connected yet
    out["paused"] = [(union(rounded_rect(70, 48, 112, 208, 8), rounded_rect(144, 48, 186, 208, 8)), NEUTRAL)]
    out["settings-closed"] = [(stroke([(64, 100), (128, 164), (192, 100)], 28), CHEVRON)]
    out["settings-open"] = [(stroke([(64, 156), (128, 92), (192, 156)], 28), CHEVRON)]
    return out


def draw(layers):
    """RGBA bytes (SIZE x SIZE, straight alpha): each pixel the mean of SUB x SUB samples, each sample the color of
    the topmost layer that covers it."""
    colors = [rgb(color) for _shape, color in layers]
    out = bytearray()
    step = GRID / float(SIZE * SUB)
    for py in range(SIZE):
        for px in range(SIZE):
            r = g = b = a = 0
            for sy in range(SUB):
                y = (py * SUB + sy + 0.5) * step
                for sx in range(SUB):
                    x = (px * SUB + sx + 0.5) * step
                    for i in range(len(layers) - 1, -1, -1):
                        if layers[i][0](x, y):
                            cr, cg, cb = colors[i]
                            r += cr
                            g += cg
                            b += cb
                            a += 1
                            break
            n = SUB * SUB
            if a:
                out += bytes((int(round(r / float(a))), int(round(g / float(a))), int(round(b / float(a))),
                              int(round(255.0 * a / n))))
            else:
                out += b"\x00\x00\x00\x00"
    return bytes(out)


def png(width, height, rgba):
    """A PNG file (8-bit RGBA, no filter) from straight-alpha RGBA bytes."""
    rows = b"".join(b"\x00" + rgba[y * width * 4:(y + 1) * width * 4] for y in range(height))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))


def read_png(data):
    """(width, height, RGBA bytes) of a PNG this script wrote (8-bit RGBA, no filter): for --check and the tests."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG"
    pos, idat, size = 8, b"", None
    while pos < len(data):
        length, = struct.unpack(">I", data[pos:pos + 4])
        kind, body = data[pos + 4:pos + 8], data[pos + 8:pos + 8 + length]
        if kind == b"IHDR":
            width, height, depth, color = struct.unpack(">IIBB", body[:10])
            assert (depth, color) == (8, 6), "not 8-bit RGBA"
            size = (width, height)
        elif kind == b"IDAT":
            idat += body
        pos += 12 + length
    width, height = size
    raw = zlib.decompress(idat)
    stride = width * 4 + 1
    assert all(raw[y * stride] == 0 for y in range(height)), "a filtered row"
    return width, height, b"".join(raw[y * stride + 1:(y + 1) * stride] for y in range(height))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="compare with the shipped pictures, write nothing")
    parser.add_argument("--out", default=OUT)
    opts = parser.parse_args()
    differ = []
    for name, layers in sorted(signs().items()):
        pixels = draw(layers)
        path = os.path.join(opts.out, name + ".png")
        if opts.check:
            try:
                with open(path, "rb") as handle:
                    shipped = read_png(handle.read())
            except (OSError, AssertionError):
                shipped = None
            if shipped != (SIZE, SIZE, pixels):
                differ.append(name)
            continue
        os.makedirs(opts.out, exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(png(SIZE, SIZE, pixels))
        print("wrote %s" % path)
    if differ:
        print("differ from what this script draws: %s" % ", ".join(differ))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
