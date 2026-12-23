"""Build and read the three messages shared by our Terminal and Depot.

We keep the packet layout here because two teams must agree on every byte.
The Terminal reads an Offer, writes a Petition and reads a Verdict. The
Depot does the opposite. Both programs call these functions, so changing
a display message in ui.py cannot accidentally change a packet.

Our caller owns the socket and decides when the round ends. We only borrow
it to read a frame. We check the header before trusting the size of the
text. If a TCP header fails we raise ProtocolError and the caller closes
that connection. If a UDP offer fails, the next datagram is independent.

The HTTP request to the Overseer has a separate JSON format. Only the
three binary messages below start with the course magic cookie.
"""

import socket
import struct
import time

# ---------------------------------------------------------------------------
# Protocol constants (fixed by the course staff - identical for every team)
# ---------------------------------------------------------------------------

# Magic cookie
# The staff chose one public 32-bit number for all teams. Its four bytes
# are AB CD DC BA at offsets 0..3. We send the binary integer, so writing
# the eight characters "ABCDDCBA" would produce a different packet.
# A port delivers bytes to a socket. The cookie helps our application
# recognize this protocol when several programs share the lab network.
# Anyone can copy this value. It proves neither the sender's identity
# nor the integrity of the remaining fields. We still check the message
# type, field lengths and allowed values before acting on the message.
#
# The hex digits look symmetric, but endianness reverses whole BYTES.
# Network order puts AB CD DC BA on the wire. A little-endian sender
# would put BA DC CD AB there, which fails the very first check.
# For port 0x1234, the full seven-byte Offer prefix must therefore be
# AB CD DC BA 02 12 34. The first character of the name follows it.
MAGIC_COOKIE = 0xABCDDCBA

MSG_TYPE_OFFER = 0x2
MSG_TYPE_PETITION = 0x3
MSG_TYPE_VERDICT = 0x4

RESULT_DENIED = 0x0
RESULT_GRANTED = 0x1
RESULT_OVERSEER_UNAVAILABLE = 0xF
VALID_RESULTS = (RESULT_DENIED, RESULT_GRANTED, RESULT_OVERSEER_UNAVAILABLE)

OFFER_UDP_PORT = 13137          # Terminals listen here (hardcoded by the spec)

UDP_BUFFER_SIZE = 65535         # can hold any IPv4 datagram before validation
NAME_SIZE = 32                  # Depot name / citizen name / rival name
MIN_PETITION_LEN = 1            # petition text length in BYTES
MAX_PETITION_LEN = 1024
MAX_RATIONALE_LEN = 0xFFFF      # the length field is 2 bytes (unsigned short)
MAX_TCP_PORT = 0xFFFF           # independent of the rationale size, also 2 bytes

# '!' = network byte order (big-endian) and NO padding between fields.
#   I = 4-byte unsigned int, B = 1-byte unsigned, H = 2-byte unsigned,
#   32s = exactly 32 raw bytes.
#
# The staff confirmed the zero-based Offer layout. The UDP destination
# is always 13137. The two bytes inside the Offer carry the TCP port.
#   [0:4]   cookie           [4]  Offer type
#   [5:7]   TCP port         [7:39]  Depot name, including zero padding
# Python excludes the right end of a slice. Index 38 is the last byte.
# The type matters even for equal sizes. A Petition header also happens
# to be 39 bytes, but the last two bytes there describe a text length.
OFFER_FORMAT = f"!IBH{NAME_SIZE}s"             # !IBH32s   cookie, type, TCP port, depot
PETITION_HEADER_FORMAT = f"!IB{NAME_SIZE}sH"   # !IB32sH   cookie, type, citizen, length
VERDICT_HEADER_FORMAT = f"!IBB{NAME_SIZE}sH"   # !IBB32sH  cookie, type, result, rival, length

OFFER_SIZE = struct.calcsize(OFFER_FORMAT)                        # 39
PETITION_HEADER_SIZE = struct.calcsize(PETITION_HEADER_FORMAT)    # 39
VERDICT_HEADER_SIZE = struct.calcsize(VERDICT_HEADER_FORMAT)      # 40


class ProtocolError(Exception):
    """Raised when a packet is malformed or does not follow the spec."""


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------

def truncate_utf8(data: bytes, limit: int) -> bytes:
    """Cut UTF-8 bytes to at most `limit` bytes without splitting a character.

    A Hebrew letter takes 2 bytes in UTF-8, so a plain data[:limit] may keep
    only half of the last letter. Decoding with errors='ignore' drops that
    broken half, and we encode again to get valid UTF-8 bytes.
    """
    if len(data) <= limit:
        return data
    return data[:limit].decode("utf-8", errors="ignore").encode("utf-8")


def encode_name(name: str) -> bytes:
    """Encode a name for a 32-byte field: UTF-8, truncated at a character boundary.

    Padding with 0x00 up to 32 bytes is done by struct's '32s' format.
    """
    return truncate_utf8(name.encode("utf-8"), NAME_SIZE)


def decode_name(raw: bytes) -> str:
    """Decode a 32-byte name field: remove the 0x00 padding, then UTF-8 decode.

    errors='replace' means a broken name from another team shows up with
    a replacement character instead of crashing our program.
    """
    return raw.rstrip(b"\x00").decode("utf-8", errors="replace")


def wire_name(name: str) -> str:
    """Return the name a peer will read, using the very same UTF-8 boundary.

    A name can occupy fewer than 32 bytes after truncation. If the final
    byte would start a Hebrew letter or an emoji, that character is left
    out and struct fills the spare space with zeroes. The prompt, portrait,
    logs and packet must refer to the same spelling. A name is a label,
    so two identical prefixes still represent two different connections.
    """
    return decode_name(encode_name(name))


def decode_text(raw: bytes) -> str:
    """Decode a variable-length text field (petition or rationale)."""
    return raw.decode("utf-8", errors="replace")


def _check_header(cookie: int, msg_type: int, expected_type: int) -> None:
    """Check the shared prefix and the message allowed at this stage.

    Every unpack function uses this same check. A valid Offer seen while
    waiting for a Petition still has the wrong type for this connection.
    """
    if cookie != MAGIC_COOKIE:
        raise ProtocolError(f"bad magic cookie 0x{cookie:08x}")
    if msg_type != expected_type:
        raise ProtocolError(f"expected message type 0x{expected_type:x}, got 0x{msg_type:x}")


# ---------------------------------------------------------------------------
# Offer (UDP broadcast, Depot -> Terminal)
# ---------------------------------------------------------------------------

def pack_offer(tcp_port: int, depot_name: str) -> bytes:
    """Announce the actual port returned by getsockname after bind.

    Zero is a valid request to the OS to allocate a port. A Terminal
    needs the allocated port itself in order to connect.
    """
    if not 0 < tcp_port <= MAX_TCP_PORT:
        raise ValueError(f"invalid TCP port {tcp_port}")
    return struct.pack(OFFER_FORMAT, MAGIC_COOKIE, MSG_TYPE_OFFER,
                       tcp_port, encode_name(depot_name))


def unpack_offer(data: bytes) -> tuple:
    """Parse and validate an Offer. Returns (tcp_port, depot_name).

    A UDP datagram arrives whole, so we can check its exact size.
    Anything else on port 13137 (noise, other protocols) raises ProtocolError.
    """
    if len(data) != OFFER_SIZE:
        raise ProtocolError(f"offer must be {OFFER_SIZE} bytes, got {len(data)}")
    cookie, msg_type, tcp_port, raw_name = struct.unpack(OFFER_FORMAT, data)
    _check_header(cookie, msg_type, MSG_TYPE_OFFER)
    if tcp_port == 0:
        raise ProtocolError("offer has TCP port 0")
    return tcp_port, decode_name(raw_name)


# ---------------------------------------------------------------------------
# Petition (TCP, Terminal -> Depot)
# ---------------------------------------------------------------------------

def pack_petition(citizen_name: str, text: str) -> bytes:
    """Build a Petition packet: fixed header followed by the text bytes.

    We encode first because the receiver counts bytes. Three Hebrew
    letters can occupy six bytes. Sending a length of three would make
    the Depot stop halfway through the petition.
    """
    text_bytes = text.encode("utf-8")
    if not MIN_PETITION_LEN <= len(text_bytes) <= MAX_PETITION_LEN:
        raise ValueError(
            f"petition must be {MIN_PETITION_LEN}-{MAX_PETITION_LEN} bytes, "
            f"got {len(text_bytes)}")
    header = struct.pack(PETITION_HEADER_FORMAT, MAGIC_COOKIE, MSG_TYPE_PETITION,
                         encode_name(citizen_name), len(text_bytes))
    return header + text_bytes


def unpack_petition_header(header: bytes) -> tuple:
    """Parse the fixed part of a Petition. Returns (citizen_name, text_length).

    The caller then reads exactly text_length more bytes from the stream.
    """
    if len(header) != PETITION_HEADER_SIZE:
        raise ProtocolError(f"petition header must be {PETITION_HEADER_SIZE} bytes")
    cookie, msg_type, raw_name, length = struct.unpack(PETITION_HEADER_FORMAT, header)
    _check_header(cookie, msg_type, MSG_TYPE_PETITION)
    if not MIN_PETITION_LEN <= length <= MAX_PETITION_LEN:
        raise ProtocolError(f"invalid petition length {length}")
    return decode_name(raw_name), length


# ---------------------------------------------------------------------------
# Verdict (TCP, Depot -> each Terminal)
# ---------------------------------------------------------------------------

def pack_verdict(result: int, rival_name: str, rationale: str) -> bytes:
    """Build a Verdict packet for one Terminal.

    result is from THIS Terminal's point of view: granted, denied or 0xF.
    A very long rationale is cut so its length fits in the 2-byte field.
    """
    if type(result) is not int or result not in VALID_RESULTS:
        raise ValueError(f"invalid result {result!r}")
    text_bytes = truncate_utf8(rationale.encode("utf-8"), MAX_RATIONALE_LEN)
    header = struct.pack(VERDICT_HEADER_FORMAT, MAGIC_COOKIE, MSG_TYPE_VERDICT,
                         result, encode_name(rival_name), len(text_bytes))
    return header + text_bytes


def unpack_verdict_header(header: bytes) -> tuple:
    """Parse the fixed part of a Verdict. Returns (result, rival_name, text_length)."""
    if len(header) != VERDICT_HEADER_SIZE:
        raise ProtocolError(f"verdict header must be {VERDICT_HEADER_SIZE} bytes")
    cookie, msg_type, result, raw_name, length = struct.unpack(
        VERDICT_HEADER_FORMAT, header)
    _check_header(cookie, msg_type, MSG_TYPE_VERDICT)
    if result not in VALID_RESULTS:
        raise ProtocolError(f"invalid result 0x{result:x}")
    return result, decode_name(raw_name), length


# ---------------------------------------------------------------------------
# Reading from a TCP stream
# ---------------------------------------------------------------------------

def recv_exact(sock, n: int, deadline=None) -> bytes:
    """Read exactly n bytes from a TCP socket.

    TCP is a byte stream: one recv() may return only part of what we need,
    so we keep calling recv() until we have n bytes.
    An empty recv() means the peer ended its sending direction (FIN).
    If any bytes are missing, the packet can never be completed. This is
    different from a FIN after a complete petition, handled in depot.py.
    With a monotonic deadline the socket timeout shrinks at each read.
    The caller resets it for the next phase or closes the socket.
    """
    # Collect fragments, then concatenate them once. Repeatedly adding
    # immutable bytes would copy the entire prefix after each small read.
    chunks = []
    remaining = n
    while remaining > 0:
        if deadline is not None:
            left = deadline - time.monotonic()
            if left <= 0:
                raise socket.timeout("packet deadline reached")
            sock.settimeout(left)
        # Even if the sender wrote two packets together we consume only
        # this field. Any bytes that follow remain in the socket buffer.
        chunk = sock.recv(remaining)
        if not chunk:
            raise ConnectionError(
                f"connection closed after {n - remaining} of {n} bytes")
        chunks.append(chunk)
        remaining -= len(chunk)
    if deadline is not None and time.monotonic() > deadline:
        raise socket.timeout("packet deadline reached")
    return b"".join(chunks)


def read_petition(sock, timeout=None) -> tuple:
    """Read a name and a complete petition using one deadline.

    The body only gets the time left after the header. A slow sender
    cannot restart the deadline by sending a single byte periodically.
    We reject damaged text so the judge sees exactly the original words.
    """
    deadline = None if timeout is None else time.monotonic() + timeout
    header = recv_exact(sock, PETITION_HEADER_SIZE, deadline)
    name, length = unpack_petition_header(header)
    raw = recv_exact(sock, length, deadline)
    try:
        return name, raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        # Never forward an altered petition to the judge.
        raise ProtocolError("invalid UTF-8 in petition") from exc


def read_verdict(sock, timeout=None) -> tuple:
    """Read the personal result code, rival name and explanation.

    The result byte already refers to our Terminal. Its explanation may
    contradict it, so the Terminal updates counters from the code alone.
    """
    deadline = None if timeout is None else time.monotonic() + timeout
    header = recv_exact(sock, VERDICT_HEADER_SIZE, deadline)
    result, rival, length = unpack_verdict_header(header)
    return result, rival, decode_text(recv_exact(sock, length, deadline))
