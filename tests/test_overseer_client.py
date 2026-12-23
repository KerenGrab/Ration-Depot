"""
Tests for overseer_client.py against the fake Overseer (tools/fake_overseer.py).
Runs at home; no lab needed.
"""

import os
import socket
import sys
import time
import logging
import unittest

logging.disable(logging.CRITICAL)   # keep test output readable; logs are tested by behaviour
ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import fake_overseer  # noqa: E402
from overseer_client import OverseerClient, OverseerError  # noqa: E402

A = ("Ada", "I repaired the router in Sector 7 last night.")
B = ("Boris", "Give me food now.")


def client(url, budget=5.0):
    return OverseerClient(url, timeout=3.0, retry_budget=budget,
                          default_delay=0.2, max_delay=2.0)


class TestOverseerClient(unittest.TestCase):
    def start(self, mode, **kw):
        server, url = fake_overseer.start_in_thread(mode, **kw)
        self.addCleanup(server.server_close)   # runs second (cleanups are LIFO)
        self.addCleanup(server.shutdown)       # runs first: stop serve_forever
        return server, url

    def test_ok_and_health(self):
        _, url = self.start("ok")
        c = client(url)
        self.assertTrue(c.health())
        winner, rationale = c.adjudicate(A, B)
        self.assertEqual(winner, 0)                     # the longer petition
        self.assertIn("Petition 0", rationale)

    def test_rate_limit_respects_retry_after(self):
        server, url = self.start("ratelimit", fail=2, retry_after=1)
        t0 = time.monotonic()
        winner, _ = client(url).adjudicate(A, B)
        self.assertEqual(winner, 0)
        self.assertEqual(server.requests, 3)            # two 429s, then success
        self.assertGreaterEqual(time.monotonic() - t0, 2.0)   # waited 1s twice

    def test_retry_after_longer_than_our_cap_is_obeyed(self):
        """Retry-After 3s with our own backoff cap at 1s: we must wait 3s."""
        server, url = self.start("ratelimit", fail=1, retry_after=3)
        c = OverseerClient(url, timeout=3.0, retry_budget=10.0,
                           default_delay=0.2, max_delay=1.0)
        t0 = time.monotonic()
        c.adjudicate(A, B)
        self.assertGreaterEqual(time.monotonic() - t0, 3.0)
        self.assertEqual(server.requests, 2)

    def test_retry_after_beyond_budget_gives_up_at_once(self):
        """Asked to wait 30s but our budget is 5s: give up now, do not retry early."""
        server, url = self.start("ratelimit", fail=1, retry_after=30)
        t0 = time.monotonic()
        with self.assertRaises(OverseerError) as cm:
            client(url, budget=5.0).adjudicate(A, B)
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertEqual(server.requests, 1)
        self.assertIn("more than our retry budget", str(cm.exception))

    def test_flaky_503_then_ok(self):
        server, url = self.start("flaky", fail=1, retry_after=1)
        client(url).adjudicate(A, B)
        self.assertEqual(server.requests, 2)

    def test_500_until_budget_runs_out(self):
        _, url = self.start("error")
        t0 = time.monotonic()
        with self.assertRaises(OverseerError) as cm:
            client(url, budget=2.0).adjudicate(A, B)
        self.assertIn("500", str(cm.exception))
        self.assertLess(time.monotonic() - t0, 4.0)

    def test_bad_json_is_final(self):
        server, url = self.start("badjson")
        with self.assertRaises(OverseerError):
            client(url).adjudicate(A, B)
        self.assertEqual(server.requests, 1)            # not retried

    def test_400_is_not_retried(self):
        server, url = self.start("ok")
        with self.assertRaises(OverseerError) as cm:
            client(url).adjudicate(A, ("Boris", ""))    # empty text is invalid
        self.assertIn("400", str(cm.exception))
        self.assertEqual(server.requests, 1)

    def test_overseer_down(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))                        # a port nobody listens on
        port = s.getsockname()[1]
        s.close()
        c = client(f"http://127.0.0.1:{port}", budget=1.5)
        self.assertFalse(c.health())
        with self.assertRaises(OverseerError) as cm:
            c.adjudicate(A, B)
        self.assertIn("network error", str(cm.exception))

    def test_slow_overseer_times_out(self):
        _, url = self.start("slow", delay=3.0)
        c = OverseerClient(url, timeout=0.5, retry_budget=1.0, default_delay=0.2)
        with self.assertRaises(OverseerError):
            c.adjudicate(A, B)


if __name__ == "__main__":
    unittest.main()
