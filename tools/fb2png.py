#!/usr/bin/env python3
"""Turn the fake framebuffer file into a PNG (stdlib only).

SPDX-License-Identifier: MIT

Usage: fb2png.py FB GEOM OUT.png [--rotate 0|90|180|270] [--crop]
GEOM is the text file the kfb shim writes (xres=... yres=... bpp=... line_length=...).
Reads the visible area (xres x yres at xoffset/yoffset) row by row using line_length as the
stride, converts 8-bit gray, RGB565 or XRGB8888 to 8-bit gray (e-ink), then rotates clockwise
by --rotate degrees for viewing.
"""
import struct
import sys
import zlib


def parse_geom(path):
    with open(path) as f:
        return {k: int(v) for k, v in (t.split("=") for t in f.read().split())}


def read_gray(fb, g):
    w, h, bpp, stride = g["xres"], g["yres"], g["bpp"], g["line_length"]
    x0, y0 = g.get("xoffset", 0), g.get("yoffset", 0)
    bypp = bpp // 8
    rows = []
    with open(fb, "rb") as f:
        for y in range(h):
            f.seek((y0 + y) * stride + x0 * bypp)
            line = f.read(w * bypp)
            if len(line) < w * bypp:
                line = line + b"\0" * (w * bypp - len(line))
            if bpp == 8:
                rows.append(bytearray(line))
            elif bpp == 16:
                px = struct.unpack("<%dH" % w, line)
                rows.append(bytearray(
                    (((p >> 11) & 31) * 255 // 31 * 299 + ((p >> 5) & 63) * 255 // 63 * 587
                     + (p & 31) * 255 // 31 * 114) // 1000 for p in px))
            elif bpp == 32:
                b, gr, r = line[0::4], line[1::4], line[2::4]
                rows.append(bytearray((r[i] * 299 + gr[i] * 587 + b[i] * 114) // 1000 for i in range(w)))
            else:
                raise SystemExit("unsupported bpp %d" % bpp)
    return w, h, rows


def rotate(w, h, rows, deg):
    deg %= 360
    if deg == 0:
        return w, h, rows
    if deg == 180:
        return w, h, [bytearray(reversed(r)) for r in reversed(rows)]
    if deg == 90:  # clockwise
        return h, w, [bytearray(rows[h - 1 - y][x] for y in range(h)) for x in range(w)]
    if deg == 270:
        return h, w, [bytearray(rows[y][w - 1 - x] for y in range(h)) for x in range(w)]
    raise SystemExit("rotate must be 0, 90, 180 or 270")


def write_png(path, w, h, rows):
    raw = b"".join(b"\0" + bytes(r) for r in rows)

    def chunk(t, d):
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)

    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n")
        f.write(chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0)))
        f.write(chunk(b"IDAT", zlib.compress(raw, 9)))
        f.write(chunk(b"IEND", b""))


def main(argv):
    args = [a for a in argv if not a.startswith("--")]
    deg = 0
    if "--rotate" in argv:
        deg = int(argv[argv.index("--rotate") + 1])
        args.remove(str(deg))
    fb, geom, out = args[:3]
    g = parse_geom(geom)
    w, h, rows = read_gray(fb, g)
    w, h, rows = rotate(w, h, rows, deg)
    write_png(out, w, h, rows)
    print("%s: %dx%d from %dx%d@%dbpp stride %d rotate %d" % (
        out, w, h, g["xres"], g["yres"], g["bpp"], g["line_length"], g.get("rotate", 0)))


if __name__ == "__main__":
    main(sys.argv[1:])
