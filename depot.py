#!/usr/bin/env python3
"""
depot.py - The Depot (server).

Threads (as in the spec's suggested architecture):
    * offer thread    - broadcasts an Offer over UDP once every second
    * accept thread   - accepts TCP connections on the listening socket
    * client threads  - one per connected Terminal, runs handle_client()

Life of one connection (handle_client), following our petition state machine:
    Receiving  - read a full Petition with recv_exact (READ_TIMEOUT)
    Waiting    - submit to the PairingCoordinator, sleep in short slices,
                 check for disconnect, claim a fake rival after WAIT_FOR_RIVAL
    Judging    - whoever completed the pair calls the Overseer (outside the lock)
    Verdict    - p.done is set; the handler sends the verdict on ITS OWN socket
    Closed     - the socket is closed in `finally`, on every path

Ownership rules:
    * only the PairingCoordinator touches the waiting list and petition states
    * only its handler consumes data, sends a reply or closes a connection
    * judge_pair() only uses the HTTP client. It publishes both results
      before waking either handler. It never writes to a Terminal socket.

The Offer thread and accept thread share the OS-assigned TCP port. We
bind and listen first so even a Terminal that connects on the very first
Offer finds a ready server. Only completed petitions enter our queue.
Each Depot has its own queue even on a network shared with other teams.

The Depot never prints: it reports events through a `notify` callback, so the
network code stays separate from the user interface (ration_ui or ui.py).

Run:  python3 depot.py
"""

import argparse
import logging
import re
import select
import socket
import threading
import time
from urllib.parse import urlparse

import config
import protocol
import ui
from overseer_client import OverseerClient, OverseerError
from pairing import Petition, PairingCoordinator
from ration_ui.console import enabled
from ration_ui.live import DepotDisplay

log = logging.getLogger("depot")


class DepotStats:
    """Counters for the dashboard. Updated from many threads, so it has a lock."""

    def __init__(self):
        """Count petitions, decisions and successful deliveries separately."""
        self._lock = threading.Lock()
        self.terminals_served = 0
        self.verdicts_sent = 0
        self.send_errors = 0
        self.pairs_judged = 0
        self.overseer_errors = 0
        self.slowest_verdict = 0.0

    def terminal_served(self):
        """A Terminal delivered a valid petition."""
        with self._lock:
            self.terminals_served += 1

    def record_send(self, success):
        """Count sendall outcomes separately from accepted petitions."""
        with self._lock:
            if success:
                self.verdicts_sent += 1
            else:
                self.send_errors += 1

    def snapshot(self):
        """Copy related statistics consistently before the UI prints them."""
        with self._lock:
            return (self.terminals_served, self.verdicts_sent, self.send_errors,
                    self.pairs_judged, self.overseer_errors, self.slowest_verdict)

    def pair_judged(self, seconds, failed):
        """Record one pair once, even when both clients receive 0xF."""
        with self._lock:
            self.pairs_judged += 1
            if failed:
                self.overseer_errors += 1
            self.slowest_verdict = max(self.slowest_verdict, seconds)


class Depot:
    """Serve any compatible Terminal through one shared listening socket."""
    def __init__(self, name=config.DEPOT_NAME,
                 tcp_port=config.DEPOT_TCP_PORT,
                 broadcast_address=config.BROADCAST_ADDRESS,
                 overseer=None,
                 wait_for_rival=config.WAIT_FOR_RIVAL,
                 poll_interval=config.POLL_INTERVAL,
                 read_timeout=config.READ_TIMEOUT,
                 send_timeout=config.SEND_TIMEOUT,
                 offer_interval=config.OFFER_INTERVAL,
                 fake_rival_name=config.FAKE_RIVAL_NAME,
                 worst_petition=None,
                 notify=None, bind_address=config.BIND_ADDRESS,
                 allow_half_close=config.ALLOW_HALF_CLOSE):
        """Create the objects shared by all handlers of this Depot.

        The normal program uses config.py. Tests pass a loopback judge
        and shorter waits through the constructor. No test needs to
        change the minimum wait used by a real course session.
        """
        self.name = protocol.wire_name(name)  # show the exact label advertised in the Offer
        self.bind_address = bind_address      # empty = all lab interfaces
        self.requested_port = tcp_port
        self.broadcast_address = broadcast_address
        self.overseer = overseer or OverseerClient()
        self.wait_for_rival = wait_for_rival
        self.poll_interval = poll_interval
        self.read_timeout = read_timeout
        self.send_timeout = send_timeout
        self.offer_interval = offer_interval
        self.fake_rival_name = protocol.wire_name(fake_rival_name)
        self.allow_half_close = allow_half_close
        # Read the file once. Changing it affects the next Depot process.
        # The best petition belongs to the tournament and is never read.
        self.worst_petition = worst_petition or load_worst_petition()
        self._notify = notify or (lambda level, text: None)

        self.coordinator = PairingCoordinator()
        self.stats = DepotStats()
        self.tcp_port = None                 # the real port, known after bind()
        self._listener = None                # TCP listening ("welcome") socket
        self._udp = None                     # UDP socket for broadcasting Offers
        self._stop = threading.Event()
        self._threads = []

    def notify(self, level, text):
        """A broken console or dashboard must never strand a pair."""
        try:
            self._notify(level, text)
        except Exception:
            log.exception("could not display a %s event", level)

    # ------------------------------------------------------------ start / stop
    def start(self):
        """Open the sockets and start the offer and accept threads."""
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        # A requested port of zero delegates the choice to the OS.
        # Store the actual answer before the Offer thread can read it.
        self._listener.bind((self.bind_address, self.requested_port))
        self._listener.settimeout(config.ACCEPT_TIMEOUT)
        self._listener.listen(config.LISTEN_BACKLOG)
        self.tcp_port = self._listener.getsockname()[1]

        self._udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._udp.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)

        for target, name in ((self._offer_loop, "offer"), (self._accept_loop, "accept")):
            t = threading.Thread(target=target, name=name, daemon=True)
            t.start()
            self._threads.append(t)
        log.info("started: name=%r tcp_port=%d broadcast=%s",
                 self.name, self.tcp_port, self.broadcast_address)

    def stop(self):
        """Stop the loops and close the shared sockets."""
        self._stop.set()
        for sock in (self._listener, self._udp):
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
        for t in self._threads:
            t.join(timeout=config.THREAD_JOIN_TIMEOUT)
        log.info("stopped")

    # ------------------------------------------------------------ offer thread
    def _offer_loop(self):
        """Reuse one immutable Offer for the life of the listening socket.

        UDP provides no acknowledgement. A later announcement gives a
        new or previously unlucky Terminal another chance to discover us.
        Event.wait sleeps between announcements and wakes on shutdown.
        """
        packet = protocol.pack_offer(self.tcp_port, self.name)
        destination = (self.broadcast_address, protocol.OFFER_UDP_PORT)
        while not self._stop.is_set():
            try:
                self._udp.sendto(packet, destination)
            except OSError as e:
                if self._stop.is_set():
                    break
                log.warning("cannot send offer: %s", e)
            self._stop.wait(self.offer_interval)     # sleeps; wakes early on stop

    # ----------------------------------------------------------- accept thread
    def _accept_loop(self):
        """Accept connections; give each one its own handler thread."""
        while not self._stop.is_set():
            try:
                # accept returns a new socket. Its source IP and port
                # distinguish two citizens using the same destination.
                # The listener remains available for the next connection.
                conn, addr = self._listener.accept()     # blocks until a client
            except socket.timeout:
                continue  # accept blocked for ACCEPT_TIMEOUT, check shutdown again
            except OSError as e:
                if self._stop.is_set():
                    break                                # listener was closed
                log.warning("accept failed: %s", e)
                self._stop.wait(config.ACCEPT_TIMEOUT)
                continue
            log.info("connection from %s:%d", *addr)
            t = threading.Thread(target=self.handle_client, args=(conn, addr),
                                 name=f"client-{addr[0]}:{addr[1]}", daemon=True)
            t.start()

    # ---------------------------------------------------------- client thread
    def handle_client(self, conn, addr):
        """Own one connection from its first byte until close.

        A valid cookie and type must be followed by a complete body.
        We discard a broken petition before it can take somebody else's
        place. Once paired, losing one client cannot cancel the other.
        """
        petition = None
        self.notify("open", None)
        try:
            # Receiving: the whole petition must arrive within read_timeout.
            try:
                citizen, text = protocol.read_petition(conn, timeout=self.read_timeout)
            except (protocol.ProtocolError, ConnectionError, OSError) as e:
                # bad cookie/type/length, disconnect mid-packet, or timeout
                log.warning("%s:%d bad or incomplete petition: %s", *addr, e)
                self.notify("warn", f"Dropped a bad petition from {addr[0]} ({e})")
                return
            petition = Petition(citizen, text, conn=conn, addr=addr)
            self.stats.terminal_served()
            log.info("petition from %r at %s:%d (%d chars)", citizen, *addr, len(text))
            self.notify("info", f"Petition from {citizen} ({addr[0]})")

            # Waiting -> Judging
            # A FIN can arrive between poll ticks. Check it under the same
            # policy used by the waiting handler. The socket check stays
            # outside the queue lock. cancel() rechecks membership under it,
            # so two handlers cannot both cancel or claim this person.
            rival = self.coordinator.first_waiting()
            if rival is not None and _peer_closed(rival.conn, self.allow_half_close):
                if self.coordinator.cancel(rival):
                    rival.done.set()  # tell its owner to close, with no verdict
            pair = self.coordinator.submit(petition)
            if pair is not None:
                self.judge_pair(*pair)               # I completed the pair
            else:
                self.notify("info", f"{citizen} entered the waiting list.")
                self.notify("queued", None)
                if not self.wait_for_result(petition):
                    log.info("%r cancelled: Terminal left while waiting", citizen)
                    self.notify("warn", f"{citizen} left before a rival arrived")
                    return

            # Verdict ready: send it on MY socket only.
            # We may be the thread that ran HTTP or one that was asleep.
            # Both paths now have their own result with the rival's name.
            result, rival, rationale = petition.result
            try:
                conn.settimeout(self.send_timeout)
                conn.sendall(protocol.pack_verdict(result, rival, rationale))
                self.stats.record_send(True)
                log.info("verdict 0x%x sent to %r", result, citizen)
            except OSError as e:
                # A failed send on this socket must not affect the rival.
                self.stats.record_send(False)
                log.warning("could not send verdict to %r: %s", citizen, e)
            self.notify("stats", "")
        except Exception:                            # never let a thread die silently
            log.exception("unexpected error with %s:%d", *addr)
        finally:
            if petition is not None:
                self.coordinator.cancel(petition)    # no-op unless still WAITING
            try:
                conn.close()                         # Closed - on every path
            finally:
                self.notify("close", None)           # display only, after the socket

    def wait_for_result(self, petition):
        """Sleep in short slices until the result is ready.

        Between slices: detect a disconnect (cancel if still WAITING), and once
        wait_for_rival has passed, try to claim the petition for a fake rival.
        Returns False if the petition was cancelled. No busy-waiting: the thread
        blocks inside Event.wait() between checks.
        """
        # The deadline belongs to this citizen. Time spent receiving
        # incomplete data did not start the timer. The clock is monotonic
        # so a system clock correction cannot change the length of a wait.
        deadline = petition.arrival_time + self.wait_for_rival
        while not petition.done.wait(timeout=self.poll_interval):
            disconnected = self._stop.is_set() or _peer_closed(
                petition.conn, self.allow_half_close)
            if disconnected and self.coordinator.cancel(petition):
                return False                         # WAITING -> CANCELLED
            if time.monotonic() >= deadline and self.coordinator.claim_for_fake(petition):
                log.info("no rival for %r after %.0fs: using a fake rival",
                         petition.citizen_name, self.wait_for_rival)
                # We claimed WAITING inside the lock. A late arrival must
                # now wait for a different rival. The fake never joins the
                # queue or takes a second connection.
                fake = Petition(self.fake_rival_name, self.worst_petition, is_fake=True)
                self.judge_pair(petition, fake)      # sets petition.done
        return petition.result is not None  # cancellation also wakes the handler

    # ---------------------------------------------------------------- judging
    def judge_pair(self, p0, p1):
        """Ask the Overseer about (p0, p1) and give each real petition a result.

        Runs in the thread that won the pair, with no lock held.
        This method owns the order passed to HTTP. Position zero refers
        to p0 even when both names are identical. Code 0x1 is a personal
        grant, whereas winner 1 is the second position in the JSON pair.
        We publish both replies even when the judge is unavailable.
        """
        started = time.monotonic()
        token = object()  # Local correlation only, even when two names are identical.
        self.notify("judging", (token, started, p0.citizen_name, p1.citizen_name, p1.is_fake))
        # Start with a complete failure result. The finally block can
        # always wake the first handler even when HTTP raises an error.
        codes = (protocol.RESULT_OVERSEER_UNAVAILABLE,) * 2
        explanation = "No valid verdict from the Overseer. Nobody eats this round."
        try:
            self.notify("info", f"Judging {p0.citizen_name} vs {p1.citizen_name}...")
            winner, rationale = self.overseer.adjudicate(
                (p0.citizen_name, p0.text), (p1.citizen_name, p1.text))
            # Order is fixed before the POST. The rationale is only for display.
            if type(winner) is not int or winner not in (0, 1) or not isinstance(rationale, str):
                raise OverseerError("invalid verdict")
            # Several real explanations contradicted the index. Leave
            # that distinction visible. Names make the prose easier to
            # read, but neither names nor prose enter the decision below.
            explanation = personalize(rationale, p0.citizen_name, p1.citizen_name)
            codes = ((protocol.RESULT_GRANTED, protocol.RESULT_DENIED) if winner == 0
                     else (protocol.RESULT_DENIED, protocol.RESULT_GRANTED))
            log.info("verdict: %r wins", (p0, p1)[winner].citizen_name)
        except OverseerError as e:
            log.warning("no verdict: %s", e)
            self.notify("error", f"Overseer failed: {e}")
        except Exception:
            log.exception("unexpected error while judging")
        finally:
            # Both results exist before the first waiting handler can resume.
            p0.result = (codes[0], p1.citizen_name, explanation)
            p1.result = (codes[1], p0.citizen_name, explanation)
            failed = codes[0] == protocol.RESULT_OVERSEER_UNAVAILABLE
            elapsed = time.monotonic() - started
            self.stats.pair_judged(elapsed, failed)
            for p in (p0, p1):
                if not p.is_fake:
                    p.done.set()
            self.notify("decision", (token, codes, explanation, elapsed))


# ------------------------------------------------------------------- helpers

def _peer_closed(conn, allow_half_close=config.ALLOW_HALF_CLOSE):
    """Decide whether to cancel a waiting, fully received petition.

    TCP is full duplex. A clean FIN ends the peer's sending direction.
    Both close() and shutdown(SHUT_WR) can give us the same empty read.
    Our own Terminal keeps both directions open, so by default a waiting
    FIN releases its queue slot. For teams that finish writing first,
    --allow-half-close keeps the slot and lets us deliver a Verdict.
    In that mode a client that really left gracefully can still use a
    turn. No extra probe bytes are legal in the fixed course protocol.

    Both policies still reject incomplete frames in read_petition and
    cancel a waiting peer on a socket error (including a reset). After
    pairing, one failed delivery never takes the other reply away.
    """
    try:
        # select() returns immediately. MSG_PEEK leaves the bytes untouched.
        # No loop runs here: the owner sleeps on the petition's Event.
        readable, _, _ = select.select([conn], [], [], 0)
        if not readable:
            return False
        eof = conn.recv(1, socket.MSG_PEEK) == b""
        return eof and not allow_half_close
    except (OSError, ValueError):                        # RST, or socket already closed
        return True


_REFERENCE = re.compile(r"\bpetition(?:er)?\s*([01])\b", re.IGNORECASE)


def personalize(rationale, name0, name1):
    """Replace both labels once, only when the names distinguish them.

    The replacement callback returns the name literally. If a name itself
    contains "Petition 1", a second pass would change the wrong person.
    Word boundaries keep labels such as "petition 10" intact.
    """
    if name0 == name1 or not name0 or not name1:
        return rationale  # the original indices are more informative
    names = (name0, name1)
    return _REFERENCE.sub(lambda match: names[int(match.group(1))], rationale)


def load_worst_petition(path=config.WORST_PETITION_FILE):
    """Read the fake rival's petition (Overseer limit: 1-1024 characters)."""
    try:
        with open(path, encoding="utf-8-sig") as f:
            text = f.read().strip()
    except (OSError, UnicodeError):
        log.warning("cannot load the fake rival text, using the default")
        text = ""
    # This text bypasses TCP. A valid 900-character Unicode entry can
    # take more than 1024 bytes. The judge still accepts 900 characters.
    # Reject an oversized entry rather than changing its last sentence.
    if len(text) > config.MAX_JUDGE_TEXT_CHARS:
        log.warning("fake rival text exceeds the character limit, using the default")
        return config.DEFAULT_WORST_PETITION
    return text or config.DEFAULT_WORST_PETITION


def local_ip():
    """Best guess of this machine's IP on the lab network (for the startup line).

    connect() on a UDP socket sends nothing; it only makes the OS choose the
    outgoing interface, whose address we then read.
    """
    # If bound to a specific address, the route to the judge might use a
    # different interface. Show the listener that actually accepts clients.
    if config.BIND_ADDRESS and config.BIND_ADDRESS != config.UNSPECIFIED_IPV4:
        return config.BIND_ADDRESS
    try:
        target = urlparse(config.OVERSEER_URL)
        host = target.hostname
        port = target.port or config.PRACTICE_PORT
    except ValueError:
        return config.UNSPECIFIED_IPV4
    if not host:
        return config.UNSPECIFIED_IPV4
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((host, port))
        return s.getsockname()[0]
    except OSError:
        return config.UNSPECIFIED_IPV4
    finally:
        s.close()


# ---------------------------------------------------------------------- main

def main(argv=None, overseer=None):
    """Attach the console to the Depot and keep the server alive until Ctrl+C."""
    parser = argparse.ArgumentParser(description="Ration Depot")
    parser.add_argument("--plain", action="store_true", help="use a text transcript")
    parser.add_argument("--allow-half-close", action="store_true",
                        default=config.ALLOW_HALF_CLOSE,
                        help="keep complete petitions after TCP FIN for clients that "
                             "stop writing but still read the verdict")
    args = parser.parse_args(argv)
    mode = "LOCAL" if config.LOCAL_PRACTICE else "LAB"
    display = DepotDisplay(mode) if enabled(args.plain) else None
    if display is None:
        ui.disable_color()
    logging.basicConfig(handlers=[logging.FileHandler(config.DEPOT_LOG_FILE, encoding="utf-8")],
                        level=logging.INFO, format=config.LOG_FORMAT)
    depot = None

    def notify(level, text):
        """Translate a network event to a UI call after releasing all state locks."""
        if display is not None:
            display.post(level, text)
        elif level == "stats":
            ui.show_depot_stats(depot.stats, depot.coordinator.waiting_count())
        elif level in ("info", "warn", "error"):
            {"info": ui.info, "warn": ui.warn, "error": ui.error}[level](text)

    ui.info("LOCAL PRACTICE | Loopback only" if config.LOCAL_PRACTICE else
            f"Depot judge endpoint: {config.OVERSEER_URL}")
    depot = Depot(notify=notify, overseer=overseer, allow_half_close=args.allow_half_close)
    if depot.allow_half_close:
        ui.info("TCP compatibility mode | A FIN after a complete petition keeps its place.")
        log.info("allow-half-close enabled for complete petitions")
    try:
        depot.start()
    except OSError as e:
        depot.stop()
        ui.error(f"Cannot start the Depot: {e}")
        return
    ip = local_ip()
    ui.good(f"Depot {depot.name!r} started, listening on IP address {ip}, TCP port {depot.tcp_port}")
    try:
        if not depot.overseer.health():
            notify("warn", "Overseer health check failed. Will still try each pair.")
        if display is not None:
            try:
                display.run(depot, f"{ip}:{depot.tcp_port}")
            except Exception:
                display = None
                log.exception("Dashboard failed")
                ui.warn("Display unavailable. Continuing in text mode.")
        while True:
            time.sleep(config.DEPOT_IDLE_SLEEP)  # main thread just waits for Ctrl+C
    except KeyboardInterrupt:
        ui.info("Shutting down...")
    finally:
        depot.stop()
        ui.show_depot_stats(depot.stats, depot.coordinator.waiting_count())


if __name__ == "__main__":
    main()
