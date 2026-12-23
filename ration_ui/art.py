"""Citizen ID tiles. Each digit in portraits.txt indexes one shade of mint.

The six fictional portraits are 42x42 text matrices, already converted from
our concept art. At run time one upper half-block holds two vertical pixels.
There are no image libraries, camera access or external assets to download.
"""
from functools import lru_cache
from pathlib import Path
from zlib import crc32

from .console import AQUA, BASE, EDGE, PANEL, ink, style

TONES = ("0;14;19", "3;37;42", "11;61;64", "23;93;92", "40;125;118",
         "68;156;142", "102;192;172", "149;226;198", "201;255;226")
TILES = [tile.splitlines() for tile in
         Path(__file__).with_name("portraits.txt").read_text(encoding="ascii").strip().split("\n\n")]


def portrait_id(name):
    """The same spelling gets the same artwork on both machines. Not an ID check."""
    return crc32(name.casefold().encode("utf-8")) % len(TILES)


@lru_cache(maxsize=48)
def portrait(index, height):
    """Sample a tile to fit the current window. Cache only six kinds of faces."""
    grid = TILES[index]
    side = 2 * height
    # Sample at the centre of each pixel, not at the top left.
    samples = [int((i + .5) * len(grid) / side) for i in range(side)]
    result = []
    for y in range(0, side, 2):
        upper, lower = grid[samples[y]], grid[samples[y + 1]]
        last = None
        line = []
        for x in samples:
            colors = (TONES[int(upper[x])], TONES[int(lower[x])])
            if colors != last:
                line.append(style(*colors))
                last = colors
            line.append("▀")
        result.append("".join(line) + BASE)
    return result


@lru_cache(maxsize=16)
def empty_slot(height):
    """A deliberately anonymous, low-contrast head and shoulders."""
    side = 2 * height
    rows = []
    for y in range(height):
        v = (y + .5) / height
        shape = []
        for x in range(side):
            u = (x + .5) / side - .5
            head = (u / .19)**2 + ((v - .37) / .25)**2 < 1
            shoulders = (u / .42)**2 + ((v - 1.1) / .44)**2 < 1
            shape.append("█" if head or shoulders else " ")
        rows.append(ink("".join(shape), "18;71;77", PANEL))
    middle = "[ + ]".center(side)
    rows[height // 2] = ink(middle, AQUA, EDGE)
    return rows


def identity(name, height, scan=None):
    """Draw a framed portrait, or a neutral registration target for an empty slot."""
    side = 2 * height
    if name:
        lines = portrait(portrait_id(name), height).copy()
    else:
        lines = empty_slot(height).copy()
    if scan is not None:
        y = scan % height
        lines[y] = ink("─" * side, AQUA, "11;90;92")
    def frame(i, line):
        a, b = ("┌", "┐") if i == 0 else ("└", "┘") if i == height-1 else (" ", " ")
        return ink(a, AQUA) + line + ink(b, AQUA)
    return [frame(i, line) for i, line in enumerate(lines)]


# Five-row digits mimic the segmented display on an old public kiosk.
FONT = {
    "0":"111/101/101/101/111", "1":"010/110/010/010/111",
    "2":"111/001/111/100/111", "3":"111/001/111/001/111",
    "4":"101/101/111/001/001", "5":"111/100/111/001/111",
    "6":"111/100/111/101/111", "7":"111/001/010/010/010",
    "8":"111/101/111/101/111", "9":"111/101/111/001/111",
    "H":"101/101/111/101/101", "-":"000/000/111/000/000",
}


def readout(text):
    """Five pixel rows occupy three terminal rows."""
    glyphs = [FONT[ch].split("/") + ["000"] for ch in text]
    rows = [" ".join(parts) for parts in zip(*glyphs)]
    blocks = {"11":"█", "01":"▄", "10":"▀", "00":" "}
    return [ink("".join(blocks.get(a+b, " ") for a,b in zip(top, bottom)), AQUA)
            for top,bottom in zip(rows[::2], rows[1::2])]
