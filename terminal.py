#!/usr/bin/env python3
"""
terminal.py - The Terminal (client).

State machine (spec, "Suggested architecture"):
    STARTUP  - ask for a citizen name and a petition       -> LOOKING
    LOOKING  - listen on UDP 13137 until a valid Offer      -> WAITING
    WAITING  - TCP connect, send the petition, read verdict -> STARTUP
               on failure: back to LOOKING with the same petition, and ignore
               the Depot that failed us for BAD_DEPOT_COOLDOWN seconds.

The file has two layers:
    * network layer (OfferListener, exchange_petition): no prints, returns
      values or raises TerminalError
    * TerminalApp: the state machine with a live display or a text transcript

Run interactively:   python3 terminal.py
Run automatically:   python3 terminal.py --name Ada --petition "I fixed relay 12." --rounds 3
"""

import argparse
import collections
from contextlib import nullcontext
import logging
import socket
import time

import config
import protocol
import ui
from ration_ui.console import enabled
from ration_ui.live import CitizenDisplay

log = logging.getLogger("terminal")

# A name is for display. The UDP source address and advertised port
# together tell this Terminal where to open its independent TCP stream.
Offer = collections.namedtuple("Offer", "ip port name")

RESULT_NAMES = {protocol.RESULT_GRANTED: "GRANTED",
                protocol.RESULT_DENIED: "DENIED",
                protocol.RESULT_OVERSEER_UNAVAILABLE: "OVERSEER UNAVAILABLE"}


class TerminalError(Exception):
    """The round failed because of the network or the Depot."""


# =========================================================== network layer

class OfferListener:
    """UDP socket bound to port 13137 that returns the next valid Offer.

    SO_REUSEPORT (set before bind) lets two Terminals listen in the same
    workspace; without it the second one fails with "Address already in use".
    """

    def __init__(self, port=protocol.OFFER_UDP_PORT, bind_address=config.BIND_ADDRESS):
        """Listen on the shared UDP port before looking for the first Offer.

        Two simultaneous Terminals in the lab must be able to bind the
        same discovery port. Linux exposes SO_REUSEPORT. On Windows
        Python may only expose SO_REUSEADDR. Set options before bind.
        """
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.local_only = bind_address == config.LOOPBACK
        try:
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except OSError:
                    log.warning("SO_REUSEPORT is unavailable on this host")
            self.sock.bind((bind_address, port))
        except OSError:
            self.sock.close()
            raise

    def next_offer(self, timeout, ignore=()):
        """Wait up to `timeout` seconds for a valid Offer not in `ignore`.

        Returns an Offer, or None if the time ran out. Invalid datagrams (other
        teams' bugs, noise) are logged and skipped. recvfrom() blocks, so
        waiting costs no CPU.
        """
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            self.sock.settimeout(remaining)
            try:
                # Read the entire datagram even when it is too large.
                # A receive buffer of exactly 39 bytes could make a
                # truncated, oversized datagram look like a valid Offer.
                data, (ip, _src_port) = self.sock.recvfrom(protocol.UDP_BUFFER_SIZE)
            except socket.timeout:
                return None
            if self.local_only and ip != config.LOOPBACK:
                continue
            try:
                tcp_port, name = protocol.unpack_offer(data)
            except protocol.ProtocolError as e:
                log.info("ignored datagram from %s: %s", ip, e)
                continue
            if (ip, tcp_port) in ignore:
                continue
            # The Depot's IP is the SOURCE address of the datagram;
            # the TCP port is INSIDE the Offer.
            return Offer(ip, tcp_port, name)

    def close(self):
        """Discard queued Offers when leaving the discovery state."""
        self.sock.close()


def exchange_petition(offer, citizen_name, text,
                      connect_timeout=config.CONNECT_TIMEOUT,
                      verdict_timeout=config.VERDICT_TIMEOUT, on_sent=None):
    """Connect to the Depot, send one petition and read one verdict.

    Returns (result, rival_name, rationale). Raises TerminalError on any
    network or protocol failure. The socket is always closed.
    """
    try:
        sock = socket.create_connection((offer.ip, offer.port), timeout=connect_timeout)
    except OSError as e:
        raise TerminalError(f"cannot connect to {offer.ip}:{offer.port}: {e}")
    try:
        sock.settimeout(min(config.SEND_TIMEOUT, verdict_timeout))
        # A successful sendall hands the entire frame to TCP. Only a
        # complete, validated Verdict can tell us how this round ended.
        sock.sendall(protocol.pack_petition(citizen_name, text))
        if on_sent is not None:
            on_sent()  # Signal the clock, without doing any console I/O.
        log.info("petition sent to %s at %s:%d", offer.name, offer.ip, offer.port)
        return protocol.read_verdict(sock, timeout=verdict_timeout)
    except socket.timeout:
        raise TerminalError("timed out sending the petition or reading the verdict")
    except (protocol.ProtocolError, OSError, ValueError) as e:
        raise TerminalError(f"connection failed: {e}")
    finally:
        sock.close()


# ======================================================= statistics (state)

class TerminalStats:
    """Own one Terminal's counters across rounds, even if its Depot changes."""

    def __init__(self):
        """A new session has no completed rounds."""
        self.rounds = 0
        self.wins = 0
        self.losses = 0
        self.unavailable = 0
        self.total_seconds = 0.0

    def record(self, result, seconds):
        """Count exactly one completed exchange, including a valid 0xF reply."""
        # An unavailable verdict finishes a round but is neither a win
        # nor a loss. Network failures before a Verdict never reach here.
        self.rounds += 1
        self.total_seconds += seconds
        if result == protocol.RESULT_GRANTED:
            self.wins += 1
        elif result == protocol.RESULT_DENIED:
            self.losses += 1
        else:
            self.unavailable += 1

    def average_seconds(self):
        """Include the whole wait for each completed TCP exchange."""
        return self.total_seconds / self.rounds if self.rounds else 0.0


# =========================================================== state machine

STARTUP, LOOKING, WAITING = "STARTUP", "LOOKING", "WAITING"
EDIT_NAME = "/name"


def _checked_name(name, *, interactive):
    """Resolve the *actual* name before drawing a portrait or opening a socket.

    A pasted petition can easily exceed the name field. Let the user see
    the exact prefix a peer would read and opt in to it. A script cannot
    answer prompts, so keep its existing protocol truncation and warn.
    """
    if not name or not name.strip() or "\x00" in name:
        raise ValueError("Enter a non-blank citizen name without NUL padding.")
    try:
        short = protocol.wire_name(name)
    except UnicodeEncodeError:
        raise ValueError("The name must be valid UTF-8.") from None
    if not short.strip():
        raise ValueError("The name must start with visible text within the name field.")
    if short != name:
        size = len(name.encode("utf-8"))
        ui.warn(f"Name uses {size}/{protocol.NAME_SIZE} UTF-8 bytes. "
                f"The packet would contain {short!r} ({len(short.encode('utf-8'))} bytes).")
        if interactive and ui.ask("Use this shorter name? [y/N] ").casefold() not in ("y", "yes"):
            return None
    return short


def _petition_size(text):
    """Validate the original string. The TCP length counts encoded bytes.

    Never shorten a petition to fit. Dropping its last words could change
    what the judge decides. A bad input should cost only another prompt.
    """
    if not text.strip():
        raise ValueError("A non-blank petition is required.")
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError:
        raise ValueError("The petition must be valid UTF-8.") from None
    if not protocol.MIN_PETITION_LEN <= size <= protocol.MAX_PETITION_LEN:
        raise ValueError(f"Petition uses {size} UTF-8 bytes. Enter "
                         f"{protocol.MIN_PETITION_LEN}-{protocol.MAX_PETITION_LEN} bytes.")
    return size


class TerminalApp:
    """Own the state machine for one citizen session.

    The same client can use different Depots across rounds. A failed
    TCP exchange loses the selected address but preserves the input.
    """

    def __init__(self, name=None, petition=None, rounds=None, visual=False):
        """Keep input, selected endpoint and counters alive across states.

        Providing both fields makes scripted demonstrations repeatable.
        The interactive mode asks for a fresh decision on every round.
        """
        self.fixed_name = name            # automatic mode if name and petition given
        self.fixed_petition = petition
        self.max_rounds = rounds          # None = run forever
        self.citizen_name = None
        self.petition = None
        self.offer = None
        self.stats = TerminalStats()
        mode = "LOCAL" if config.LOCAL_PRACTICE else "LAB"
        self.display = CitizenDisplay(self.stats, mode) if visual else None
        self.bad_depots = {}              # (ip, port) -> time until which we ignore it

    @property
    def visual(self):
        return self.display is not None and self.display.available

    def run(self):
        """Drive the three states in a loop so each round uses constant stack space.

        Discovery uses UDP and a round uses one new TCP connection.
        When the connection fails we briefly ignore that endpoint during
        discovery. A real 0xF packet completes a round normally.
        """
        state = STARTUP
        if self.visual:
            self.display.draw(self.display.snapshot("REGISTER"))
        else:
            ui.info("Terminal started.")
        while self.max_rounds is None or self.stats.rounds < self.max_rounds:
            if state == STARTUP:
                if not self.collect_petition():
                    return                           # input closed
                state = LOOKING
            elif state == LOOKING:
                clock = (self.display.waiting(self.citizen_name, self.petition)
                         if self.visual else nullcontext())
                with clock:
                    self.offer = self.find_depot()
                state = WAITING
            elif state == WAITING:
                state = STARTUP if self.request_verdict() else LOOKING

    # ---- STARTUP
    def collect_petition(self):
        """Commit both fields together, before entering the discovery state."""
        if self.fixed_name is not None and self.fixed_petition is not None:
            # Command-line petitions are always literal, including "/name".
            try:
                name = _checked_name(self.fixed_name, interactive=False)
                _petition_size(self.fixed_petition)
            except ValueError as error:
                ui.error(error)
                return False
            self.citizen_name, self.petition = name, self.fixed_petition
            return True
        try:
            while True:
                hint = f" [{self.citizen_name}]" if self.citizen_name else ""
                entered = ui.ask(f"Citizen name{hint}: ") or self.citizen_name
                try:
                    name = _checked_name(entered, interactive=True)
                except ValueError as error:
                    ui.warn(error)
                    continue
                if name is None:  # The citizen declined the shorter name.
                    continue
                if self.visual:
                    self.display.draw(self.display.snapshot("COMPOSE", name))
                ui.info(f"Type {EDIT_NAME} to edit your name, or /{EDIT_NAME} for literal {EDIT_NAME}.")
                while True:
                    text = ui.ask("Petition: ")
                    if text == EDIT_NAME:
                        break  # Revisit the name without starting a network round.
                    # Escape only this command. One extra slash also lets a
                    # citizen submit "//name" literally by typing "///name".
                    if text.startswith("//") and text.lstrip("/") == EDIT_NAME[1:]:
                        text = text[1:]
                    try:
                        size = _petition_size(text)
                    except ValueError as error:
                        ui.warn(error)
                        continue  # Keep the accepted name while correcting the text.
                    if not self.visual:
                        ui.info(f"Petition ready | {size}/{protocol.MAX_PETITION_LEN} UTF-8 bytes")
                    self.citizen_name, self.petition = name, text
                    return True
        except EOFError:
            return False

    # ---- LOOKING
    def find_depot(self):
        """Listen until a valid Offer arrives from a Depot we are not ignoring."""
        if not self.visual:
            ui.info("Listening for offers...")
        listener = OfferListener()
        try:
            while True:
                now = time.monotonic()
                # A dictionary lets us look up an (IP, port) quickly.
                # A temporary failure should not exclude a Depot forever.
                self.bad_depots = {k: t for k, t in self.bad_depots.items() if t > now}
                offer = listener.next_offer(config.LISTEN_STATUS_INTERVAL,
                                            ignore=set(self.bad_depots))
                if offer is not None:
                    if not self.visual:
                        ui.info(f"Received offer from Depot {offer.name} at {offer.ip}:{offer.port}")
                    return offer
                if not self.visual:
                    ui.info("Still listening for offers...")
        finally:
            listener.close()            # fresh socket next time: no stale offers

    # ---- WAITING
    def request_verdict(self):
        """True if a verdict arrived; False if the round failed."""
        if not self.visual:
            ui.info(f"Sending petition to {self.offer.name}, waiting for a verdict...")
        clock = (self.display.waiting(self.citizen_name, self.petition, self.offer)
                 if self.visual else nullcontext())
        try:
            with clock as sent:
                started = time.monotonic()
                result, rival, rationale = exchange_petition(
                    self.offer, self.citizen_name, self.petition, on_sent=sent)
                seconds = time.monotonic() - started
        except TerminalError as e:
            if self.visual:
                self.display.notice = f"Retrying with the same petition   /   {e}"
            else:
                ui.error(f"Round failed: {e}. Looking for another Depot.")
            log.warning("round failed with %s: %s", self.offer, e)
            self.bad_depots[(self.offer.ip, self.offer.port)] = (
                time.monotonic() + config.BAD_DEPOT_COOLDOWN)
            return False
        # The result byte is authoritative. A generic or contradictory
        # explanation must never cause us to repeat a successful request.
        self.stats.record(result, seconds)
        if self.visual:
            receipt = self.display.snapshot(
                "RECEIPT", self.citizen_name, self.petition, self.offer,
                code=result, rival=rival, explanation=rationale, seconds=seconds)
            self.display.draw(receipt)
        if not self.visual:
            ui.show_verdict(RESULT_NAMES.get(result, hex(result)), rival, rationale, seconds)
            ui.show_terminal_stats(self.stats)
        log.info("verdict %s vs %r in %.1fs", RESULT_NAMES.get(result), rival, seconds)
        return True


def main(argv=None):
    """Collect optional demo arguments, then run until stopped by the user."""
    parser = argparse.ArgumentParser(description="Ration Terminal")
    parser.add_argument("--name", help="citizen name (automatic mode)")
    parser.add_argument("--petition", help="petition text (automatic mode)")
    parser.add_argument("--rounds", type=int, help="stop after N verdicts")
    parser.add_argument("--plain", action="store_true", help="use a text transcript")
    args = parser.parse_args(argv)

    if (args.name is None) != (args.petition is None):
        parser.error("supply both --name and --petition, or neither")
    if args.rounds is not None and args.rounds < 1:
        parser.error("--rounds must be positive")
    logging.basicConfig(handlers=[logging.FileHandler(config.TERMINAL_LOG_FILE, encoding="utf-8")],
                        level=logging.INFO, format=config.LOG_FORMAT)
    capable = enabled(args.plain)
    if not capable:
        ui.disable_color()
    # Automatic rounds have no prompt between them. A full-screen page would
    # be replaced at once, so a transcript keeps every verdict readable.
    visual = capable and args.name is None
    if config.LOCAL_PRACTICE and not visual:
        ui.info("LOCAL PRACTICE | Listening on this computer only")
    app = TerminalApp(args.name, args.petition, args.rounds, visual=visual)
    try:
        app.run()
    except KeyboardInterrupt:
        print()
    except OSError as e:
        ui.error(f"Terminal stopped: {e}")
    ui.info("Session over.")


if __name__ == "__main__":
    main()
