"""Display the stages of a round, the official result and the explanation.

The Terminal and the Depot both use this file. The Terminal has a single
operator. Several Depot handlers can report progress at the same time.
A short output lock keeps each block together. The coordinator never
holds its queue lock while we print.

Only the Terminal knows the result byte it received. We show the result
name it gives us, followed by the judge's free text. The experiments
included explanations that awarded food to the other citizen. Text
therefore has no role in awarding a ration or updating the counters.
"""

import logging
import os
import sys
import textwrap
import threading
import time

log = logging.getLogger("ui")

_COLORS = {"red": "31", "green": "32", "yellow": "33", "blue": "34",
           "magenta": "35", "cyan": "36", "gray": "90", "bold": "1"}
_USE_COLOR = (sys.stdout.isatty() and "NO_COLOR" not in os.environ
              and (os.name != "nt" or "WT_SESSION" in os.environ
                   or "ANSICON" in os.environ or "TERM" in os.environ))
_OUTPUT = threading.Lock()
_WIDTH = 72


def disable_color():
    """Respect --plain or an output stream without terminal capabilities."""
    global _USE_COLOR
    _USE_COLOR = False


def _plain(value):
    """Make network input printable without changing the packet itself.

    A line break in a name should never start a second result line. The
    same rule prevents incoming escape codes from repainting our screen.
    """
    return "".join(ch if ch.isprintable() else " " for ch in str(value))


def _paint(text, color):
    """Plain output stays readable in a PyCharm console or a captured test."""
    if not _USE_COLOR or color not in _COLORS:
        return text
    return f"\033[{_COLORS[color]}m{text}\033[0m"


def _write(block):
    """Keep a block together and tolerate legacy Windows console encodings.

    A closed or broken console loses this message, never the network round.
    """
    with _OUTPUT:
        try:
            try:
                print(block, flush=True)
            except UnicodeEncodeError:
                codec = sys.stdout.encoding or "ascii"
                print(block.encode(codec, "backslashreplace").decode(codec), flush=True)
        except (OSError, ValueError) as e:
            log.warning("console output failed: %s", e)


def say(text, color=None):
    """Timestamp a brief update so the operator can follow a slow round."""
    stamp = time.strftime("%H:%M:%S")
    _write(f"{_paint(stamp, 'gray')} {_paint(_plain(text), color)}")


def info(text):
    """Show normal progress without suggesting the round has ended."""
    say(text)


def good(text):
    """Confirm a successful operation."""
    say(text, "green")


def warn(text):
    """Report a recoverable situation while the program keeps running."""
    say(text, "yellow")


def error(text):
    """Show an error that needs attention."""
    say(text, "red")


def ask(prompt):
    """Keep the remembered name printable even on a legacy Windows console.

    Only the prompt is escaped. The answer and the stored UTF-8 name are
    independent of which characters the output device can display.
    """
    codec = getattr(sys.stdout, "encoding", None) or "utf-8"
    label = _plain(prompt).encode(codec, "backslashreplace").decode(codec)
    return input(_paint(label, "cyan")).strip()


def show_verdict(result_name, rival, rationale, seconds):
    """Display the personal result first. A 0xF message comes from the Depot.

    We wrap for reading, without imposing a 500-character limit. Each
    explanation line has its own margin even if the judge mentions a
    different winner or returns the same message in several rounds.
    """
    color = {"GRANTED": "green", "DENIED": "red"}.get(result_name, "yellow")
    heading = "OFFICIAL VERDICT: " + _plain(result_name)
    source = ("DEPOT MESSAGE  |  No ration was decided."
              if result_name == "OVERSEER UNAVAILABLE" else
              "OVERSEER EXPLANATION  |  May disagree with the official verdict.")
    text = _plain(rationale).strip() or "(No explanation supplied.)"
    explanation = textwrap.fill(text, width=_WIDTH, initial_indent="  | ",
                                subsequent_indent="  | ", break_on_hyphens=False)
    _write("\n".join(("", _paint("=" * _WIDTH, color), _paint(heading, color),
                      f"Rival: {_plain(rival)}   |   Round wait: {seconds:.1f} s",
                      "-" * _WIDTH, source, explanation, "=" * _WIDTH)))


def show_terminal_stats(stats):
    """Only completed decisions count towards the win rate.

    The elapsed time starts with our TCP exchange. It can include
    waiting for a second citizen as well as the HTTP call and retries.
    """
    decided = stats.wins + stats.losses
    rate = f"{100 * stats.wins / decided:.1f}%" if decided else "n/a"
    say(f"Rounds {stats.rounds}  |  won {stats.wins}  |  lost {stats.losses}"
        f"  |  unavailable {stats.unavailable}", "magenta")
    say(f"Win rate on decided rounds {rate}  |  mean wait {stats.average_seconds():.1f} s")


def show_depot_stats(stats, waiting):
    """Read a snapshot, then print without holding the statistics lock.

    One pair has one HTTP decision and up to two TCP replies. A fake
    rival contributes no TCP reply. A failed send has its own counter.
    """
    received, sent, failed, pairs, errors, slowest = stats.snapshot()
    _write("\n".join((
        _paint("[ DEPOT ]", "cyan") +
        f"  received {received}  |  waiting now {waiting}  |  pairs {pairs}",
        f"           replies sent {sent}  |  send errors {failed}"
        f"  |  judge errors {errors}  |  slowest pair {slowest:.1f} s",
    )))
