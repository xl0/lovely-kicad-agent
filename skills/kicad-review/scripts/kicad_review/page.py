"""`kr page`: a page of a PDF as a picture with a grid in percent, or a box cut out of it. pdftoppm draws the page; grid and PNG are made
here, as the skill has no picture library."""
import re
import struct
import subprocess
import zlib

DIGITS = ('111101101101111', '010110010010111', '111001111100111', '111001111001111', '101101111001001',
          '111100111001111', '111100111101111', '111001001001001', '111101111101111', '111101111001111')  # 3 x 5 points each
SIDE, MOST = 1500, 4000  # pixels: the longer side of what is written, and of the whole page it is cut from


def drawn(pdf, number, side):
    """The page as rows of RGB bytes, its longer side so many pixels."""
    told = subprocess.run(['pdftoppm', '-f', str(number), '-l', str(number), '-scale-to', str(side), pdf], capture_output=True)
    head = re.match(rb'P6\s+(\d+)\s+(\d+)\s+255\s', told.stdout)
    if not head:
        raise SystemExit(f'kr: pdftoppm gave no page {number} of {pdf}: {told.stderr.decode(errors="replace").strip()[:300]}')
    wide = 3 * int(head[1])
    return [bytearray(told.stdout[head.end() + y * wide:head.end() + (y + 1) * wide]) for y in range(int(head[2]))]


def grid(rows):
    """Lines every 5 percent, those of 10 stronger and with their number at the top and the left. What is printed under a line stays readable."""
    high, wide = len(rows), len(rows[0]) // 3

    def tint(x, y, colour):
        rows[y][3 * x:3 * x + 3] = bytes(map(min, rows[y][3 * x:3 * x + 3], colour))

    for percent in range(5, 100, 5):
        colour = (255, 205, 205) if percent % 10 else (255, 140, 140)
        left, top = wide * percent // 100, high * percent // 100
        for y in range(high):
            tint(left, y, colour)
        for x in range(wide):
            tint(x, top, colour)
        if percent % 10 == 0:
            for x0, y0 in ((left + 4, 4), (4, top + 4)):
                for i, digit in enumerate(str(percent)):
                    for x in range(9):
                        for y in range(15):
                            if DIGITS[int(digit)][y // 3 * 3 + x // 3] == '1':
                                tint(x0 + 12 * i + x, y0 + y, (200, 0, 0))


def png(rows):
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', len(rows[0]) // 3, len(rows), 8, 2, 0, 0, 0)) +
            chunk(b'IDAT', zlib.compress(b''.join(b'\0' + r for r in rows), 9)) + chunk(b'IEND', b''))


def picture(pdf, number, box=None):
    """(PNG, its width, its height). `box`: left, top, right, bottom in percent of the page."""
    if box:
        left, top, right, bottom = box
        rows = drawn(pdf, number, min(MOST, int(SIDE * 100 / max(right - left, bottom - top))))
        high, wide = len(rows), len(rows[0]) // 3
        rows = [r[3 * int(wide * left / 100):3 * int(wide * right / 100)] for r in rows[int(high * top / 100):int(high * bottom / 100)]]
    else:
        rows = drawn(pdf, number, SIDE)
        grid(rows)
    return png(rows), len(rows[0]) // 3, len(rows)
