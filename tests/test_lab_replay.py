"""Replay observed practice decisions locally through TCP -> HTTP -> TCP.

1-42 are reconstructed from the terminal transcript and the first field report.
43-90 come from the JSONL log. Only test texts and verdict content are stored.
This test never calls the lab or reads either competition file.
"""
import sys
import unittest
from contextlib import ExitStack
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import replay_trial


class LabReplay(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.server, self.depot = stack.enter_context(replay_trial.session())

    def exchange(self, texts, answer):
        first, second = replay_trial.exchange(self.server, self.depot, texts, answer)
        petitions = [{"citizen": f"citizen-{i}", "text": text} for i, text in enumerate(texts)]
        self.assertEqual(self.server.seen, [
            ("/adjudicate", "application/json", {"petitions": petitions})
        ])
        self.assertEqual((first[1], second[1]), ("citizen-1", "citizen-0"))
        self.assertEqual(first[2], second[2])
        return first, second

    def test_all_90_observed_decisions(self):
        cases = replay_trial.trials()
        self.assertEqual([c["trial"] for c in cases], list(range(1, 91)))
        for case in cases:
            with self.subTest(trial=case["trial"]):
                index = case["winner"]
                answer = {"winner": index, "rationale": case["rationale"]}
                first, second = self.exchange(case["texts"], answer)
                self.assertEqual((first[0], second[0]), (1, 0) if index == 0 else (0, 1))
                self.assertTrue(first[2])
                if "architecture" in answer["rationale"]:
                    self.assertEqual(first[2], answer["rationale"])
        self.assertEqual(self.depot.stats.overseer_errors, 0)
        self.assertEqual(self.depot.coordinator.waiting_count(), 0)

    def test_invalid_verdict_reaches_both_as_unavailable(self):
        for value in (True, 0.0, "1", None, 2):
            with self.subTest(winner=value):
                a, b = self.exchange(["One", "Two"], {"winner": value, "rationale": "0 wins!"})
                self.assertEqual((a[0], b[0]), (0xF, 0xF))
                self.assertNotIn("0 wins!", a[2])

    def test_utf8_and_json_escaping_at_both_wire_limits(self):
        text = '"\n' + "א" * 511
        answer = {"winner": 1, "rationale": "א" * 32768}
        a, b = self.exchange([text, "🐦" * 256], answer)
        self.assertEqual((a[0], b[0]), (0, 1))
        self.assertEqual(a[2], "א" * 32767)


if __name__ == "__main__":
    unittest.main()
