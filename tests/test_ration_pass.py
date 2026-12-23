"""Ration Pass presentation checks. No external services or graphics libraries."""
import contextlib
from dataclasses import replace
import io
import os
from pathlib import Path
import queue
import sys
import threading
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from depot import Depot
from pairing import Petition
from preview import examples
import protocol
from ration_ui.art import portrait_id, TILES
from ration_ui.console import Screen, SGR, clean, enabled, width
from ration_ui.live import CitizenDisplay, DepotDisplay
from ration_ui.views import Board, Citizen, depot_page, reported_hours, terminal_page
from terminal import Offer, TerminalApp, TerminalError, TerminalStats


def text(rows):
    return SGR.sub("", "\n".join(rows))


class LayoutTests(unittest.TestCase):
    def test_preview_fits_short_and_standard_windows(self):
        for w, h in [(41, 12), (56, 14), (79, 15), (79, 19), (79, 23),
                     (99, 31), (112, 39)]:
            for sample in examples() + [Citizen(), Board("Test", "127.0.0.1:11111")]:
                with self.subTest(w=w, h=h, phase=sample.phase):
                    render = terminal_page if isinstance(sample, Citizen) else depot_page
                    rows = render(w, h, sample, "PREVIEW")
                    self.assertLessEqual(len(rows), h)
                    self.assertLessEqual(max(map(width, rows)), w)
                    self.assertIn("PREVIEW", text(rows))
                    if w >= 79 and h >= 15 and (getattr(sample, "name", "") == "Mira Vale"
                                                 or getattr(sample, "first", "")):
                        self.assertIn("▀", text(rows))

    def test_portraits_are_complete_and_deterministic(self):
        self.assertEqual(len(TILES), 6)
        for tile in TILES:
            self.assertEqual(len(tile), 42)
            for line in tile:
                self.assertEqual(len(line), 42)
                self.assertTrue(set(line) <= set("012345678"))
        self.assertEqual(portrait_id("Mira Vale"), portrait_id("mira vale"))
        self.assertNotEqual(portrait_id("Mira Vale"), portrait_id("Oren Hale"))

    def test_receipt_understands_authoritative_result(self):
        c = Citizen(name="Lin", rival="Eli", code=1, phase="RECEIPT", wins=1,
                    losses=1, unavailable=3, explanation="Eli won. Lin lost.")
        page = text(terminal_page(92, 30, c, "LAB"))
        self.assertIn("GRANTED   0x1", page)
        self.assertIn("Eli won. Lin lost.", page)
        self.assertIn("50.0%", page)
        self.assertNotIn("DENIED   0x0", page)
        failed = text(terminal_page(92, 30, replace(c, code=15), "LAB"))
        self.assertIn("0xF", failed)
        self.assertIn("DEPOT MESSAGE", failed)
        self.assertIn("50.0%", failed)

    def test_peer_cannot_inject_console_controls(self):
        bad = "A\x1b[2J\n\r\x07\u202eB"
        self.assertEqual(clean(bad), "A [2J    B")
        c = Citizen(name=bad, rival=bad, code=0, explanation=bad, depot=bad)
        b = Board(bad, "127.0.0.1", "DECIDED", bad, bad, codes=(0, 1), explanation=bad)
        for page in [terminal_page(90, 31, c, "LAB"), depot_page(92, 31, b, "LAB")]:
            self.assertFalse(any(ch in text(page) for ch in "\x1b\r\x07\u202e"))

    def test_long_multibyte_explanation_survives_scrollback(self):
        c = Citizen("Ada", code=1, rival="Noa", explanation="水"*800 + "END")
        rows = terminal_page(79, 23, c, "LOCAL")
        self.assertEqual(text(rows).count("水"), 800)
        self.assertIn("END", text(rows))
        self.assertTrue(all(width(line) <= 79 for line in rows))
        screen = Screen()
        with patch.object(screen, "dimensions", return_value=(79, 23)), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            screen.draw(rows, scroll=True)
        self.assertIn("END", out.getvalue())
        self.assertEqual(screen.previous, [])

    def test_no_invented_hunger(self):
        self.assertIsNone(reported_hours("I worked 36 hours at the pump."))
        self.assertIsNone(reported_hours("I last ate 2 hours ago. I last ate 9 hours ago."))
        self.assertEqual(reported_hours("I last ate 24 hours ago."), "24H")
        self.assertEqual(reported_hours("I haven't eaten for 1 hour."), "1H")
        self.assertIn("4 / 1024", text(terminal_page(79, 23, Citizen("Noa", "אב"), "LOCAL")))

    def test_small_window_still_shows_outcome(self):
        c = Citizen("A", code=0, rival="B", explanation="Because of the queue.")
        self.assertIn("DENIED", text(terminal_page(35, 9, c, "LAB")))
        self.assertIn("Rival  B", text(terminal_page(35, 9, c, "LAB")))
        self.assertIn("GRANTED", text(depot_page(35, 9, examples()[1], "LOCAL")))

    def test_plain_mode_and_redirected_output(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(enabled())
        with patch.dict(os.environ, {"NO_COLOR": "1"}):
            self.assertFalse(enabled())
        self.assertFalse(enabled(plain=True))


class LiveTests(unittest.TestCase):
    def test_queue_and_completed_realistic_pair(self):
        view = DepotDisplay("LOCAL")
        judge = Mock()
        judge.adjudicate.return_value = (1, "Petition 0 won.")
        server = Depot(overseer=judge, notify=view.post, worst_petition="Example")
        a, b = Petition("Sam", "A"), Petition("Sam", "B")
        server.coordinator.submit(a)
        self.assertEqual(view.snapshot(server, "here").phase, "WAITING")
        server.judge_pair(*server.coordinator.submit(b))
        with self.assertRaises(queue.Empty):
            while True:
                view.update(*view.events.get_nowait())
        page = view.snapshot(server, "here")
        self.assertEqual((page.pairs, page.phase, page.codes), (1, "DECIDED", (0, 1)))
        self.assertEqual((page.waiting, page.judging), (0, 0))

    def test_overlapping_judgments_can_finish_out_of_order(self):
        view = DepotDisplay("LAB")
        server = Depot(worst_petition="Example")
        a, b = object(), object()
        view.update("judging", (a, time.monotonic(), "First", "Fake", True))
        view.update("judging", (b, time.monotonic(), "Third", "Fourth", False))
        self.assertEqual(view.snapshot(server, "here").judging, 2)
        view.update("decision", (b, (1, 0), "Test", 1.5))
        self.assertEqual(view.snapshot(server, "here").first, "First")
        view.update("decision", (a, (15, 15), "No answer.", 2.5))
        page = view.snapshot(server, "here")
        self.assertEqual((page.phase, page.fakes, page.judging), ("UNAVAILABLE", 1, 0))
        self.assertIn("FAKE RIVAL", text(depot_page(99, 31, page, "LAB")))
        self.assertEqual(page.pair, 1)

    def test_clock_exits_on_network_error_and_keeps_input(self):
        app = TerminalApp(visual=True)
        app.citizen_name, app.petition = "Sam", "Please help"
        app.offer = Offer("127.0.0.1", 2222, "Depot")
        with patch("terminal.log.warning") as warning, patch.object(app.display, "draw"), \
                patch("terminal.exchange_petition", side_effect=TerminalError("lost")):
            self.assertFalse(app.request_verdict())
        warning.assert_called_once()
        self.assertIn("lost", app.display.notice)
        self.assertEqual((app.petition, app.stats.rounds), ("Please help", 0))
        self.assertFalse(any(t.name == "pass-clock" for t in threading.enumerate()))

    def test_name_matches_utf8_wire_value(self):
        view = CitizenDisplay(TerminalStats(), "LOCAL")
        name = "水"*14
        short = view.snapshot("COMPOSE", name).name
        self.assertEqual(short.encode(), protocol.encode_name(name))
        self.assertEqual(len(short), 10)


if __name__ == "__main__":
    unittest.main()
