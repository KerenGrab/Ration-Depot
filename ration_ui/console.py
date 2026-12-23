"""Tiny ANSI display for ordinary Python terminals. No third-party dependencies.

Screen is the only component moving the cursor. A frame is a list of styled
rows. A new page clears the viewport once, then only changed rows are sent.
"""
import os
import re
import shutil
import sys
import unicodedata

# True colour RGB. Set an explicit background even on a light terminal.
BG = "3;22;26"
PANEL = "8;43;48"
EDGE = "39;99;104"
DIM = "137;184;185"
WHITE = "225;248;243"
AQUA = "89;237;222"
GREEN = "128;241;159"
RED = "255;128;117"
GOLD = "255;196;91"
RESET = "\x1b[0m"
SGR = re.compile(r"\x1b\[[0-9;]*m")
MAX_COLUMNS = 112
FALLBACK_SIZE = (90, 28)  # columns, rows when the host cannot report a window size


def enabled(plain=False):
    """Prefer a transcript on pipes, old Windows consoles and explicit opt-out."""
    if (plain or "NO_COLOR" in os.environ or os.getenv("TERM") == "dumb"
            or not sys.stdout.isatty()):
        return False
    try:
        "▀█─".encode(sys.stdout.encoding or "ascii")
    except (LookupError, UnicodeError):
        return False
    if os.name == "nt":
        # Windows Terminal and recent conhost understand ANSI when VT is on.
        # PyCharm may instead provide an ANSI pseudo-terminal through a pipe.
        try:
            import ctypes
            import msvcrt
            kernel = ctypes.windll.kernel32
            handle = ctypes.c_void_p(msvcrt.get_osfhandle(sys.stdout.fileno()))
            mode = ctypes.c_uint()
            if kernel.GetConsoleMode(handle, ctypes.byref(mode)):
                return bool(kernel.SetConsoleMode(handle, mode.value | 0x0004))
        except (OSError, ValueError, AttributeError):
            return False
        return bool(os.getenv("TERM") or os.getenv("PYCHARM_HOSTED") or os.getenv("WT_SESSION"))
    return True


def clean(value):
    """Never let peer-controlled control characters or bidi overrides style the UI."""
    return "".join(c if c.isprintable() else " " for c in str(value))


def cells(ch):
    """Approximate the terminal width of a single printable code point."""
    if unicodedata.category(ch) in ("Mn", "Me"):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in "WF" else 1


def width(styled):
    """Count cells without counting our ANSI colour instructions."""
    text = SGR.sub("", styled)
    return len(text) if text.isascii() else sum(map(cells, text))


def clip(value, size):
    """Fit an untrusted field on one row, marking omitted text."""
    if size < 1:
        return ""
    text = clean(value)
    if width(text) <= size:
        return text
    used = 0
    for pos, ch in enumerate(text):
        used += cells(ch)
        if used >= size:
            return text[:pos] + "…"
    return text


def wrap(value, limit):
    """Wrap a complete explanation, including unbroken long words and CJK text."""
    lines = []
    line = ""
    n = 0
    for word in clean(value).split():
        if line and n + 1 + width(word) > limit:
            lines.append(line)
            line, n = "", 0
        if line:
            line += " "
            n += 1
        for ch in word:
            size = cells(ch)
            if n + size > limit:
                lines.append(line)
                line, n = "", 0
            line += ch
            n += size
    if line:
        lines.append(line)
    return lines


def style(fg=WHITE, bg=BG, bold=False):
    return f"\x1b[0;{int(bold)};38;2;{fg};48;2;{bg}m"


BASE = style()


def ink(value, fg=WHITE, bg=BG, bold=False):
    """Colour literal text only, never interpolate untrusted ANSI codes."""
    return style(fg, bg, bold) + clean(value) + BASE


def fit(styled, size, align="left"):
    """Pad or trim a styled column to its allotted space."""
    length = width(styled)
    if length > size:
        # A compact screen may not have room for a full decorated label.
        styled = clip(SGR.sub("", styled), size)
        length = width(styled)
    gap = size - length
    before = gap if align == "right" else gap // 2 if align == "center" else 0
    return " " * before + styled + " " * (gap - before)


def row(size, left, right=""):
    """Two ends of a line with an elastic gap."""
    return fit(left, max(0, size - width(right))) + right


def clock(seconds):
    minutes, seconds = divmod(max(0, int(seconds)), 60)
    return f"{minutes:02}:{seconds:02}"


def emit(text):
    """Write a frame, replacing only characters this console cannot encode.

    The replacement keeps the same cell width, so columns stay aligned. This
    affects the display alone. Packets and petitions are never passed here.
    """
    try:
        sys.stdout.write(text)
    except UnicodeEncodeError:
        codec = sys.stdout.encoding or "ascii"
        table = {}
        for ch in set(text):
            try:
                ch.encode(codec)
            except UnicodeEncodeError:
                table[ord(ch)] = "?" * cells(ch)
        sys.stdout.write(text.translate(table))
    sys.stdout.flush()


class Screen:
    """A single writer, leaving one prompt row and avoiding last-column wrapping."""

    def __init__(self):
        self.previous = []
        self.size = None

    def dimensions(self):
        columns, rows = shutil.get_terminal_size(FALLBACK_SIZE)
        return min(MAX_COLUMNS, max(1, columns - 1)), max(1, rows - 1)

    def draw(self, lines, fresh=False, scroll=False):
        """Repaint changed rows. A long final explanation can enter scrollback."""
        w, h = self.dimensions()
        if fresh or (w, h) != self.size or len(lines) < len(self.previous) or scroll:
            self.previous = []
        parts = [] if self.previous else ["\x1b[2J\x1b[H"]
        if not scroll:
            lines = lines[:h]
        for i, line in enumerate(lines):
            if i >= h:
                parts.append("\n\r")
            elif i < len(self.previous) and self.previous[i] == line:
                continue
            else:
                parts.append(f"\x1b[{i + 1};1H")
            parts.extend([BASE, fit(line, w), RESET, "\x1b[K"])
        if parts:
            if len(lines) <= h:
                parts.append(f"\x1b[{len(lines)+1};1H\x1b[J")
            else:
                parts.append("\n\r")
            emit("".join(parts))
        self.previous = lines if len(lines) <= h else []
        self.size = (w, h)
