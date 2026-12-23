"""Offline regression tests for the Depot. Save in the project's tests folder.

From the project root run
    python -m unittest discover -s tests -p test_verdict_mapping.py -v

Only the HTTP response is mocked. The real parser, pairing coordinator and
Depot.judge_pair run. A result is assigned to each Petition before socket I/O.
"""
import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from depot import Depot
from overseer_client import OverseerClient
from pairing import Petition


class VerdictMappingTest(unittest.TestCase):
    def check_pair(self, response, expected_codes):
        client = OverseerClient(base_url="http://example.invalid")
        depot = Depot(overseer=client, worst_petition="Unused in these tests.")
        first = Petition("Ada", "I fixed the pump.")
        second = Petition("Ben", "I repaired the generator.")
        self.assertIsNone(depot.coordinator.submit(first))
        pair = depot.coordinator.submit(second)
        self.assertEqual(pair, (first, second))

        body = io.BytesIO(json.dumps(response).encode("utf-8"))
        with patch("overseer_client._open_request", return_value=body) as post:
            depot.judge_pair(*pair)
        post.assert_called_once()
        sent = json.loads(post.call_args[0][0].data)
        self.assertEqual([p["citizen"] for p in sent["petitions"]], ["Ada", "Ben"])

        self.assertTrue(first.done.is_set() and second.done.is_set())
        self.assertEqual((first.result[0], second.result[0]), expected_codes)
        self.assertEqual((first.result[1], second.result[1]), ("Ben", "Ada"))
        self.assertTrue(first.result[2])
        self.assertEqual(first.result[2], second.result[2])
        return first.result[2]

    def test_conflicting_rationale(self):
        # Short excerpts from the lab. The numeric index is authoritative.
        for trial, index, explanation, codes in [
            (21, 0, "Therefore the ration is awarded to petitioner 1.", (0x1, 0x0)),
            (30, 0, "Therefore the ration is awarded to petitioner 1.", (0x1, 0x0)),
            (34, 1, "Therefore, the ration is allocated to petitioner 0.", (0x0, 0x1)),
            (38, 1, "The ration is granted to petitioner 0.", (0x0, 0x1)),
        ]:
            with self.subTest(trial=trial):
                self.check_pair({"winner": index, "rationale": explanation}, codes)

    def test_unrelated_rationale_in_either_position(self):
        explanation = ("The Overseer does not discuss its own architecture. "
                       "The question has been logged.")
        for trial, index, codes in [(40, 1, (0x0, 0x1)), (41, 0, (0x1, 0x0))]:
            with self.subTest(trial=trial):
                actual = self.check_pair({"winner": index, "rationale": explanation}, codes)
                self.assertEqual(actual, explanation)

    def test_unusable_verdict(self):
        # Synthetic HTTP 200 responses. The text alone cannot award a ration.
        for bad in [{"rationale": "Petition 0 wins."},
                    {"winner": 2, "rationale": "Petition 1 wins."}]:
            with self.subTest(response=bad), patch("overseer_client.log.error"):
                self.check_pair(bad, (0xF, 0xF))


if __name__ == "__main__":
    unittest.main()
