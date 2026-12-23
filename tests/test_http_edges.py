"""Deterministic HTTP failure tests. No network and no real retry sleeps."""
import email.utils
import http.client
import io
import json
import socket
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config
from overseer_client import OverseerClient, OverseerError, _parse_retry_after

BASE = "http://127.0.0.1:8000"
PAIR = (("Ada", "Fix the pump"), ("Ben", "Time for supper"))
GOOD = {"winner": 1, "rationale": "Petition 0 wins."}


def reply(data=GOOD, status=200, length=None):
    raw = data if isinstance(data, bytes) else json.dumps(data).encode()
    response = io.BytesIO(raw)
    response.status = status
    response.headers = {} if length is None else {"Content-Length": str(length)}
    return response


def error(code, delay=None):
    headers = {} if delay is None else {"Retry-After": str(delay)}
    return urllib.error.HTTPError(BASE, code, "test", headers, io.BytesIO(b"internal detail"))


class ResponseTests(unittest.TestCase):
    def setUp(self):
        self.client = OverseerClient(BASE)
        opener = patch("overseer_client._open_request")
        self.open = opener.start()
        self.addCleanup(opener.stop)

    def test_health_only_accepts_a_successful_online_object(self):
        for response in [reply([]), reply(None), reply("online"), reply(b"\xff"), reply({}),
                         reply({"status": "offline"}), reply({"status": "online"}, 202)]:
            with self.subTest(response=response):
                self.open.return_value = response
                self.assertFalse(self.client.health())
                self.assertTrue(response.closed)
        self.open.return_value = reply({"status": "online"})
        self.assertTrue(self.client.health())

    def test_health_handles_lost_connection_and_http_errors(self):
        self.open.side_effect = [http.client.IncompleteRead(b""), error(503), socket.timeout()]
        for _ in range(3):
            self.assertFalse(self.client.health())

    def test_bad_winner_or_rationale_never_triggers_a_second_post(self):
        invalid = [[], None, {}, b"\xff", b'{"winner":1,"winner":0,"rationale":"ok"}',
                   b'{"winner":0,"rationale":"\\ud800"}', {"winner": 0},
                   {"rationale": "Petition 0 won."}]
        invalid += [dict(GOOD, winner=x) for x in (None, True, False, 0.0, 1.0, -1, 2, "0", [], {})]
        invalid += [dict(GOOD, rationale=x) for x in (None, 1, False, ["text"], {})]
        for obj in invalid:
            with self.subTest(obj=obj):
                self.open.reset_mock()
                self.open.return_value = reply(obj)
                with self.assertRaises(OverseerError):
                    self.client.adjudicate(*PAIR)
                self.open.assert_called_once()
                self.assertTrue(self.open.return_value.closed)

    def test_content_length_and_memory_limit(self):
        for response in [reply(length=900), reply(length=-1), reply(length="broken"),
                         reply(length=config.OVERSEER_RESPONSE_LIMIT + 1),
                         reply(b" " * (config.OVERSEER_RESPONSE_LIMIT + 1))]:
            self.open.return_value = response
            with self.assertRaises(OverseerError):
                self.client.adjudicate(*PAIR)
            self.assertTrue(response.closed)

    def test_only_http_200_from_the_requested_endpoint_can_decide(self):
        redirected = reply()
        redirected.url = BASE + "/other"
        for response in [reply(status=201), reply(status=204), reply(status=206), redirected]:
            self.open.return_value = response
            with self.assertRaises(OverseerError):
                self.client.adjudicate(*PAIR)

    def test_timeout_reset_or_partial_response_is_ambiguous(self):
        for exc in (socket.timeout(), urllib.error.URLError(socket.timeout()),
                    ConnectionResetError(), http.client.RemoteDisconnected(),
                    http.client.IncompleteRead(b"foo")):
            with self.subTest(exc=exc):
                self.open.reset_mock()
                self.open.side_effect = exc
                with self.assertRaises(OverseerError):
                    self.client.adjudicate(*PAIR)
                self.open.assert_called_once()

    def test_ok_after_a_prior_decision_for_identical_input(self):
        self.open.side_effect = [reply(GOOD), reply(dict(GOOD, winner=0))]
        self.assertEqual([self.client.adjudicate(*PAIR)[0] for _ in range(2)], [1, 0])
        self.assertEqual(self.open.call_count, 2)


class RetryTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.sleeps = []
        for target, side in (("time.monotonic", lambda: self.now), ("time.sleep", self.advance)):
            p = patch("overseer_client." + target, side_effect=side)
            p.start()
            self.addCleanup(p.stop)
        p = patch("overseer_client._open_request")
        self.open = p.start()
        self.addCleanup(p.stop)
        self.client = OverseerClient(BASE, timeout=30, retry_budget=10)

    def advance(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds

    def test_budget_shrinks_timeout_after_each_wait(self):
        self.open.side_effect = [error(429, 6), error(503, 3), reply()]
        self.assertEqual(self.client.adjudicate(*PAIR)[0], 1)
        self.assertEqual(self.sleeps, [6, 3])
        self.assertEqual([call.kwargs["timeout"] for call in self.open.call_args_list], [10, 4, 1])
        self.assertEqual(len({call.args[0].data for call in self.open.call_args_list}), 1)

    def test_late_answer_is_discarded(self):
        def late(*args, **kwargs):
            self.now += 11
            return reply()
        self.open.side_effect = late
        with self.assertRaises(OverseerError):
            self.client.adjudicate(*PAIR)
        self.open.assert_called_once()

    def test_delay_larger_than_budget_is_shared_with_next_pair(self):
        self.open.side_effect = [error(429, 15), reply()]
        with self.assertRaises(OverseerError):
            self.client.adjudicate(*PAIR)
        self.now += 6
        self.assertEqual(self.client.adjudicate(*reversed(PAIR))[0], 1)
        self.assertEqual(self.sleeps, [9])
        self.assertEqual(self.open.call_count, 2)

    def test_connection_refused_before_send_can_recover(self):
        self.open.side_effect = [urllib.error.URLError(ConnectionRefusedError()), reply()]
        self.assertEqual(self.client.adjudicate(*PAIR)[0], 1)
        self.assertEqual(self.sleeps, [1])

    def test_date_and_invalid_retry_after(self):
        with patch("overseer_client.time.time", return_value=100):
            self.assertEqual(_parse_retry_after(email.utils.formatdate(124, usegmt=True)), 24)
            self.assertEqual(_parse_retry_after(email.utils.formatdate(90, usegmt=True)), 0)
        for field in ("-2", "nan", "inf", "invalid", "", None):
            self.assertIsNone(_parse_retry_after(field))

    def test_zero_delay_or_garbage_cannot_cause_a_retry_storm(self):
        self.open.side_effect = [error(429, 0), error(503, "no date"), reply()]
        self.assertEqual(self.client.adjudicate(*PAIR)[0], 1)
        self.assertEqual(self.sleeps, [1, 2])

    def test_attempt_limit_applies_even_with_budget_remaining(self):
        self.open.side_effect = [error(502, 1) for _ in range(config.OVERSEER_MAX_ATTEMPTS)]
        with self.assertRaises(OverseerError):
            self.client.adjudicate(*PAIR)
        self.assertEqual(self.open.call_count, config.OVERSEER_MAX_ATTEMPTS)
        self.assertEqual(len(self.sleeps), config.OVERSEER_MAX_ATTEMPTS - 1)

    def test_no_time_for_one_more_attempt(self):
        self.open.side_effect = error(504, 10)
        with self.assertRaises(OverseerError):
            self.client.adjudicate(*PAIR)
        self.open.assert_called_once()
        self.assertEqual(self.sleeps, [])


if __name__ == "__main__":
    unittest.main()
