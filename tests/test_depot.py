"""
Integration tests: a real Depot (real TCP and UDP sockets on this computer)
against the fake Overseer. Terminals are simulated with raw sockets, so we can
also misbehave on purpose (half packets, early disconnects).

Short timeouts are used here ONLY to keep the tests fast; in the real Depot
WAIT_FOR_RIVAL is 30 seconds, as the spec requires.
"""

import os
import socket
import sys
import threading
import time
import logging
import unittest

logging.disable(logging.CRITICAL)   # keep test output readable; logs are tested by behaviour
ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import fake_overseer  # noqa: E402
import protocol as p  # noqa: E402
from depot import Depot, personalize  # noqa: E402
from overseer_client import OverseerClient  # noqa: E402
from terminal import OfferListener, exchange_petition  # noqa: E402


class DepotTestCase(unittest.TestCase):
    def make_depot(self, mode="ok", wait_for_rival=1.0, budget=3.0, **overseer_kw):
        server, url = fake_overseer.start_in_thread(mode, **overseer_kw)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.overseer_server = server
        depot = Depot(name="TestDepot", bind_address="127.0.0.1", broadcast_address="127.0.0.1",
                      overseer=OverseerClient(url, timeout=3.0, retry_budget=budget,
                                              default_delay=0.2),
                      wait_for_rival=wait_for_rival, poll_interval=0.2,
                      read_timeout=1.0, worst_petition="I want food. Reasons: none.")
        depot.start()
        self.addCleanup(depot.stop)
        return depot

    def send_petition(self, depot, name, text):
        s = socket.create_connection(("127.0.0.1", depot.tcp_port), timeout=10)
        s.sendall(p.pack_petition(name, text))
        return s

    def verdict_in_thread(self, depot, name, text, results):
        def run():
            s = self.send_petition(depot, name, text)
            try:
                results[name] = p.read_verdict(s)
            finally:
                s.close()
        t = threading.Thread(target=run)
        t.start()
        return t


class TestHappyPath(DepotTestCase):
    def test_two_terminals_get_opposite_verdicts(self):
        depot = self.make_depot()
        results = {}
        t1 = self.verdict_in_thread(depot, "Ada", "I repaired the router in Sector 7.", results)
        time.sleep(0.1)                                 # Ada arrives first
        t2 = self.verdict_in_thread(depot, "Boris", "Food.", results)
        t1.join(5)
        t2.join(5)
        self.assertEqual(results["Ada"][:2], (p.RESULT_GRANTED, "Boris"))
        self.assertEqual(results["Boris"][:2], (p.RESULT_DENIED, "Ada"))
        self.assertIn("Ada", results["Ada"][2])         # names instead of "petition 0"
        self.assertNotIn("etition 0", results["Ada"][2])
        self.assertEqual(depot.stats.pairs_judged, 1)

    def test_fake_rival_after_waiting(self):
        depot = self.make_depot(wait_for_rival=1.0)
        results = {}
        t0 = time.monotonic()
        self.verdict_in_thread(depot, "Ada", "A long and convincing petition.", results).join(5)
        self.assertGreaterEqual(time.monotonic() - t0, 1.0)
        self.assertEqual(results["Ada"][:2], (p.RESULT_GRANTED, "Comrade Nobody"))

    def test_judging_does_not_block_new_terminals(self):
        """4 Terminals, Overseer takes 1.5s: two pairs are judged in parallel."""
        depot = self.make_depot(mode="slow", delay=1.5)
        results = {}
        t0 = time.monotonic()
        threads = []
        for i in range(4):
            threads.append(self.verdict_in_thread(depot, f"C{i}", "x" * (i + 1), results))
            time.sleep(0.05)
        for t in threads:
            t.join(10)
        self.assertEqual(len(results), 4)
        self.assertLess(time.monotonic() - t0, 2.8)     # not 3.0+ (serial)


class TestFailures(DepotTestCase):
    def test_overseer_error_gives_0xF(self):
        depot = self.make_depot(mode="error", budget=1.0)
        results = {}
        a = self.verdict_in_thread(depot, "Ada", "please", results)
        time.sleep(0.1)
        b = self.verdict_in_thread(depot, "Boris", "please", results)
        a.join(5)
        b.join(5)
        for name in ("Ada", "Boris"):
            self.assertEqual(results[name][0], p.RESULT_OVERSEER_UNAVAILABLE)
        self.assertEqual(depot.stats.overseer_errors, 1)

    def test_half_petition_then_disconnect(self):
        depot = self.make_depot()
        s = socket.create_connection(("127.0.0.1", depot.tcp_port))
        s.sendall(p.pack_petition("Ghost", "boo")[:20])
        s.close()
        time.sleep(0.3)
        self.assertEqual(depot.coordinator.waiting_count(), 0)
        results = {}                                    # the Depot still works
        a = self.verdict_in_thread(depot, "Ada", "please", results)
        time.sleep(0.1)
        self.verdict_in_thread(depot, "Boris", "please", results).join(5)
        a.join(5)
        self.assertEqual(len(results), 2)

    def test_bad_magic_cookie(self):
        depot = self.make_depot()
        s = socket.create_connection(("127.0.0.1", depot.tcp_port))
        s.sendall(b"\x00" * 50)
        s.settimeout(2)
        # The Depot read the 39-byte header, rejected it and closed. 11 bytes it
        # never read are still in its buffer, so its OS answers with RST instead
        # of a normal FIN. Either way: no verdict, connection gone.
        try:
            self.assertEqual(s.recv(10), b"")
        except ConnectionResetError:
            pass
        s.close()
        self.assertEqual(depot.coordinator.waiting_count(), 0)

    def test_silent_terminal_times_out(self):
        depot = self.make_depot()                       # read_timeout = 1s
        s = socket.create_connection(("127.0.0.1", depot.tcp_port))
        s.settimeout(3)
        self.assertEqual(s.recv(10), b"")               # closed after ~1s
        s.close()

    def test_disconnect_while_waiting_is_cancelled(self):
        depot = self.make_depot(wait_for_rival=3.0)
        s = self.send_petition(depot, "Ghost", "I will leave")
        time.sleep(0.3)
        self.assertEqual(depot.coordinator.waiting_count(), 1)
        s.close()                                       # FIN while waiting
        time.sleep(0.6)                                 # > poll_interval
        self.assertEqual(depot.coordinator.waiting_count(), 0)
        # A new citizen must NOT be paired with the ghost: gets a fake rival.
        results = {}
        self.verdict_in_thread(depot, "Ada", "a long petition text", results).join(6)
        self.assertEqual(results["Ada"][1], "Comrade Nobody")
        self.assertEqual(self.overseer_server.requests, 1)   # no wasted request


class TestDiscovery(DepotTestCase):
    def test_terminal_finds_depot_and_gets_verdict(self):
        depot = self.make_depot(wait_for_rival=1.0)
        # Only this local Depot may participate in an automated test.
        listener = OfferListener(bind_address="127.0.0.1")
        try:
            offer = listener.next_offer(timeout=3)
        finally:
            listener.close()
        self.assertIsNotNone(offer)
        self.assertEqual((offer.ip, offer.port, offer.name), ("127.0.0.1", depot.tcp_port, "TestDepot"))
        result, rival, _ = exchange_petition(offer, "נועה", "אני מתקנת את הנתב בסקטור 7")
        self.assertEqual(rival, "Comrade Nobody")
        self.assertIn(result, (p.RESULT_GRANTED, p.RESULT_DENIED))


class TestPersonalize(unittest.TestCase):
    def test_names_replace_numbers(self):
        text = "Petition 0 repaired the router; petition 1 only asked."
        self.assertEqual(personalize(text, "Ada", "Boris"),
                         "Ada repaired the router; Boris only asked.")


if __name__ == "__main__":
    unittest.main()
