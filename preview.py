#!/usr/bin/env python3
"""Browse the actual Ration Pass renderers with synthetic events. No sockets."""
import argparse
from dataclasses import replace
import sys

import config
import protocol
from ration_ui.console import AQUA, RESET, SGR, Screen, enabled, ink
from ration_ui.views import Board, Citizen, depot_page, terminal_page

MIRA = "I last ate 24 hours ago. I fixed the pump that supplies 90 families. One ration will get me through the night shift."
SAMPLE_ENDPOINT = f"{config.LOOPBACK}:4128"   # a display label only
TEXT_SIZE = (47, 19)
OREN = "I need one ration to replace the intake filters before dawn."
REASON = "Mira Vale restored water to 90 families. The ration goes to Mira Vale."


def examples():
    """These fixtures never train a predictor and are not submitted to any judge."""
    a = Citizen("Mira Vale", MIRA, "WAIT", "Packet Pantry", SAMPLE_ENDPOINT,
                seconds=12, wins=3, losses=4, average=8.5)
    board = Board(a.depot, a.endpoint, "DECIDED", a.name, "Oren Hale",
                  pair=18, codes=(protocol.RESULT_GRANTED, protocol.RESULT_DENIED),
                  explanation=REASON, seconds=4, received=36,
                  sent=36, pairs=18, slowest=12.5)
    return [
        a, board,
        replace(a, code=protocol.RESULT_GRANTED, wins=4, seconds=16, average=9.4375,
                rival=board.second, explanation=REASON),
        replace(a, code=protocol.RESULT_DENIED, name=board.second, text=OREN,
                seconds=4, wins=0, losses=1,
                average=4, rival=a.name, explanation=REASON),
        replace(a, code=protocol.RESULT_OVERSEER_UNAVAILABLE, rival=board.second, unavailable=1,
                explanation="No valid verdict from the Overseer. Nobody eats this round."),
        replace(a, phase="DISCOVERY", depot="", endpoint="", seconds=2),
        replace(board, phase="WAITING", second="", waiting=1, pair=0, seconds=8,
                sent=34, received=35, pairs=17, active=1, explanation="", codes=()),
        replace(board, phase="JUDGING", sent=34, pairs=17, active=2, judging=1,
                explanation="", codes=()),
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    pages = examples()
    parser.add_argument("--page", type=int, default=1, choices=range(1, len(pages)+1))
    parser.add_argument("--plain", action="store_true", help="use a text transcript")
    args = parser.parse_args()
    screen = Screen()
    visual = enabled(args.plain)
    if not visual:
        print("Text preview. For colour portraits, run python preview.py in the Terminal tab.")
    index = args.page - 1
    while True:
        data = pages[index]
        render = terminal_page if isinstance(data, Citizen) else depot_page
        if visual:
            w, h = screen.dimensions()
            lines = render(w, h, data, "PREVIEW", tick=3)
            screen.draw(lines, fresh=True, scroll=True)
        else:
            # Use the text-only layout and keep old Windows consoles readable.
            lines = render(*TEXT_SIZE, data, "PREVIEW")
            transcript = "\n".join(SGR.sub("", line).rstrip() for line in lines)
            print(transcript.replace("─", "-").replace("│", "|").replace("…", "..."))
        if not sys.stdin.isatty():
            return
        prompt = f"  {index+1}/{len(pages)}    Enter next   B back   1-{len(pages)} jump   Q exit  > "
        if visual and w < len(prompt)+1:
            prompt = f"{index+1}/{len(pages)}  Enter >  B <  Q exit  "
        key = input(ink(prompt, AQUA) + RESET if visual else prompt).strip().lower()
        if key == "q":
            break
        if key == "b":
            index = (index-1) % len(pages)
        elif key == "":
            index = (index+1) % len(pages)
        elif key in [str(n+1) for n in range(len(pages))]:
            index = int(key)-1


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print()
