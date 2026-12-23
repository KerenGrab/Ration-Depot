"""Input and wire-format regressions. No network or private files are needed."""
import io
import sys
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config
import depot
import overseer_client
import protocol as wire
import terminal
import ui


class NameFields(unittest.TestCase):
    """Use literal offsets so an encoder and decoder cannot hide the same error."""

    def test_offer_ends_with_the_last_byte_of_a_four_byte_character(self):
        name = "א" * 14 + "🍞"
        expected = bytes.fromhex("AB CD DC BA 02 12 34") + name.encode("utf-8")
        packet = wire.pack_offer(4660, name)
        self.assertEqual(len(packet), 39)
        self.assertEqual(packet, expected)
        self.assertEqual(packet[7:39].decode("utf-8"), name)
        self.assertEqual(wire.unpack_offer(expected), (4660, name))

    def test_three_name_fields_handle_utf8_at_every_boundary(self):
        for symbol in ("א", "水", "🍞"):
            for room in range(len(symbol.encode()) + 1):
                with self.subTest(symbol=symbol, remaining=room):
                    prefix = "a" * (32 - room)
                    name = prefix + symbol
                    expected = name if len(name.encode()) <= 32 else prefix
                    raw = expected.encode().ljust(32, b"\0")
                    self.assertEqual(wire.wire_name(name), expected)
                    self.assertEqual(wire.pack_offer(1234, name)[7:39], raw)
                    self.assertEqual(wire.pack_petition(name, "א")[5:37], raw)
                    self.assertEqual(wire.pack_verdict(1, name, "OK")[6:38], raw)

    def test_depot_and_portrait_match_the_peer_visible_prefix(self):
        short = "ש" * 15 + "X"
        name = short + "🍞"
        server = depot.Depot(name=name, fake_rival_name=name, worst_petition="test")
        client = terminal.TerminalApp(visual=True)
        self.assertEqual(server.name, short)
        self.assertEqual(server.fake_rival_name, short)
        self.assertEqual(client.display.snapshot("COMPOSE", name).name, short)

    def test_offer_too_short_or_one_byte_too_long_is_rejected(self):
        expected = bytes.fromhex("AB CD DC BA 02 FF FF") + bytes(32)
        self.assertEqual(wire.unpack_offer(expected), (65535, ""))
        for packet in (expected[:-1], expected + b"\0"):
            with self.assertRaises(wire.ProtocolError):
                wire.unpack_offer(packet)
        with self.assertRaises(ValueError):
            wire.pack_offer(65536, "Depot")


class CitizenInput(unittest.TestCase):
    """Exercise the public entry state including real stripping in ui.ask."""

    def setUp(self):
        self.client = terminal.TerminalApp()
        self.output = io.StringIO()
        capture = redirect_stdout(self.output)
        capture.__enter__()
        self.addCleanup(capture.__exit__, None, None, None)

    def enter(self, *answers):
        with patch("builtins.input", side_effect=answers) as ask:
            self.assertTrue(self.client.collect_petition())
            self.assertEqual(ask.call_count, len(answers))
            return [call.args[0] for call in ask.call_args_list]

    def test_name_required_on_first_round_and_no_nul_padding_in_input(self):
        self.enter("   ", "\0Bad", "עדה", "לחם")
        self.assertEqual((self.client.citizen_name, self.client.petition), ("עדה", "לחם"))

    def test_accidental_paste_declined_by_default(self):
        self.enter("I repaired the district pump and need a ration.", "", "Ada", "Test")
        self.assertEqual(self.client.citizen_name, "Ada")
        self.assertIn("I repaired the district pump and", self.output.getvalue())

    def test_approved_prefix_reused_by_enter_next_round(self):
        prefix = "א" * 15 + "X"
        self.enter(prefix + "🍞", "Y", "First")
        self.assertIn(prefix, self.output.getvalue())
        prompts = self.enter("", "Second")
        self.assertIn("[" + prefix + "]", prompts[0])
        self.assertEqual((self.client.citizen_name, self.client.petition), (prefix, "Second"))

    def test_exactly_32_bytes_need_no_confirmation(self):
        name = "🍞" * 8
        self.enter(name, "Hello")
        self.assertEqual(self.client.citizen_name, name)

    def test_retry_only_the_invalid_field_with_real_byte_counts(self):
        full = "🍞" * 256
        prompts = self.enter("Noa", "  ", full + "x", full)
        self.assertEqual(sum("Citizen name" in prompt for prompt in prompts), 1)
        self.assertIn("1025", self.output.getvalue())
        self.assertEqual(self.client.petition, full)
        self.assertEqual(wire.pack_petition("Noa", full)[37:39], b"\x04\x00")

    def test_return_to_name_and_preserve_literal_petitions(self):
        self.enter("Wrong", "/name", "Ada", "//name")
        self.assertEqual((self.client.citizen_name, self.client.petition), ("Ada", "/name"))
        for typed, expected in (("///name", "//name"), ("/name again", "/name again"),
                                ("//other", "//other")):
            self.enter("", typed)
            self.assertEqual(self.client.petition, expected)

    def test_eof_at_confirmation_does_not_commit_a_partial_round(self):
        self.enter("Noa", "First")
        with patch("builtins.input", side_effect=["a" * 33, EOFError]):
            self.assertFalse(self.client.collect_petition())
        self.assertEqual((self.client.citizen_name, self.client.petition), ("Noa", "First"))

    def test_invalid_utf8_in_interactive_input_can_be_corrected(self):
        self.enter("\udcff", "Ada", "\udc80", "Next")
        self.assertEqual(self.client.petition, "Next")
        self.assertEqual(self.output.getvalue().count("valid UTF-8"), 2)

    def test_automatic_mode_never_prompts_or_interprets_commands(self):
        client = terminal.TerminalApp("X" * 31 + "א", "/name")
        with patch("builtins.input", side_effect=AssertionError("unexpected prompt")):
            self.assertTrue(client.collect_petition())
        self.assertEqual((client.citizen_name, client.petition), ("X" * 31, "/name"))

    def test_invalid_arguments_fail_before_discovery(self):
        cases = [("", "a"), ("Ada", " "), ("Ada", "א" * 513), ("x\0", "a"),
                 ("\udcff", "a"), ("Ada", "\udcff")]
        for name, text in cases:
            client = terminal.TerminalApp(name, text, rounds=1)
            with patch.object(client, "find_depot", side_effect=AssertionError("network used")):
                client.run()
            self.assertEqual(client.stats.rounds, 0)

    def test_legacy_console_only_escapes_the_prompt(self):
        with patch.object(sys, "stdout", Mock(encoding="ascii")), \
                patch("builtins.input", return_value="לחם🍞") as ask:
            self.assertEqual(ui.ask("Citizen name [עדה]: "), "לחם🍞")
        self.assertTrue(ask.call_args.args[0].isascii())


class RuntimeSettings(unittest.TestCase):
    """Settings affect transport or display without altering packet fields."""

    def test_loopback_bind_is_reported_even_if_judge_is_elsewhere(self):
        with patch.object(config, "BIND_ADDRESS", "127.0.0.1"), \
                patch("depot.socket.socket") as probe:
            self.assertEqual(depot.local_ip(), "127.0.0.1")
            probe.assert_not_called()

    def test_missing_host_uses_the_display_fallback(self):
        with patch.object(config, "BIND_ADDRESS", ""), \
                patch.object(config, "OVERSEER_URL", ""):
            self.assertEqual(depot.local_ip(), "0.0.0.0")

    def test_http_reads_can_split_a_utf8_character(self):
        response = io.BytesIO('{"winner":1,"rationale":"א🍞"}'.encode())
        with patch.object(config, "HTTP_READ_CHUNK", 1), \
                patch.object(response, "read1", wraps=response.read1) as read:
            result = overseer_client._read_json(response, time.monotonic() + 2)
        self.assertEqual(result, {"winner": 1, "rationale": "א🍞"})
        self.assertGreater(read.call_count, 1)
        self.assertTrue(all(call.args == (1,) for call in read.call_args_list))


if __name__ == "__main__":
    unittest.main()
