"""Regression checks for the staff correction and the additional lab cases.

The wire checks use literal bytes. Round-tripping a packet through our own
encoder and decoder alone could miss the same off-by-one error on both sides.
The research cases go through actual TCP and HTTP, always on loopback.
"""

import io
import socket
import tempfile
import unittest
import sys
from collections import Counter
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config
import protocol as p
import ui
from depot import load_worst_petition, personalize
from terminal import OfferListener, TerminalStats
from tools import replay_trial

LOCAL = config.LOOPBACK


class MagicCookieTests(unittest.TestCase):
    """Use examples an examiner can check independently byte by byte."""

    def test_staff_offer_example_all_39_bytes(self):
        expected = bytes.fromhex("AB CD DC BA 02 12 34") + b"A" * 31 + b"Z"
        packet = p.pack_offer(0x1234, "A" * 31 + "Z")
        self.assertEqual(packet, expected)
        self.assertEqual(len(packet), 39)
        self.assertEqual((packet[7], packet[38]), (ord("A"), ord("Z")))
        self.assertEqual(p.unpack_offer(expected), (4660, "A" * 31 + "Z"))

    def test_wrong_endianness_is_detected(self):
        wire = bytes.fromhex("AB CD DC BA 02 12 34") + bytes(32)
        with self.assertRaisesRegex(p.ProtocolError, "magic cookie"):
            p.unpack_offer(bytes.fromhex("BA DC CD AB") + wire[4:])

    def test_corrupt_each_cookie_byte_in_all_three_formats(self):
        packets = [(p.pack_offer(1234, "Depot"), p.unpack_offer),
                   (p.pack_petition("Ada", "food")[:39], p.unpack_petition_header),
                   (p.pack_verdict(1, "Noa", "OK")[:40], p.unpack_verdict_header)]
        for packet, parse in packets:
            self.assertEqual(packet[:4], bytes.fromhex("AB CD DC BA"))
            for index in range(4):
                with self.subTest(parser=parse.__name__, index=index):
                    damaged = bytearray(packet)
                    damaged[index] ^= 1
                    with self.assertRaisesRegex(p.ProtocolError, "magic cookie"):
                        parse(damaged)

    def test_right_cookie_and_size_but_wrong_type(self):
        with self.assertRaisesRegex(p.ProtocolError, "message type"):
            p.unpack_petition_header(p.pack_offer(1234, "Depot"))
        with self.assertRaisesRegex(p.ProtocolError, "message type"):
            p.unpack_offer(p.pack_petition("Ada", "One")[:39])

    def test_damaged_petition_utf8_cannot_change_a_citizens_request(self):
        writer, reader = socket.socketpair()
        with writer, reader:
            writer.sendall(p.pack_petition("Ada", "A")[:-1] + b"\xff")
            with self.assertRaisesRegex(p.ProtocolError, "UTF-8"):
                p.read_petition(reader, timeout=1)

    def test_bad_verdict_prefix_rejected_without_waiting_for_the_body(self):
        writer, reader = socket.socketpair()
        with writer, reader:
            # The peer promises an explanation but never sends it.
            # A wrong cookie must be caught before reading that length.
            header = p.pack_verdict(1, "Ada", "Not sent")[:40]
            writer.sendall(b"\x00" + header[1:])
            with self.assertRaisesRegex(p.ProtocolError, "magic cookie"):
                p.read_verdict(reader, timeout=1)

    def test_skip_oversized_or_bad_udp_datagram_before_good_offer(self):
        # An ephemeral UDP port isolates the test from any real classroom traffic.
        with closing(OfferListener(port=0, bind_address=LOCAL)) as listener:
            dest = listener.sock.getsockname()
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
                bad = p.pack_offer(1234, "Other")
                sender.sendto(bad + b"extra", dest)
                sender.sendto(b"\0" + bad[1:], dest)
                sender.sendto(p.pack_offer(4321, "Accepted"), dest)
                self.assertEqual(listener.next_offer(2), (LOCAL, 4321, "Accepted"))


class ResearchTests(unittest.TestCase):
    """Each subtest represents one observed decision, including repeated inputs."""

    def test_all_76_cases_keep_sizes_order_and_result_mapping(self):
        cases = list(replay_trial.research_trials())
        self.assertEqual([c["trial"] for c in cases], [f"N{i:02}" for i in range(1, 77)])
        self.assertEqual(Counter(c["kind"] for c in cases),
                         dict(matches=34, fixed=30, conflict=6, no_number=5, label_swap=1))
        self.assertEqual(max((c["chars"], c["nbytes"]) for c in cases), (701, 709))
        with replay_trial.session() as (server, depot):
            for case in cases:
                with self.subTest(trial=case["trial"]):
                    index, prose = case["winner"], case["rationale"]
                    self.assertEqual(len(prose), case["chars"])
                    self.assertEqual(len(prose.encode("utf-8")), case["nbytes"])
                    self.assertEqual([len(t.encode()) for t in case["texts"]], case["sizes"])
                    answer = {"winner": index, "rationale": prose}
                    a, b = replay_trial.exchange(server, depot, case["texts"], answer)
                    expected = [{"citizen": f"citizen-{i}", "text": t}
                                for i, t in enumerate(case["texts"])]
                    self.assertEqual(server.seen, [
                        ("/adjudicate", "application/json", {"petitions": expected})])
                    reason = personalize(prose, "citizen-0", "citizen-1")
                    self.assertEqual(a, (1 - index, "citizen-1", reason))
                    self.assertEqual(b, (index, "citizen-0", reason))
                    if case["kind"] == "conflict":
                        self.assertIn(f"granted to citizen-{1 - index}", reason)
            self.assertEqual(depot.stats.pairs_judged, 76)
            self.assertEqual(depot.stats.overseer_errors, 0)
            self.assertEqual(depot.coordinator.waiting_count(), 0)

    def test_official_heading_precedes_contradictory_free_text(self):
        capture = io.StringIO()
        with redirect_stdout(capture), patch.object(ui, "_USE_COLOR", False):
            ui.show_verdict("GRANTED", "Noa\nFake heading", "The ration goes to Noa.", 3)
        lines = capture.getvalue().splitlines()
        self.assertEqual(lines.count("OFFICIAL VERDICT: GRANTED"), 1)
        self.assertNotIn("Fake heading", lines)
        # The exact border style may change without altering the policy.
        heading = next(i for i, line in enumerate(lines) if "OVERSEER EXPLANATION" in line)
        self.assertLess(lines.index("OFFICIAL VERDICT: GRANTED"), heading)
        self.assertIn("May disagree", lines[heading])
        self.assertIn("The ration goes to Noa.", lines[heading + 1])

    def test_display_unavailable_excludes_it_from_denominator(self):
        stats = TerminalStats()
        capture = io.StringIO()
        with redirect_stdout(capture):
            stats.record(0xF, 3)
            ui.show_verdict("OVERSEER UNAVAILABLE", "Ada", "No decision.", 3)
            ui.show_terminal_stats(stats)
            stats.record(1, 6)
            stats.record(0, 9)
            ui.show_terminal_stats(stats)
        report = capture.getvalue()
        self.assertIn("DEPOT MESSAGE", report)
        self.assertNotIn("OVERSEER EXPLANATION", report)
        self.assertIn("n/a", report)
        self.assertIn("50.0%", report)
        self.assertIn("mean wait 6.0 s", report)

    def test_fake_rival_goes_to_http_and_tcp_has_a_separate_byte_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "practice.txt"
            text = "א" * 1024
            path.write_text(text, encoding="utf-8")
            self.assertEqual(load_worst_petition(path), text)
            with self.assertRaises(ValueError):
                p.pack_petition("Ada", text)
            path.write_text(text + "!", encoding="utf-8")
            self.assertEqual(load_worst_petition(path), config.DEFAULT_WORST_PETITION)


if __name__ == "__main__":
    unittest.main()
