"""
Unit tests for protocol.py. They need no network, so they run at home:

    python3 -m unittest discover -s tests -v      (from the project folder)
"""

import os
import socket
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import protocol as p  # noqa: E402


class TestSizes(unittest.TestCase):
    def test_header_sizes_match_the_spec(self):
        self.assertEqual(p.OFFER_SIZE, 39)            # 4 + 1 + 2 + 32
        self.assertEqual(p.PETITION_HEADER_SIZE, 39)  # 4 + 1 + 32 + 2
        self.assertEqual(p.VERDICT_HEADER_SIZE, 40)   # 4 + 1 + 1 + 32 + 2


class TestNames(unittest.TestCase):
    def test_short_name_is_padded_and_round_trips(self):
        data = p.pack_offer(5000, "Static")
        self.assertEqual(data[7:13], b"Static")
        self.assertEqual(data[13:], b"\x00" * 26)
        self.assertEqual(p.unpack_offer(data), (5000, "Static"))

    def test_hebrew_name_is_cut_at_a_character_boundary(self):
        name = "Dr. נועה בן-דוד מבאר שבע"      # more than 32 bytes in UTF-8
        encoded = p.encode_name(name)
        self.assertLessEqual(len(encoded), p.NAME_SIZE)
        encoded.decode("utf-8")                 # must not raise
        self.assertEqual(encoded.decode("utf-8"), "Dr. נועה בן-דוד מבא")


class TestOffer(unittest.TestCase):
    def test_bytes_on_the_wire(self):
        data = p.pack_offer(5000, "Static")
        self.assertEqual(data[:4], bytes.fromhex("abcddcba"))  # big-endian cookie
        self.assertEqual(data[4], 0x02)
        self.assertEqual(data[5:7], bytes.fromhex("1388"))     # 5000, big-endian

    def test_rejects_wrong_cookie_type_and_size(self):
        good = p.pack_offer(5000, "Static")
        with self.assertRaises(p.ProtocolError):
            p.unpack_offer(b"\x00" + good[1:])          # broken cookie
        with self.assertRaises(p.ProtocolError):
            p.unpack_offer(good[:4] + b"\x03" + good[5:])  # wrong type
        with self.assertRaises(p.ProtocolError):
            p.unpack_offer(good[:-1])                   # 38 bytes


class TestPetition(unittest.TestCase):
    def test_hebrew_petition_is_45_bytes(self):
        packet = p.pack_petition("נועה", "לחם")   # 'לחם' = 6 bytes
        self.assertEqual(len(packet), 45)

    def test_round_trip(self):
        packet = p.pack_petition("נועה", "לחם")
        name, length = p.unpack_petition_header(packet[:p.PETITION_HEADER_SIZE])
        self.assertEqual((name, length), ("נועה", 6))
        self.assertEqual(p.decode_text(packet[p.PETITION_HEADER_SIZE:]), "לחם")

    def test_length_limits_in_bytes(self):
        p.pack_petition("a", "x")              # 1 byte: ok
        p.pack_petition("a", "x" * 1024)       # 1024 bytes: ok
        with self.assertRaises(ValueError):
            p.pack_petition("a", "")           # 0 bytes
        with self.assertRaises(ValueError):
            p.pack_petition("a", "x" * 1025)   # 1025 bytes
        with self.assertRaises(ValueError):
            p.pack_petition("a", "א" * 513)    # 513 chars but 1026 bytes

    def test_receiver_rejects_bad_length_field(self):
        header = p.pack_petition("a", "x")[:p.PETITION_HEADER_SIZE]
        zero_len = header[:-2] + b"\x00\x00"
        with self.assertRaises(p.ProtocolError):
            p.unpack_petition_header(zero_len)


class TestVerdict(unittest.TestCase):
    def test_round_trip(self):
        packet = p.pack_verdict(p.RESULT_GRANTED, "Boris", "Petition 0 fixed the router")
        result, rival, length = p.unpack_verdict_header(packet[:p.VERDICT_HEADER_SIZE])
        self.assertEqual((result, rival), (p.RESULT_GRANTED, "Boris"))
        self.assertEqual(len(packet), p.VERDICT_HEADER_SIZE + length)

    def test_invalid_result(self):
        with self.assertRaises(ValueError):
            p.pack_verdict(0x7, "Boris", "x")


class TestRecvExact(unittest.TestCase):
    """Uses a local socketpair: a real stream, no network needed."""

    def test_packet_arriving_in_pieces(self):
        a, b = socket.socketpair()
        packet = p.pack_petition("נועה", "אני מתקנת את הנתב בסקטור 7")

        def send_slowly():
            for i in range(0, len(packet), 5):   # 5 bytes at a time
                a.sendall(packet[i:i + 5])
                time.sleep(0.01)

        sender = threading.Thread(target=send_slowly)
        sender.start()
        self.assertEqual(p.read_petition(b), ("נועה", "אני מתקנת את הנתב בסקטור 7"))
        sender.join()
        a.close()
        b.close()

    def test_two_packets_in_one_send(self):
        a, b = socket.socketpair()
        a.sendall(p.pack_petition("A", "one") + p.pack_petition("B", "two"))
        self.assertEqual(p.read_petition(b), ("A", "one"))
        self.assertEqual(p.read_petition(b), ("B", "two"))
        a.close()
        b.close()

    def test_disconnect_in_the_middle(self):
        a, b = socket.socketpair()
        a.sendall(p.pack_petition("נועה", "לחם")[:20])   # half a header
        a.close()                                        # FIN
        with self.assertRaises(ConnectionError):
            p.read_petition(b)
        b.close()


if __name__ == "__main__":
    unittest.main()
