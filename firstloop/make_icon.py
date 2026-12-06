"""Draws firstloop.ico, the icon of the FirstLoop panel and its shortcuts:
the MPD218's 4x4 pads in the panel's colours (loop red top right, redo,
save section blue, two saved sections green).

Plain Python, no image libraries: the shapes are drawn with supersampling
and stored as PNGs inside the .ico. Run it again after changing the design:
    python firstloop/make_icon.py
"""
import os
import struct
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ICO_PATH = os.path.join(HERE, 'firstloop.ico')
SIZES = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)
SS = 4                                  # samples per pixel, per axis

BACK = (24, 25, 30)
PADS = {                                # (row from the top, column): colour
    (0, 0): (52, 116, 192),             # 13 save section
    (0, 2): (156, 132, 44),             # 15 redo
    (0, 3): (232, 64, 74),              # 16 loop
    (3, 0): (56, 176, 107),             # 1 section
    (3, 1): (56, 176, 107),             # 2 section
}
EMPTY = (58, 62, 72)


def rounded(x, y, x0, y0, x1, y1, r):
    """Is the point inside the rounded rectangle?"""
    if not (x0 <= x <= x1 and y0 <= y <= y1):
        return False
    cx = min(max(x, x0 + r), x1 - r)
    cy = min(max(y, y0 + r), y1 - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def shapes(size):
    """The shapes back to front, in pixels of this size: (box, radius, colour)."""
    out = [((0, 0, size, size), size * 0.22, BACK)]
    margin = size * (0.16 if size >= 32 else 0.12)
    gap = size * (0.05 if size >= 32 else 0.07)
    cell = (size - 2 * margin - 3 * gap) / 4
    for row in range(4):
        for col in range(4):
            x0 = margin + col * (cell + gap)
            y0 = margin + row * (cell + gap)
            out.append(((x0, y0, x0 + cell, y0 + cell), cell * 0.22,
                        PADS.get((row, col), EMPTY)))
    return out


def render(size):
    """RGBA rows for one icon size."""
    items = shapes(size)
    rows = []
    for py in range(size):
        row = bytearray()
        for px in range(size):
            r = g = b = a = 0.0
            for sy in range(SS):
                for sx in range(SS):
                    x, y = px + (sx + 0.5) / SS, py + (sy + 0.5) / SS
                    colour = None
                    for (x0, y0, x1, y1), rad, c in items:
                        if rounded(x, y, x0, y0, x1, y1, rad):
                            colour = c
                    if colour:
                        r += colour[0]; g += colour[1]; b += colour[2]; a += 1
            if a:
                row += bytes((round(r / a), round(g / a), round(b / a), round(255 * a / SS / SS)))
            else:
                row += bytes(4)
        rows.append(bytes(row))
    return rows


def png(size, rows):
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    raw = b''.join(b'\x00' + r for r in rows)
    return (b'\x89PNG\r\n\x1a\n'
            + chunk(b'IHDR', struct.pack('>IIBBBBB', size, size, 8, 6, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(raw, 9))
            + chunk(b'IEND', b''))


def ico(images):
    """An .ico holding PNG images (fine on Windows Vista and later)."""
    header = struct.pack('<HHH', 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries, data = b'', b''
    for size, blob in images:
        dim = 0 if size >= 256 else size
        entries += struct.pack('<BBBBHHII', dim, dim, 0, 0, 1, 32, len(blob), offset + len(data))
        data += blob
    return header + entries + data


def main():
    images = [(s, png(s, render(s))) for s in SIZES]
    with open(ICO_PATH, 'wb') as f:
        f.write(ico(images))
    print('wrote %s (%d sizes, %d bytes)' % (ICO_PATH, len(images), os.path.getsize(ICO_PATH)))


if __name__ == '__main__':
    main()
