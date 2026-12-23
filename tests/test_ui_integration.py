"""The display may fail, block or lack characters. The round must still finish.

Every socket stays on loopback. The judge is a mock, so no HTTP is involved.
"""
import contextlib
from functools import partial
import io
import logging
from pathlib import Path
import socket
import sys
import threading
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import depot as depot_module
import protocol
import terminal
import ui
from config import LOOPBACK
from depot import Depot
from ration_ui.console import SGR, Screen, width
from ration_ui.live import CitizenDisplay, DepotDisplay
from ration_ui.views import Board, Citizen, depot_page, terminal_page
from terminal import Offer, TerminalApp, TerminalStats, exchange_petition

_logging_level = logging.root.manager.disable


def setUpModule():
    logging.disable(logging.CRITICAL)


def tearDownModule():
    logging.disable(_logging_level)


class BrokenOutput(io.StringIO):
    """A console that disappeared."""
    def write(self, text):
        raise OSError("console is gone")


class RoundCase(unittest.TestCase):
    def judge(self, winner=0, rationale="Petition 0 won."):
        judge = Mock()
        judge.adjudicate.return_value = (winner, rationale)
        judge.health.return_value = True
        return judge

    def start(self, judge=None, wait=0.05, notify=None):
        """A real loopback Depot. A lone citizen meets the fake rival quickly."""
        server = Depot(name="Test", bind_address=LOOPBACK, broadcast_address=LOOPBACK,
                       overseer=judge or self.judge(), wait_for_rival=wait, poll_interval=0.02,
                       worst_petition="Practice rival.", notify=notify)
        server.start()
        self.addCleanup(server.stop)
        return server, Offer(LOOPBACK, server.tcp_port, "Test")

    def play(self, offer, out=None, text="Practice text", rounds=1):
        """Run the actual Terminal state machine with the visual display requested."""
        app = TerminalApp("Ada", text, rounds, visual=True)
        app.find_depot = lambda: offer
        out = out or io.StringIO()
        with contextlib.redirect_stdout(out):
            app.run()
        return app, out


class TerminalFailureTests(RoundCase):
    def assert_text_result(self, app, out):
        self.assertFalse(app.visual)
        self.assertEqual((app.stats.rounds, app.stats.wins), (1, 1))
        self.assertIn("Continuing in text mode", out.getvalue())
        self.assertIn("OFFICIAL VERDICT: GRANTED", out.getvalue())

    def test_healthy_display_completes_a_round(self):
        app, out = self.play(self.start()[1])
        self.assertTrue(app.visual)
        self.assertEqual(app.stats.wins, 1)
        self.assertIn("GRANTED   0x1", SGR.sub("", out.getvalue()))

    def test_drawing_failure(self):
        offer = self.start()[1]
        with patch("ration_ui.live.terminal_page", side_effect=RuntimeError("layout")):
            self.assert_text_result(*self.play(offer))

    def test_snapshot_failure(self):
        offer = self.start()[1]
        with patch("ration_ui.live.Citizen", side_effect=RuntimeError("snapshot")):
            self.assert_text_result(*self.play(offer))

    def test_snapshot_failure_only_after_the_verdict(self):
        offer = self.start()[1]

        def citizen(**fields):
            if fields["phase"] == "RECEIPT":
                raise RuntimeError("receipt")
            return Citizen(**fields)

        with patch("ration_ui.live.Citizen", side_effect=citizen):
            self.assert_text_result(*self.play(offer))

    def test_redraw_thread_cannot_start(self):
        offer = self.start()[1]
        worker = Mock()
        worker.start.side_effect = RuntimeError("can't start new thread")
        fake = Mock(Event=threading.Event, Thread=Mock(return_value=worker))
        with patch("ration_ui.live.threading", fake):
            self.assert_text_result(*self.play(offer))
        worker.join.assert_not_called()

    def test_redraw_thread_fails_while_waiting(self):
        failed = threading.Event()
        judge = self.judge()

        def decide(*_):
            self.assertTrue(failed.wait(5))      # answer only after the clock broke
            return 0, "Petition 0 won."

        judge.adjudicate.side_effect = decide
        offer = self.start(judge)[1]

        def page(w, h, data, mode, tick=0):
            if tick and data.phase == "WAIT":
                failed.set()
                raise RuntimeError("clock")
            return terminal_page(w, h, data, mode, tick)

        with patch("ration_ui.live.terminal_page", side_effect=page):
            self.assert_text_result(*self.play(offer))

    def test_lost_console_does_not_lose_the_round(self):
        app, _ = self.play(self.start()[1], out=BrokenOutput())
        self.assertFalse(app.visual)
        self.assertEqual((app.stats.rounds, app.stats.wins), (1, 1))


class CallbackTests(unittest.TestCase):
    def exchange(self, on_sent=None, send_error=None):
        steps = []
        reply = io.BytesIO(protocol.pack_verdict(1, "Noa", "Fine."))
        sock = Mock()

        def send(data):
            steps.append(("send", data))
            if send_error:
                raise send_error

        def receive(n):
            steps.append(("receive", None))
            return reply.read(n)

        sock.sendall.side_effect = send
        sock.recv.side_effect = receive
        callback = on_sent and (lambda: steps.append(("callback", None)))
        with patch("terminal.socket.create_connection", return_value=sock):
            try:
                result = exchange_petition(Offer(LOOPBACK, 1, "D"), "נועה", "לחם 🍞", on_sent=callback)
            except terminal.TerminalError:
                result = None
        sock.close.assert_called_once()
        return result, steps

    def test_callback_runs_once_between_send_and_receive(self):
        result, steps = self.exchange(on_sent=True)
        self.assertEqual(result, (1, "Noa", "Fine."))
        names = [name for name, _ in steps]
        self.assertEqual(names[:3], ["send", "callback", "receive"])
        self.assertEqual(names.count("callback"), 1)

    def test_no_callback_after_a_failed_send(self):
        result, steps = self.exchange(on_sent=True, send_error=OSError("reset"))
        self.assertIsNone(result)
        self.assertEqual([name for name, _ in steps], ["send"])

    def test_petition_bytes_do_not_depend_on_the_callback(self):
        plain, visual = self.exchange()[1], self.exchange(on_sent=True)[1]
        self.assertEqual(plain[0], visual[0])
        self.assertEqual(plain[0][1], protocol.pack_petition("נועה", "לחם 🍞"))


class DepotDisplayTests(RoundCase):
    def run_main(self, argv, while_running, **patches):
        """Run depot.main on loopback until its idle loop, then press Ctrl+C."""
        servers = []

        def create(**kw):
            servers.append(Depot(bind_address=LOOPBACK, broadcast_address=LOOPBACK,
                                 wait_for_rival=0.05, poll_interval=0.02,
                                 worst_petition="Practice rival.", **kw))
            return servers[-1]

        real_sleep = time.sleep

        def sleep(seconds):
            if seconds < 3600:
                return real_sleep(seconds)
            while_running(servers[0])
            raise KeyboardInterrupt

        out = io.StringIO()
        with patch("depot.Depot", create), patch("depot.logging.basicConfig"), patch("depot.logging.FileHandler"), \
                patch("depot.local_ip", return_value=LOOPBACK), \
                patch("depot.time.sleep", sleep), contextlib.redirect_stdout(out):
            depot_module.main(argv, overseer=self.judge())
        return servers[0], out.getvalue()

    def one_round(self, server):
        reply = exchange_petition(Offer(LOOPBACK, server.tcp_port, "D"), "Ada", "Hi",
                                  verdict_timeout=5)
        self.assertEqual(reply[:2], (1, server.fake_rival_name))

    def test_networking_continues_after_the_dashboard_crashes(self):
        with patch("depot.enabled", return_value=True), \
                patch("ration_ui.live.depot_page", side_effect=RuntimeError("layout")):
            server, out = self.run_main([], self.one_round)
        self.assertIn("Continuing in text mode", out)
        self.assertEqual(server.stats.snapshot()[:4], (1, 1, 0, 1))

    def test_plain_depot_has_no_escape_codes(self):
        with patch.object(ui, "_USE_COLOR", True):
            server, out = self.run_main(["--plain"], self.one_round)
        self.assertIn("[ DEPOT ]", out)
        self.assertIn("Judging Ada", out)
        self.assertNotIn("\x1b", out)

    def test_blocked_dashboard_cannot_delay_two_independent_pairs(self):
        view = DepotDisplay("LOCAL")
        blocked, release = threading.Event(), threading.Event()

        def draw(rows):
            blocked.set()
            release.wait(10)
            raise RuntimeError("end of test")

        view.screen.draw = draw
        server, offer = self.start(wait=30, notify=view.post)

        def dashboard():
            with contextlib.suppress(RuntimeError):
                view.run(server, "here")

        console = threading.Thread(target=dashboard, daemon=True)
        console.start()
        try:
            self.assertTrue(blocked.wait(5))
            results = []
            clients = [threading.Thread(target=lambda n=n: results.append(
                exchange_petition(offer, f"C{n}", "Practice", verdict_timeout=5)[0]))
                for n in range(4)]
            for client in clients:
                client.start()
            for client in clients:
                client.join(6)
            self.assertFalse(release.is_set())
            self.assertEqual(sorted(results), [0, 0, 1, 1])
            self.assertEqual(server.stats.snapshot()[3], 2)
        finally:
            release.set()
            console.join(5)
        self.assertFalse(console.is_alive())

    def test_socket_closes_before_the_close_event(self):
        for error in (None, OSError("reset")):
            with self.subTest(error=error):
                steps = []
                conn = Mock()
                conn.recv.return_value = b""     # peer left before its petition

                def close():
                    steps.append("socket")
                    if error:
                        raise error

                conn.close.side_effect = close
                server = Depot(overseer=Mock(), worst_petition="Unused",
                               notify=lambda kind, _: steps.append(kind))
                with contextlib.suppress(OSError):
                    server.handle_client(conn, (LOOPBACK, 1))
                self.assertEqual(steps[-2:], ["socket", "close"])
                self.assertEqual(steps.count("open"), 1)

    def test_a_burst_becomes_one_frame(self):
        view = DepotDisplay("LOCAL")
        server = Depot(overseer=Mock(), worst_petition="Unused")
        frames = []

        def draw(rows):
            frames.append((time.monotonic(), view.active))
            if len(frames) == 2:
                raise RuntimeError("end of test")
            for _ in range(600):
                view.post("open", None)

        view.screen.draw = draw
        with self.assertRaises(RuntimeError):
            view.run(server, "here")
        self.assertEqual([active for _, active in frames], [0, 600])
        self.assertGreater(frames[1][0] - frames[0][0], 0.07)   # allow a coarse clock


class TranscriptTests(RoundCase):
    def run_main(self, argv):
        offer = self.start()[1]
        out = io.StringIO()
        with patch.object(TerminalApp, "find_depot", lambda _: offer), \
                patch("terminal.logging.basicConfig"), patch("terminal.logging.FileHandler"), contextlib.redirect_stdout(out):
            terminal.main(argv)
        return out.getvalue()

    AUTO = ["--name", "Ada", "--petition", "Practice text", "--rounds", "3"]

    def test_automatic_mode_keeps_every_verdict(self):
        with patch("terminal.enabled", return_value=True):
            out = self.run_main(self.AUTO)
        self.assertEqual(out.count("OFFICIAL VERDICT: GRANTED"), 3)
        self.assertNotIn("\x1b[2J", out)
        self.assertNotIn("\x1b[H", out)

    def test_plain_terminal_has_no_escape_codes(self):
        with patch.object(ui, "_USE_COLOR", True):
            out = self.run_main(self.AUTO + ["--plain"])
        self.assertEqual(out.count("OFFICIAL VERDICT: GRANTED"), 3)
        self.assertNotIn("\x1b", out)

    def test_interactive_mode_still_uses_the_display_by_default(self):
        for argv, expected in (([], True), (self.AUTO, False)):
            with self.subTest(argv=argv), patch("terminal.enabled", return_value=True), \
                    patch("terminal.TerminalApp") as app, patch("terminal.logging.basicConfig"), patch("terminal.logging.FileHandler"), \
                    contextlib.redirect_stdout(io.StringIO()):
                terminal.main(argv)
                self.assertIs(app.call_args.kwargs["visual"], expected)


class EncodingTests(RoundCase):
    def console(self, codec):
        return io.TextIOWrapper(io.BytesIO(), encoding=codec, newline="")

    def test_unsupported_characters_keep_the_column_width(self):
        board = Board("Depot", LOOPBACK, "DECIDED", "נועה", "水🍞", codes=(1, 0),
                      explanation="水 won", pair=1)
        for codec in ("ascii", "cp437", "cp1255"):
            with self.subTest(codec=codec):
                out = self.console(codec)
                screen = Screen()
                screen.dimensions = lambda: (79, 23)
                with contextlib.redirect_stdout(out):
                    screen.draw(depot_page(79, 23, board, "LOCAL"))
                shown = out.buffer.getvalue().decode(codec)
                rows = SGR.sub("", shown.replace("\x1b[K", "\n")).split("\n")
                self.assertIn("GRANTED   0x1", SGR.sub("", shown))
                self.assertIn("????", shown)
                for line in rows[1:20]:
                    self.assertEqual(width(line.split("H", 1)[1]), 79)
        self.assertEqual((board.first, board.second), ("נועה", "水🍞"))

    def test_judge_receives_the_original_text(self):
        judge = self.judge()
        text = "אני צריכה לחם 水🍞"
        app, _ = self.play(self.start(judge)[1], out=self.console("cp437"), text=text)
        self.assertTrue(app.visual)
        self.assertEqual(app.stats.wins, 1)
        self.assertEqual(judge.adjudicate.call_args[0][0], ("Ada", text))


class ContradictionTests(RoundCase):
    def test_code_wins_and_the_page_says_so(self):
        for w, caption in ((92, "May disagree with the official verdict"),
                           (68, "May disagree with the official verdict"),
                           (45, "may disagree")):
            with self.subTest(w=w):
                page = Citizen("Ada", code=0, rival="Noa", explanation="Ada wins the ration.")
                rows = terminal_page(w, 30, page, "LAB")
                shown = SGR.sub("", "\n".join(rows))
                self.assertIn("DENIED   0x0", shown)
                self.assertNotIn("GRANTED   0x1", shown)
                self.assertIn("Ada wins the ration.", shown)
                self.assertIn(caption, shown)
                self.assertLessEqual(max(map(width, rows)), w)

    def test_unavailable_message_has_no_judge_caption(self):
        page = Citizen("Ada", code=15, rival="Noa", explanation="No verdict.")
        shown = SGR.sub("", "\n".join(terminal_page(92, 30, page, "LAB")))
        self.assertIn("DEPOT MESSAGE", shown)
        self.assertNotIn("disagree", shown.lower())

    def test_complete_round_counts_the_code(self):
        judge = self.judge(1, "Petition 0 clearly deserves the ration.")
        app, out = self.play(self.start(judge)[1])
        self.assertEqual((app.stats.wins, app.stats.losses), (0, 1))
        self.assertIn("DENIED   0x0", SGR.sub("", out.getvalue()))


if __name__ == "__main__":
    unittest.main()
