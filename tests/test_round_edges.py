"""Timing, disconnection, fake rival and display tests. All connections are local."""
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config
import protocol
from depot import Depot, load_worst_petition, personalize
from overseer_client import OverseerError
from pairing import PairingCoordinator, Petition
from terminal import TerminalStats


class RoundTests(unittest.TestCase):
    def test_duplicate_submission_cannot_pair_with_itself(self):
        c = PairingCoordinator()
        p = Petition("Ada", "A")
        c.submit(p)
        with self.assertRaises(ValueError):
            c.submit(p)
        self.assertEqual(c.waiting_count(), 1)
        q = Petition("Ada", "B")
        self.assertEqual(c.submit(q), (p, q))
        with self.assertRaises(ValueError):
            c.submit(q)

    def test_dashboard_failure_does_not_block_a_verdict(self):
        broken = Mock(side_effect=UnicodeError("console problem"))
        judge = Mock()
        judge.adjudicate.return_value = (1, "Petition 1 won.")
        depot = Depot(overseer=judge, notify=broken, worst_petition="Unused")
        a, b = Petition("A", "X"), Petition("B", "Y")
        depot.judge_pair(a, b)
        self.assertTrue(a.done.is_set() and b.done.is_set())
        self.assertEqual((a.result[0], b.result[0]), (0, 1))
        self.assertEqual(depot.stats.overseer_errors, 0)

    def test_unexpected_failure_wakes_both_without_leaking_private_data(self):
        for failure in [RuntimeError("SECRET"), OverseerError("SECRET")]:
            with self.subTest(error=type(failure)):
                judge = Mock()
                judge.adjudicate.side_effect = failure
                depot = Depot(overseer=judge, worst_petition="Unused")
                a, b = Petition("A", "X"), Petition("B", "Y")
                depot.judge_pair(a, b)
                self.assertTrue(a.done.is_set() and b.done.is_set())
                self.assertEqual((a.result[0], b.result[0]), (0xF, 0xF))
                self.assertNotIn("SECRET", a.result[2])
                self.assertNotIn("SECRET", b.result[2])
                self.assertEqual(depot.stats.overseer_errors, 1)

    def test_fake_rival_can_win_or_have_a_failed_round(self):
        judge = Mock()
        judge.adjudicate.side_effect = [(1, "Petitioner 1 wins"), OverseerError("error")]
        depot = Depot(overseer=judge, worst_petition="Test rival")
        for expected in (0, 0xF):
            real = Petition("A", "X")
            fake = Petition("Fake", "Test rival", is_fake=True)
            depot.judge_pair(real, fake)
            self.assertEqual(real.result[:2], (expected, "Fake"))
            self.assertTrue(real.done.is_set())
            self.assertFalse(fake.done.is_set())
        self.assertEqual(depot.stats.snapshot()[:5], (0, 0, 0, 2, 1))

    def test_replacement_never_rewrites_a_name_twice(self):
        self.assertEqual(personalize("Petition 0 won. PETITIONER 1 lost.", "Petition 1", "Maya"),
                         "Petition 1 won. Maya lost.")
        self.assertEqual(personalize("petition 10, petition 1", "Ada", r"A\1"),
                         r"petition 10, A\1")
        text = "Petition 0 lost to petition 1."
        self.assertEqual(personalize(text, "Ada", "Ada"), text)

    def test_invalid_worst_file_and_utf8_bom(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "practice.txt"
            for bad in [None, b"\xff", b"    "]:
                if bad is not None:
                    path.write_bytes(bad)
                self.assertEqual(load_worst_petition(path), config.DEFAULT_WORST_PETITION)
            path.write_text("לחם", encoding="utf-8-sig")
            self.assertEqual(load_worst_petition(path), "לחם")

    def test_unavailable_is_its_own_outcome(self):
        stats = TerminalStats()
        for code in [0xF, 1, 0, 0xF]:
            stats.record(code, 2)
        self.assertEqual((stats.rounds, stats.wins, stats.losses, stats.unavailable), (4, 1, 1, 2))


    def test_corrupted_petition_does_not_reach_the_judge(self):
        server, client = socket.socketpair()
        judge = Mock()
        depot = Depot(overseer=judge, worst_petition="Test")
        with client, server:
            packet = protocol.pack_petition("Ada", "x")
            client.sendall(packet[:-1] + bytes([255]))
            client.settimeout(2)
            depot.handle_client(server, ("127.0.0.1", 1))
            self.assertEqual(client.recv(1), b"")
        self.assertEqual(depot.coordinator.waiting_count(), 0)
        judge.adjudicate.assert_not_called()


class TimingTests(unittest.TestCase):
    def test_both_tcp_messages_use_one_deadline_for_header_and_text(self):
        for read, raw, size in [
            (protocol.read_petition, protocol.pack_petition("A", "abc"), protocol.PETITION_HEADER_SIZE),
            (protocol.read_verdict, protocol.pack_verdict(1, "B", "abc"), protocol.VERDICT_HEADER_SIZE)
        ]:
            with self.subTest(read=read.__name__):
                stream = Mock()
                stream.recv.side_effect = [raw[:size], raw[size:size+1], raw[size+1:]]
                with patch("protocol.time.monotonic", side_effect=[0, 0, 0.4, 0.8, 1.1]):
                    with self.assertRaises(socket.timeout):
                        read(stream, timeout=1.0)
                self.assertEqual(stream.recv.call_count, 2)
                self.assertAlmostEqual(stream.settimeout.call_args[0][0], 0.2)

    def pair(self):
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        a.settimeout(3)
        b.settimeout(3)
        return a, b

    def test_left_just_before_pairing_does_not_take_another_slot(self):
        departed, old_socket = self.pair()
        departed.close()
        judge = Mock()
        judge.adjudicate.return_value = (0, "ok")
        depot = Depot(overseer=judge, worst_petition="test", wait_for_rival=0.02,
                      poll_interval=0.01)
        old = Petition("Gone", "Missing", conn=old_socket)
        depot.coordinator.submit(old)
        current, server = self.pair()
        current.sendall(protocol.pack_petition("Still here", "Hello"))
        depot.handle_client(server, ("127.0.0.1", 1))
        self.assertTrue(old.done.is_set())
        self.assertIsNone(old.result)
        self.assertEqual(protocol.read_verdict(current)[:2], (1, depot.fake_rival_name))
        judge.adjudicate.assert_called_once_with(("Still here", "Hello"),
                                                 (depot.fake_rival_name, "test"))

    def test_one_disconnect_during_judging_does_not_cancel_the_other_result(self):
        a, first_socket = self.pair()
        b, second_socket = self.pair()
        judge = Mock()

        def decide(*args):
            b.close()  # the pair is already with the judge
            return 1, "The second citizen won."

        judge.adjudicate.side_effect = decide
        depot = Depot(overseer=judge, worst_petition="Unused", poll_interval=0.02)
        entered = threading.Event()
        wait = depot.wait_for_result

        def waiting(petition):
            entered.set()
            return wait(petition)

        with patch.object(depot, "wait_for_result", waiting):
            a.sendall(protocol.pack_petition("Ada", "Water"))
            worker = threading.Thread(target=depot.handle_client,
                                      args=(first_socket, ("127.0.0.1", 1)), daemon=True)
            worker.start()
            self.assertTrue(entered.wait(2))
            b.sendall(protocol.pack_petition("Ben", "Power"))
            depot.handle_client(second_socket, ("127.0.0.1", 2))
            self.assertEqual(protocol.read_verdict(a)[:2], (0, "Ben"))
            worker.join(2)
            self.assertFalse(worker.is_alive())
        self.assertEqual(depot.stats.pairs_judged, 1)
        self.assertEqual(depot.stats.overseer_errors, 0)
        self.assertEqual(depot.stats.verdicts_sent + depot.stats.send_errors, 2)
        judge.adjudicate.assert_called_once()


if __name__ == "__main__":
    unittest.main()
