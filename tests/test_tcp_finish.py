"""A TCP FIN closes one direction. Exercise both policies on local TCP sockets.

The short fake-rival timer below is injected into a test instance only.
Events and socket readiness, rather than guesses about scheduling, order
the first arrival, a FIN and the second arrival.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
import select
import socket
import sys
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config
import depot
import protocol


class TCPFinish(unittest.TestCase):
    """Use the actual packet reader, FIFO and two independent reply sockets."""

    def setUp(self):
        self.queued = threading.Event()
        self.judge = Mock()
        self.judge.adjudicate.return_value = (0, "Petition 0 won.")
        self.server = depot.Depot(overseer=self.judge, worst_petition="Practice",
                                  poll_interval=0.02, wait_for_rival=5,
                                  notify=self.note)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.workers = self.stack.enter_context(ThreadPoolExecutor(max_workers=2))
        # Stop handlers and close their sockets before joining the workers,
        # even if an assertion fails while the first user is still waiting.
        self.clients = []
        for _ in range(2):
            with socket.socket() as listener:
                listener.bind((config.LOOPBACK, 0))
                listener.listen()
                listener.settimeout(3)
                client = socket.create_connection(listener.getsockname(), timeout=3)
                self.stack.enter_context(client)
                accepted, address = listener.accept()
                self.stack.enter_context(accepted)
                self.clients.append((client, accepted, address))
        self.stack.callback(self.server.stop)

    def note(self, event, value):
        """The notification is sent only after submit has released the FIFO lock."""
        if event == "queued":
            self.queued.set()

    def send(self, index, frame, finish=False):
        """Send a real FIN after the given bytes while retaining the read side."""
        client, peer, address = self.clients[index]
        client.sendall(frame)
        if finish:
            client.shutdown(socket.SHUT_WR)
        return self.workers.submit(self.server.handle_client, peer, address)

    def test_default_fin_frees_the_slot_without_judging(self):
        future = self.send(0, protocol.pack_petition("Ada", "Food"), finish=True)
        self.assertTrue(self.queued.wait(2))
        future.result(timeout=3)
        self.assertEqual(self.clients[0][0].recv(1), b"")
        self.assertEqual(self.server.coordinator.waiting_count(), 0)
        self.judge.adjudicate.assert_not_called()

    def test_compatibility_after_poll_and_just_before_pairing(self):
        self.server.allow_half_close = True
        polled = threading.Event()
        check = depot._peer_closed

        def observed(conn, allow_half_close=False):
            cancelled = check(conn, allow_half_close)
            if select.select([conn], [], [], 0)[0]:
                polled.set()
            return cancelled

        with patch("depot._peer_closed", side_effect=observed) as checks:
            first = self.send(0, protocol.pack_petition("עדה", "לחם🍞"), finish=True)
            self.assertTrue(polled.wait(2))
            self.assertEqual(self.server.coordinator.waiting_count(), 1)
            second = self.send(1, protocol.pack_petition("Noa", "Water"), finish=True)
            first.result(timeout=3)
            second.result(timeout=3)
            self.assertGreaterEqual(checks.call_count, 2)
        a, b = [protocol.read_verdict(client) for client, _, _ in self.clients]
        self.assertEqual(a[:2], (1, "Noa"))
        self.assertEqual(b[:2], (0, "עדה"))
        self.judge.adjudicate.assert_called_once_with(("עדה", "לחם🍞"), ("Noa", "Water"))
        self.assertEqual(self.server.stats.snapshot()[:5], (2, 2, 0, 1, 0))

    def test_compatibility_solo_can_lose_to_the_fake(self):
        self.server.allow_half_close = True
        self.server.wait_for_rival = 0.04
        self.judge.adjudicate.return_value = (1, "Petition 1 won.")
        self.send(0, protocol.pack_petition("Ada", "x"), finish=True).result(timeout=3)
        reply = protocol.read_verdict(self.clients[0][0])
        self.assertEqual(reply[:2], (0, self.server.fake_rival_name))
        self.judge.adjudicate.assert_called_once_with(
            ("Ada", "x"), (self.server.fake_rival_name, "Practice"))

    def test_partial_header_and_partial_utf8_body_never_enter_the_fifo(self):
        self.server.allow_half_close = True
        frame = protocol.pack_petition("Ada", "🍞")
        # Older suites mute logging at process level. Check the warning
        # calls and actual TCP outcome independently of the log handlers.
        with patch.object(depot.log, "warning") as warning:
            for index, partial in enumerate((frame[:7], frame[:-1])):
                self.send(index, partial, finish=True).result(timeout=3)
                self.assertEqual(self.clients[index][0].recv(1), b"")
        self.assertEqual(warning.call_count, 2)
        self.assertFalse(self.queued.is_set())
        self.assertEqual(self.server.stats.terminals_served, 0)
        self.judge.adjudicate.assert_not_called()

    def test_reset_is_never_treated_as_a_clean_half_close(self):
        # The timing of a real RST depends on the OS. Inject the socket
        # error directly, independently of FIN delivery in the TCP tests.
        conn = Mock()
        conn.recv.side_effect = ConnectionResetError()
        with patch("depot.select.select", return_value=([conn], [], [])):
            for mode in (False, True):
                self.assertTrue(depot._peer_closed(conn, allow_half_close=mode))

    def test_peek_never_consumes_a_byte(self):
        client, peer, _ = self.clients[0]
        client.sendall(b"x")
        self.assertTrue(select.select([peer], [], [], 2)[0])
        self.assertFalse(depot._peer_closed(peer))
        self.assertFalse(depot._peer_closed(peer, allow_half_close=True))
        self.assertEqual(peer.recv(1), b"x")

    def test_first_client_can_finish_sending_during_http(self):
        self.server.allow_half_close = True
        a, b = [client for client, _, _ in self.clients]

        def decide(*args):
            a.shutdown(socket.SHUT_WR)
            return 1, "Petition 0 wins."  # Deliberately inconsistent prose.

        self.judge.adjudicate.side_effect = decide
        first = self.send(0, protocol.pack_petition("Ada", "One"))
        self.assertTrue(self.queued.wait(2))
        second = self.send(1, protocol.pack_petition("Noa", "Two"))
        first.result(timeout=3)
        second.result(timeout=3)
        self.assertEqual(protocol.read_verdict(a)[:2], (0, "Noa"))
        self.assertEqual(protocol.read_verdict(b)[:2], (1, "Ada"))
        self.judge.adjudicate.assert_called_once()


if __name__ == "__main__":
    unittest.main()
