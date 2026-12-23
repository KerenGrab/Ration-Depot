"""Local HTTP tests that need real waiting, simultaneous clients or partial reads.

A server on a free loopback port controls when a response becomes visible.
The events establish order so we can check concurrency without assuming
which thread the operating system will run first.
"""

import json
import threading
import time
import unittest
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import LOOPBACK
from depot import Depot
from overseer_client import OverseerClient, OverseerError
from terminal import Offer, exchange_petition
from tools.fake_overseer import start_in_thread

PAIR = (("Ada", "One"), ("Noa", "Two"))
ANSWER = b'{"winner": 0, "rationale": "A local decision."}'


class RecordingHandler(BaseHTTPRequestHandler):
    """Record the exact order at the judge, then execute the current test scenario."""

    def log_message(self, *args):
        """Keep routine requests out of the test runner output."""

    def do_POST(self):
        """Reserve a sequence number, releasing the lock before any wait."""
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with self.server.lock:
            self.server.calls.append((time.monotonic(), data))
            number = len(self.server.calls)
        try:
            self.server.scenario(self, number)
        except OSError:
            # A deadline test deliberately lets the client close first.
            return

    def reply(self, code=200, body=ANSWER, headers=()):
        """Allow the caller to exercise HTTP errors as well as successful replies."""
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        for key, value in headers:
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)


class SharedJudgeTests(unittest.TestCase):
    def serve(self, scenario):
        """Register cleanup before starting a server, even if an assertion fails."""
        server = ThreadingHTTPServer((LOOPBACK, 0), RecordingHandler)
        server.calls = []
        server.lock = threading.Lock()
        server.scenario = scenario
        self.addCleanup(server.server_close)
        worker = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(server.shutdown)
        return server, f"http://{LOOPBACK}:{server.server_port}"

    def test_many_pairs_share_a_429_and_only_one_resumes_first(self):
        paused = threading.Event()
        probe = threading.Event()
        extra = threading.Event()
        release = threading.Event()

        class ObservedClient(OverseerClient):
            def _finish_attempt(self, was_probe, pause_until):
                # Start the next two pairs only after the shared pause is in force.
                super()._finish_attempt(was_probe, pause_until)
                if pause_until:
                    paused.set()

        def respond(handler, number):
            if number == 1:
                handler.reply(429, body=b"", headers=(("Retry-After", "1"),))
                return
            if number == 2:
                probe.set()
                release.wait(3)
            else:
                extra.set()
            handler.reply()

        server, url = self.serve(respond)
        client = ObservedClient(url, timeout=4, retry_budget=6)
        with ThreadPoolExecutor(max_workers=3) as pool:
            first = pool.submit(client.adjudicate, *PAIR)
            self.assertTrue(paused.wait(2))
            others = [pool.submit(client.adjudicate, (name, "Three"), PAIR[1])
                      for name in ("Ben", "Cal")]
            try:
                self.assertTrue(probe.wait(3))
                self.assertFalse(extra.wait(0.12), "another pair joined the probe")
            finally:
                release.set()
            for job in [first] + others:
                self.assertEqual(job.result(timeout=5), (0, "A local decision."))
        self.assertEqual(len(server.calls), 4)
        self.assertGreaterEqual(server.calls[1][0] - server.calls[0][0], 1)
        names = Counter(data["petitions"][0]["citizen"] for _, data in server.calls)
        self.assertEqual(names, {"Ada": 2, "Ben": 1, "Cal": 1})

    def test_malformed_probe_releases_other_pairs(self):
        def respond(handler, number):
            if number == 1:
                handler.reply(429, body=b"")
            elif number == 2:
                handler.reply(body=b"invalid")
            else:
                handler.reply()

        server, url = self.serve(respond)
        client = OverseerClient(url, default_delay=0.02, retry_budget=2)
        with self.assertRaises(OverseerError):
            client.adjudicate(*PAIR)
        self.assertEqual(client.adjudicate(*PAIR)[0], 0)
        self.assertEqual(len(server.calls), 3)

    def test_header_and_body_share_one_deadline(self):
        def respond(handler, number):
            # Two delays shorter than the timeout would both succeed if
            # the clock started over on every read. The total must fail.
            time.sleep(0.35)
            handler.send_response(200)
            handler.send_header("Content-Length", str(len(ANSWER)))
            handler.end_headers()
            time.sleep(0.35)
            handler.wfile.write(ANSWER)

        server, url = self.serve(respond)
        client = OverseerClient(url, timeout=0.5, retry_budget=3)
        with self.assertRaises(OverseerError):
            client.adjudicate(*PAIR)
        self.assertEqual(len(server.calls), 1)

    def test_json_without_a_length_cannot_use_timeout_as_eof(self):
        release = threading.Event()

        def respond(handler, number):
            handler.send_response(200)
            handler.end_headers()
            handler.wfile.write(ANSWER)
            release.wait(2)  # JSON prefix looks complete, but no final EOF yet

        server, url = self.serve(respond)
        client = OverseerClient(url, timeout=0.25, retry_budget=3)
        try:
            with self.assertRaises(OverseerError):
                client.adjudicate(*PAIR)
        finally:
            release.set()
        self.assertEqual(len(server.calls), 1)

    def test_cannot_accept_ambiguous_http_framing(self):
        def respond(handler, number):
            # A valid-looking JSON body must still have one clear boundary.
            field = (("Content-Length", str(len(ANSWER))) if number == 1
                     else ("Transfer-Encoding", "chunked"))
            handler.reply(headers=(field,))

        server, url = self.serve(respond)
        client = OverseerClient(url, timeout=1, retry_budget=2)
        for _ in range(2):
            with self.assertRaises(OverseerError):
                client.adjudicate(*PAIR)
        self.assertEqual(len(server.calls), 2)

    def test_do_not_follow_a_redirect_with_a_petition(self):
        def respond(handler, number):
            handler.reply(307, body=b"", headers=(("Location", "/another-path"),))

        server, url = self.serve(respond)
        with self.assertRaises(OverseerError):
            OverseerClient(url).adjudicate(*PAIR)
        self.assertEqual(len(server.calls), 1)

    def test_eight_terminals_get_four_independent_pair_results(self):
        server, url = start_in_thread("slow", delay=0.1)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        client = OverseerClient(url, timeout=3, retry_budget=5)
        depot = Depot(bind_address=LOOPBACK, broadcast_address=LOOPBACK,
                      overseer=client, worst_petition="Unused")
        self.addCleanup(depot.stop)
        depot.start()
        offer = Offer(LOOPBACK, depot.tcp_port, depot.name)
        names = [f"Test-{i}" for i in range(8)]
        with ThreadPoolExecutor(max_workers=len(names)) as pool:
            jobs = {name: pool.submit(exchange_petition, offer, name, "x" * (i + 1),
                                      verdict_timeout=6) for i, name in enumerate(names)}
            replies = {name: job.result() for name, job in jobs.items()}
        # Different scheduling can produce different pairs. Each citizen
        # must still have exactly one reciprocal rival and the correct role.
        for name, (code, rival, message) in replies.items():
            self.assertNotEqual(name, rival)
            self.assertEqual(code, int(names.index(name) > names.index(rival)))
            self.assertEqual(replies[rival], (1 - code, name, message))
        self.assertEqual(server.requests, 4)
        self.assertEqual(depot.stats.pairs_judged, 4)
        self.assertEqual(depot.coordinator.waiting_count(), 0)


if __name__ == "__main__":
    unittest.main()
