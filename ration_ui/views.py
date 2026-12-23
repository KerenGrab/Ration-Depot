"""Build the two screens from snapshots. Real sessions and preview use the same code."""
from dataclasses import dataclass
import re

import protocol as wire
from .art import identity, readout
from .console import (AQUA, BG, DIM, EDGE, GOLD, GREEN, RED, WHITE,
                      clean, clip, clock, fit, ink, row, width, wrap)

RESULT = {
    wire.RESULT_GRANTED: ("GRANTED", GREEN),
    wire.RESULT_DENIED: ("DENIED", RED),
    wire.RESULT_OVERSEER_UNAVAILABLE: ("UNAVAILABLE", GOLD),
}


def heading(w, role, mode):
    """Local and demonstration sessions must never look like official decisions."""
    logo = ink(" /// ", BG, AQUA, True) + ink(" RATION PASS ", WHITE, bold=True)
    right = ink(mode, GOLD if mode in ("PREVIEW", "LOCAL") else AQUA, bold=True)
    if w >= 59:
        right += ink("   /   2028 ", DIM)
    return [row(w, logo + ink(" /  " + role, AQUA), right), ink("─" * w, EDGE)]


def stripe(w, text, color, detail=""):
    """Status always has a text label, even if a user cannot distinguish colours."""
    tail = "  " + clean(detail) + "  " if detail and w >= 48 else ""
    return ink(fit("  " + clean(text), w-len(tail)) + tail, BG, color, True)


def title(w, text, detail=""):
    return row(w, ink("  " + text, AQUA, bold=True), ink(detail + "  ", DIM))


def excerpt(w, text, count):
    """Preview only. Full official prose is always shown to its recipient."""
    limit = 2 * w * count
    snippet = text[:limit] + " …" if len(text) > limit else text
    lines = wrap(snippet, w-4)
    if len(lines) > count:
        lines = lines[:count]
        lines[-1] = clip(lines[-1] + " …", w-4)
    return ["  " + ink(t) for t in lines]


def decision(code):
    label, color = RESULT[code]
    return f"{label}   0x{code:X}", color


def reported_hours(text):
    """A narrow, optional self-report, never a hunger score or a new packet field."""
    matches = re.findall(r"\b(?:I last ate ([0-9]{1,3}) hours? ago|"
                         r"I (?:have not|haven't) eaten for ([0-9]{1,3}) hours?)\b",
                         text, re.I)
    if len(matches) == 1:
        a, b = matches[0]
        return (a or b) + "H"
    return None


@dataclass
class Citizen:
    """Station counters are per process. Only name and text came from the citizen."""
    name: str = ""
    text: str = ""
    phase: str = "REGISTER"
    depot: str = ""
    endpoint: str = ""
    seconds: float = 0
    code: int = None
    rival: str = ""
    explanation: str = ""
    wins: int = 0
    losses: int = 0
    unavailable: int = 0
    average: float = 0
    note: str = ""


def profile(w, height, data, tick):
    """Portrait | identity and large clock or round | this station's history."""
    decided = data.wins + data.losses
    rate = f"{100*data.wins/decided:.1f}%" if decided else "n/a"
    series = f"{data.wins} / {decided}"
    name = data.name or "Awaiting ID"
    hours = reported_hours(data.text)
    number = decided + data.unavailable + (data.code is None)
    if height < 5:
        return [title(w, clip(name, max(8, w-20)), hours or f"Round {number}"),
                ink(clip(f"  Wins {series}   Rate {rate}   Unavailable {data.unavailable}", w), DIM)]
    face = identity(data.name, height, tick if data.phase == "DISCOVERY" else None)
    if height < 9:
        # Keep a portrait when the student opens PyCharm's short bottom panel.
        available = w - 2*height - 5
        metric = hours+" since last meal (reported)" if hours else f"Round {number:02}"
        facts = [ink(name, WHITE, bold=True), ink(metric, AQUA),
                 ink("Depot   " + (data.depot or "Not selected"), DIM),
                 ink(f"Granted {series}   Rate {rate}", AQUA),
                 ink(f"Unavailable {data.unavailable}   Wait {data.average:.1f}s avg", DIM)]
        facts += [""] * (height - len(facts))
        return [" " + a + "  " + fit(b, available) for a, b in zip(face, facts)]
    right = min(28, (w - 2*height - 8)//2)
    mid = w - 2*height - 8 - right
    info, stats = [""]*height, [""]*height
    info[0] = ink("CITIZEN", DIM)
    info[1] = ink(clip(name, mid), WHITE, bold=True)
    center = (height-3)//2
    metric = hours or f"{number:02}"
    info[center:center+3] = readout(metric) if len(metric) < 5 else [ink(metric, AQUA), "", ""]
    info[center+3] = ink("SINCE LAST MEAL" if hours else "ROUND NUMBER", DIM)
    if hours and center+4 < height-2:
        info[center+4] = ink("SELF-REPORTED", AQUA)
    info[-2] = ink("DEPOT", DIM)
    info[-1] = ink(clip(data.depot or "Not selected", mid), WHITE, bold=True)
    stats[0] = ink("STATION HISTORY", DIM)
    stats[1] = ink(series, WHITE, bold=True) + ink("  granted", AQUA)
    # Draw a proportion of the bar, independent of the number of rounds.
    slots = min(right-2, 20)
    lit = round(slots*data.wins/decided) if decided else 0
    stats[2] = ink("━"*lit, AQUA) + ink("━"*(slots-lit), EDGE)
    for index, (label, value) in enumerate((("Win rate", rate), ("Denied", data.losses),
                                            ("Unavailable", data.unavailable),
                                            ("Mean wait", f"{data.average:.1f}s"))):
        stats[height-4+index] = row(right-2, ink(label, DIM), ink(value))
    return [" "+a+"  "+fit(b, mid)+ink(" │ ", EDGE)+fit(c, right)
            for a, b, c in zip(face, info, stats)]


def terminal_page(w, h, data, mode, tick=0):
    """Return the citizen view. Discovery and TCP waits are the only live phases."""
    if w < 40 or h < 11:
        label, color = decision(data.code) if data.code is not None else (data.phase, GOLD)
        lines = [ink(clip("RATION PASS / " + mode, w), AQUA), ink(clip(label, w), color),
                 ink(clip(data.name, w))]
        if data.code is not None:
            lines.append(ink(clip("Rival  " + data.rival, w)))
            lines.append(ink(clip(f"W {data.wins}   L {data.losses}   N/A {data.unavailable}", w), DIM))
        return lines + [ink(t) for t in wrap(data.explanation or data.note or
                                             "Enlarge the terminal.", max(w, 2))]
    lines = heading(w, "TERMINAL", mode)
    body = wrap(data.explanation, w-4) if data.code is not None else []
    # Give an unusually long verdict the portrait's space before using scrollback.
    height = min(21, (w-45)//2, h-10-max(0, len(body)-2))
    if height < 9 and w >= 49:
        height = min(8, h-6-max(0, len(body)-1))
        lines = lines[:1]
    lines += profile(w, height, data, tick)
    if height >= 9:
        lines.append(ink("─"*w, EDGE))
    size = len(data.text.encode("utf-8"))
    if data.code is not None:
        result, color = decision(data.code)
        label = "OFFICIAL VERDICT   /   " if w >= 55 else "VERDICT   /   "
        if mode == "PREVIEW" and w >= 55:
            label = "SAMPLE VERDICT   /   "
        lines.append(stripe(w, label + result, color, f"{data.seconds:.1f} s"))
        lines.append(title(w, "Rival   " + clip(data.rival or "Unknown", w-22),
                           f"TCP  0x{wire.MSG_TYPE_VERDICT:X}"))
        failed = data.code == wire.RESULT_OVERSEER_UNAVAILABLE
        # The result byte decides. Say so whenever the prose comes from the judge.
        caption = ("  OVERSEER EXPLANATION   /   May disagree with the official verdict"
                   if w >= 68 else "  EXPLANATION (may disagree)")
        lines.append(ink("  DEPOT MESSAGE" if failed else caption, DIM))
        lines.extend("  "+ink(line) for line in body or ["(No explanation supplied.)"])
        if len(lines) >= h:
            lines.append(stripe(w, result, color, f"{data.seconds:.1f} s"))
    else:
        lines.append(title(w, "PETITION", f"{size} / {wire.MAX_PETITION_LEN} UTF-8 bytes"))
        hint = ("Describe your contribution or need, then press Enter to send."
                if data.phase == "COMPOSE" else "Enter a citizen name, then a reason for one ration.")
        lines += excerpt(w, data.text or hint,
                         max(1, min(4, h-len(lines)-4)))
        labels = {"REGISTER": "CITIZEN REGISTRATION", "COMPOSE": "WRITE YOUR PETITION",
                  "DISCOVERY": "LISTENING FOR OFFERS", "CONNECT": "CONNECTING TO DEPOT",
                  "WAIT": "AWAITING VERDICT"}
        busy = data.phase in ("DISCOVERY", "CONNECT", "WAIT")
        status = labels[data.phase] + ("."*(tick%4) if busy else "")
        lines.append(stripe(w, status, GOLD if busy else AQUA,
                            clock(data.seconds) if busy else "INPUT"))
    if data.endpoint:
        tag = "TCP REPLY" if data.code is not None else {
            "WAIT": "TCP SENT", "CONNECT": "VALID OFFER"}[data.phase]
        lines.append(ink(clip(f"  {tag}   {data.endpoint}   /   UDP OFFER   {wire.MAGIC_COOKIE:#010X} OK", w), DIM))
    elif data.phase == "DISCOVERY":
        lines.append(ink(f"  UDP   {wire.OFFER_UDP_PORT}   /   First valid offer", DIM))
    if data.note:
        lines.append(ink(clip("  "+data.note, w), GOLD))
    return lines


@dataclass
class Board:
    """One focused pair. Counters in the footer include the other handlers too."""
    name: str
    address: str
    phase: str = "READY"
    first: str = ""
    second: str = ""
    pair: int = 0
    codes: tuple = ()
    fake: bool = False
    explanation: str = ""
    seconds: float = 0
    received: int = 0
    sent: int = 0
    send_errors: int = 0
    pairs: int = 0
    errors: int = 0
    slowest: float = 0
    waiting: int = 0
    active: int = 0
    judging: int = 0
    fakes: int = 0
    note: str = ""


def dossier(space, height, data, idx, tick):
    """Use the actual request index, including when both people have the same name."""
    name = (data.first, data.second)[idx]
    label = f"PETITION {idx}"
    if idx == 1 and data.fake:
        label += "   /   FAKE RIVAL"
    lines = [ink(label, DIM)]
    if height >= 5:
        lines += identity(name, height, tick if data.phase == "JUDGING" else None)
    lines.append(ink(clip(name or "Awaiting citizen", space), WHITE if name else DIM, bold=True))
    if data.codes:
        state, color = decision(data.codes[idx])
    elif data.phase == "JUDGING":
        state, color = "IN REVIEW", GOLD
    else:
        state, color = ("WAITING", GOLD) if name else ("OPEN SLOT", DIM)
    lines.append(ink(" "+state+" ", BG, color, True))
    return [fit(line, space, "center") for line in lines]


def depot_page(w, h, data, mode, tick=0):
    """The Depot sees both sides of a pair, independently of the TCP delivery stats."""
    if w < 40 or h < 11:
        lines = [ink(clip("DEPOT / "+mode, w), AQUA), ink(clip(data.phase, w), GOLD)]
        for i, name in enumerate((data.first, data.second)):
            result, color = decision(data.codes[i]) if data.codes else ("", DIM)
            lines.append(ink(clip(f"{i}  {result}  {name}", w), color))
        return lines + [ink(clip(f"Queue {data.waiting}   Pairs {data.pairs}", w), DIM)]
    lines = heading(w, "DEPOT", mode)
    compact = h < 19
    if compact:
        lines = lines[:1]
    lines.append(title(w, clip(data.name, max(8,w-27)), data.address))
    summary = (f"  TCP {data.active}    Queue {data.waiting}    Judging {data.judging}"
               f"    Pairs {data.pairs}    Fake rivals {data.fakes}")
    lines.append(ink(clip(summary,w), DIM))
    detail = f"PAIR {data.pair:03}" if data.pair else f"UDP {wire.OFFER_UDP_PORT}"
    text = {"READY":"LISTENING FOR PETITIONS", "WAITING":"WAITING FOR A RIVAL",
            "JUDGING":"OVERSEER   /   JUDGING", "DECIDED":"VERDICT RECEIVED",
            "UNAVAILABLE":"OVERSEER UNAVAILABLE"}[data.phase]
    if data.phase != "READY":
        text += "   "+clock(data.seconds)
    color = AQUA if data.phase in ("READY","DECIDED") else GOLD
    lines.append(stripe(w, text, color, detail))
    height = min(19, (w-9)//4, h - (8 if compact else 14))
    half = (w-1)//2
    if w >= 48 and h >= 13:
        left = dossier(half, height, data, 0, tick)
        right = dossier(half, height, data, 1, tick)
        lines += [a+ink("│", EDGE)+b for a,b in zip(left,right)]
    else:
        for idx,name in enumerate((data.first, data.second)):
            result = decision(data.codes[idx])[0] if data.codes else ""
            lines.append(row(w, ink(clip(f" {idx}  {name or 'Open'}",w-20)), ink(result, AQUA)))
    if compact:
        footer = data.note or f"Sent {data.sent}   Send errors {data.send_errors}   Judge errors {data.errors}"
        return lines + [ink(clip("  " + footer, w), GOLD if data.note else DIM)]
    lines.append(ink("─"*w, EDGE))
    if data.codes:
        label = "DEPOT MESSAGE" if data.phase == "UNAVAILABLE" else "OVERSEER EXPLANATION"
        lines += [title(w, label, "HTTP")]
        lines += excerpt(w, data.explanation or "(No explanation supplied.)",
                         max(1, min(3, h-len(lines)-3)))
    else:
        lines.append(ink(clip(f"  UDP {wire.OFFER_UDP_PORT}   /   Cookie {wire.MAGIC_COOKIE:#010X}   /   TCP listener active",w), DIM))
    if data.note and len(lines)+2<h:
        lines.append(ink(clip("  "+data.note,w), GOLD))
    lines.append(ink(clip(f"  Received {data.received}   Sent {data.sent}   Send errors {data.send_errors}"
                          f"   Judge errors {data.errors}   Slowest {data.slowest:.1f}s",w), DIM))
    return lines
