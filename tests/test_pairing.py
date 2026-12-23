"""
Unit tests for pairing.py - the waiting list and the winner rule.
No network needed:  python3 -m unittest discover -s tests -v
"""

import os
import sys
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from pairing import (CANCELLED, JUDGING, WAITING,  # noqa: E402
                     Petition, PairingCoordinator)


class TestBasicPairing(unittest.TestCase):
    def test_first_waits_second_pairs_fifo(self):
        c = PairingCoordinator()
        a, b, d = Petition("A", "a"), Petition("B", "b"), Petition("D", "d")
        self.assertIsNone(c.submit(a))
        self.assertEqual(a.state, WAITING)
        self.assertEqual(c.submit(b), (a, b))          # older one first
        self.assertEqual((a.state, b.state), (JUDGING, JUDGING))
        self.assertIsNone(c.submit(d))
        self.assertEqual(c.waiting_count(), 1)

    def test_same_name_are_different_petitions(self):
        c = PairingCoordinator()
        n1, n2 = Petition("נועה", "x"), Petition("נועה", "y")
        self.assertIsNone(c.submit(n1))
        self.assertEqual(c.submit(n2), (n1, n2))

    def test_claim_after_pairing_fails(self):
        c = PairingCoordinator()
        a, b = Petition("A", "a"), Petition("B", "b")
        c.submit(a)
        c.submit(b)
        self.assertFalse(c.claim_for_fake(a))           # B's thread won

    def test_claim_while_waiting_succeeds_once(self):
        c = PairingCoordinator()
        a = Petition("A", "a")
        c.submit(a)
        self.assertTrue(c.claim_for_fake(a))
        self.assertFalse(c.claim_for_fake(a))
        self.assertEqual(c.waiting_count(), 0)

    def test_cancel(self):
        c = PairingCoordinator()
        a, b = Petition("A", "a"), Petition("B", "b")
        c.submit(a)
        self.assertTrue(c.cancel(a))
        self.assertEqual(a.state, CANCELLED)
        self.assertIsNone(c.submit(b))                  # B does not pair with a dead A
        self.assertFalse(c.cancel(a))


class TestRaces(unittest.TestCase):
    """Many threads at once. A petition must never be in two pairs."""

    def test_many_submitters(self):
        for _ in range(50):
            c = PairingCoordinator()
            petitions = [Petition(f"P{i}", "x") for i in range(40)]
            pairs, lock = [], threading.Lock()
            start = threading.Barrier(len(petitions))

            def go(p):
                start.wait()                            # all start together
                pair = c.submit(p)
                if pair:
                    with lock:
                        pairs.append(pair)

            threads = [threading.Thread(target=go, args=(p,)) for p in petitions]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            members = [p for pair in pairs for p in pair]
            self.assertEqual(len(members), len(set(map(id, members))))   # no duplicates
            self.assertEqual(len(members) + c.waiting_count(), len(petitions))

    def test_timer_vs_arriving_rival(self):
        """The timer claim and a new rival race for the same waiting petition."""
        for _ in range(500):
            c = PairingCoordinator()
            a, b = Petition("A", "a"), Petition("B", "b")
            c.submit(a)
            outcome = {}
            start = threading.Barrier(2)

            def timer():
                start.wait()
                outcome["claimed"] = c.claim_for_fake(a)

            def rival():
                start.wait()
                outcome["pair"] = c.submit(b)

            ts = [threading.Thread(target=timer), threading.Thread(target=rival)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
            # exactly one of them got A
            got_a = int(outcome["claimed"]) + int(outcome["pair"] is not None)
            self.assertEqual(got_a, 1)
            if outcome["claimed"]:
                self.assertEqual(b.state, WAITING)      # B waits for someone else


if __name__ == "__main__":
    unittest.main()
